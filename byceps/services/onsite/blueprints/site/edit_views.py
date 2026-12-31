"""
byceps.services.onsite.blueprints.site.edit_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The edit mode of the guest page: its dialogs and POST routes.

Every POST route checks the right before it looks anything up.
"""

from datetime import datetime, timedelta
from functools import wraps
from uuid import UUID

from flask import abort, g, render_template, request
from flask_babel import format_time, gettext

from byceps.services.announcement import (
    announcement_repository,
    announcement_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    build_message_form,
    build_pin_form,
    build_review,
    build_row,
    build_update_form,
    CONFIRM_SENSITIVE_ERROR,
    INVALID_INPUT_ERROR,
    INVALID_TIME_ERROR,
    parse_local_input,
    parse_message_form,
    parse_pin_form,
    parse_update_form,
    to_local_input,
)
from byceps.services.announcement.models import (
    Announcement,
    AnnouncementID,
    Origin,
)
from byceps.services.onsite import (
    onsite_access_service,
    onsite_service,
    tournament_link_service,
)
from byceps.services.onsite.models import (
    Note,
    NoteID,
    ScheduleEntry,
    ScheduleEntryID,
    Server,
    ServerID,
    ServerKind,
)
from byceps.services.party.models import Party
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.views import redirect_to

from .views import (
    blueprint,
    build_page_context,
    count_screens,
    get_edit_rights,
    get_party_or_404,
)


MESSAGE_DIALOGS = (
    'new',
    'edit',
    'update',
    'addendum',
    'resolve',
    'reopen',
    'pin',
    'withdraw',
    'delete',
)
PAGE_DIALOGS = ('entry', 'server', 'delete-server', 'note', 'delete-note')
STALE_ERRORS = (
    onsite_service.STALE_ENTRY_ERROR,
    onsite_service.STALE_SERVER_ERROR,
    onsite_service.STALE_NOTE_ERROR,
)


# -------------------------------------------------------------------- #
# page and dialogs


def render_edit_page(
    party: Party,
    *,
    dialog: str | None = None,
    raw_item_id: str | None = None,
    values=None,
    error: str | None = None,
):
    """Render the page in edit mode; after a refused POST with status 422.

    The caller has checked that the user may edit.
    """
    now = datetime.utcnow()
    rights = get_edit_rights()

    if not (
        (dialog in MESSAGE_DIALOGS and rights.messages)
        or (dialog in PAGE_DIALOGS and rights.page)
    ):
        dialog = None

    item_id = None
    if dialog and raw_item_id is not None:
        try:
            item_id = UUID(raw_item_id)
        except ValueError:
            abort(404)

    context = build_page_context(party, g.user, now, edit=True) | {
        'gate': None,
        'dialog': dialog,
        'error': error,
        'kept_revision': _get_kept_revision(error),
        'values': values,
        'now': now,
    }

    if dialog in MESSAGE_DIALOGS:
        context |= _build_message_dialog(party, dialog, item_id, values, now)
    elif dialog == 'entry':
        context |= _build_entry_dialog(party, item_id, values, now)
    elif dialog in ('server', 'delete-server'):
        context |= _build_server_dialog(party, dialog, item_id, values)
    elif dialog in ('note', 'delete-note'):
        context |= _build_note_dialog(party, dialog, item_id, values)

    status = 422 if error else 200

    return render_template('site/onsite/index.html', **context), status


def _build_message_dialog(
    party: Party,
    dialog: str,
    message_id: UUID | None,
    values,
    now: datetime,
) -> dict:
    existing = None
    if dialog != 'new':
        existing = _get_message_or_404(party, message_id)
        # A purged message offers no actions.
        if not existing.title:
            abort(404)

    if values is None:
        if dialog in ('new', 'edit'):
            values = build_message_form(existing, party, now)
        elif existing is None or dialog in ('withdraw', 'delete'):
            values = {}
        elif dialog == 'pin':
            values = build_pin_form(existing)
        else:
            values = build_update_form(existing, party, now)

    screen_count = count_screens(party.id)

    review = None
    if dialog in ('new', 'edit', 'pin'):
        review = build_review(
            existing,
            values,
            now,
            screen_count,
            pin=True if dialog == 'pin' else None,
        )

    return {
        'row': build_row(existing, now) if existing else None,
        'values': values,
        'review': review,
        'screen_count': screen_count,
        'local_now': to_local_input(now),
    }


def _build_entry_dialog(
    party: Party, entry_id: UUID | None, values, now: datetime
) -> dict:
    entry = None
    if entry_id is not None:
        entry = _get_entry_or_404(party, entry_id)

    tournaments = sorted(
        tournament_link_service.get_tournaments(party.id).values(),
        key=lambda t: t.name.lower(),
    )
    linked = next(
        (t for t in tournaments if entry and t.id == entry.tournament_id),
        None,
    )

    if values is None:
        values = _build_entry_form(entry, linked is not None, now)

    return {
        'entry': entry,
        'linked': linked,
        'tournaments': tournaments,
        'values': values,
    }


def _build_entry_form(
    entry: ScheduleEntry | None, is_linked: bool, now: datetime
) -> dict[str, str]:
    starts_at: datetime | None
    ends_at: datetime | None
    if entry is None:
        half_hour = now.replace(minute=0, second=0, microsecond=0)
        while half_hour < now:
            half_hour += timedelta(minutes=30)
        starts_at = half_hour
        ends_at = half_hour + timedelta(hours=1)
        title = place = ''
    else:
        starts_at, ends_at = entry.starts_at, entry.ends_at
        title, place = entry.title, entry.place

    return {
        'title': title,
        'place': place,
        'tournament_id': (
            str(entry.tournament_id) if entry and is_linked else ''
        ),
        'starts_at': to_local_input(starts_at) if starts_at else '',
        'ends_at': to_local_input(ends_at) if ends_at else '',
    }


def _build_server_dialog(
    party: Party, dialog: str, server_id: UUID | None, values
) -> dict:
    server = None
    if server_id is not None or dialog == 'delete-server':
        server = _get_server_or_404(party, server_id)

    if values is None:
        values = {
            'name': server.name if server else '',
            'address': server.address if server else '',
            'kind': (server.kind if server else ServerKind.game).value,
        }

    return {'server': server, 'values': values}


def _build_note_dialog(
    party: Party, dialog: str, note_id: UUID | None, values
) -> dict:
    note = None
    if note_id is not None or dialog == 'delete-note':
        note = _get_note_or_404(party, note_id)

    if values is None:
        values = {
            'title': note.title if note else '',
            'body': note.body if note else '',
        }

    return {'note': note, 'values': values}


# -------------------------------------------------------------------- #
# POST helpers


def _require(may_edit):
    """Refuse with 403 unless `may_edit` allows the current user, then
    pass the party of the site to the view.
    """

    def decorator(func):
        @wraps(func)
        def wrapper(**kwargs):
            party = get_party_or_404()
            if not may_edit(g.user):
                abort(403)
            return func(party, **kwargs)

        return wrapper

    return decorator


_require_page_right = _require(onsite_access_service.may_edit)
_require_message_right = _require(onsite_access_service.may_edit_messages)


def _done(message: str):
    flash_success(message)
    return redirect_to('.index', edit=1)


def _refuse(error: str):
    """Render the page after a refused action that has no dialog."""
    flash_error(gettext(error))
    body, _ = render_edit_page(get_party_or_404())
    return body, 422


def _refuse_dialog(party: Party, dialog: str, item_id: UUID | None, error: str):
    return render_edit_page(
        party,
        dialog=dialog,
        raw_item_id=str(item_id) if item_id else None,
        values=request.form,
        error=error,
    )


def _get_expected_revision() -> int | None:
    return request.form.get('expected_revision', type=int)


def _get_kept_revision(error: str | None) -> str | None:
    """Return the revision for the form shown again, `None` for the
    stored one.

    Only after a conflict may the next save overwrite the current values.
    """
    if error is None or error in STALE_ERRORS:
        return None

    revision = _get_expected_revision()
    return '' if revision is None else str(revision)


# -------------------------------------------------------------------- #
# messages


@blueprint.post('/messages')
@_require_message_right
def message_create(party):
    """Create a message."""
    now = datetime.utcnow()

    parsed = parse_message_form(
        request.form, existing=None, party=party, now=now
    )
    if parsed.is_err():
        return _refuse_dialog(party, 'new', None, parsed.unwrap_err())
    draft, _, action = parsed.unwrap()

    result = announcement_service.create_announcement(
        party.id, draft, initiator_id=g.user.id, module=Origin.onsite
    )
    if result.is_err():
        return _refuse_dialog(party, 'new', None, result.unwrap_err())

    return _done(_describe_saved(action, result.unwrap(), now))


@blueprint.post('/messages/<uuid:message_id>/edit')
@_require_message_right
def message_edit(party, message_id):
    """Change a message."""
    a = _get_message_or_404(party, message_id)
    now = datetime.utcnow()

    parsed = parse_message_form(request.form, existing=a, party=party, now=now)
    if parsed.is_err():
        return _refuse_dialog(party, 'edit', a.id, parsed.unwrap_err())
    draft, revision, action = parsed.unwrap()

    result = announcement_service.edit_announcement(
        party.id,
        a.id,
        draft,
        revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'edit', a.id, result.unwrap_err())

    return _done(_describe_saved(action, result.unwrap(), now))


@blueprint.post('/messages/<uuid:message_id>/update')
@_require_message_right
def message_update(party, message_id):
    """Add an update, or an addendum to a past message."""
    a = _get_message_or_404(party, message_id)

    parsed = parse_update_form(request.form, existing=a)
    if parsed.is_err():
        return _refuse_dialog(party, 'update', a.id, parsed.unwrap_err())
    form = parsed.unwrap()

    result = announcement_service.add_update(
        party.id,
        a.id,
        form.text,
        form.expected_revision,
        screen_text=form.screen_text,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'update', a.id, result.unwrap_err())

    return _done(gettext('Published.'))


@blueprint.post('/messages/<uuid:message_id>/resolve')
@_require_message_right
def message_resolve(party, message_id):
    """Resolve a message."""
    a = _get_message_or_404(party, message_id)

    parsed = parse_update_form(request.form, existing=a)
    if parsed.is_err():
        return _refuse_dialog(party, 'resolve', a.id, parsed.unwrap_err())
    form = parsed.unwrap()

    result = announcement_service.resolve(
        party.id,
        a.id,
        form.text,
        form.expected_revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'resolve', a.id, result.unwrap_err())

    return _done(gettext('Published.'))


@blueprint.post('/messages/<uuid:message_id>/reopen')
@_require_message_right
def message_reopen(party, message_id):
    """Reopen a resolved or expired message."""
    a = _get_message_or_404(party, message_id)

    parsed = parse_update_form(request.form, existing=a)
    if parsed.is_err():
        return _refuse_dialog(party, 'reopen', a.id, parsed.unwrap_err())
    form = parsed.unwrap()
    if form.expires_at is None:
        return _refuse_dialog(party, 'reopen', a.id, INVALID_TIME_ERROR)

    result = announcement_service.reopen(
        party.id,
        a.id,
        form.text,
        form.expires_at,
        form.expected_revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'reopen', a.id, result.unwrap_err())

    return _done(gettext('Published.'))


@blueprint.post('/messages/<uuid:message_id>/pin')
@_require_message_right
def message_pin(party, message_id):
    """Pin a message."""
    a = _get_message_or_404(party, message_id)

    parsed = parse_pin_form(request.form, existing=a, now=datetime.utcnow())
    if parsed.is_err():
        return _refuse_dialog(party, 'pin', a.id, parsed.unwrap_err())
    pinned_until, revision = parsed.unwrap()

    result = announcement_service.pin(
        party.id,
        a.id,
        pinned_until,
        revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'pin', a.id, result.unwrap_err())

    return _done(gettext('Pinned on all targets.'))


@blueprint.post('/messages/<uuid:message_id>/unpin')
@_require_message_right
def message_unpin(party, message_id):
    """Unpin a message."""
    return _change_message(
        party,
        message_id,
        announcement_service.unpin,
        gettext('Unpinned. The message stays on the guest page.'),
    )


@blueprint.post('/messages/<uuid:message_id>/withdraw')
@_require_message_right
def message_withdraw(party, message_id):
    """Hide a message from guests."""
    return _change_message(
        party,
        message_id,
        announcement_service.withdraw,
        gettext('Guests no longer see the message.'),
        dialog='withdraw',
    )


@blueprint.post('/messages/<uuid:message_id>/restore')
@_require_message_right
def message_restore(party, message_id):
    """Show a withdrawn message again."""
    return _change_message(
        party,
        message_id,
        announcement_service.restore,
        gettext('Visible again, not pinned.'),
    )


@blueprint.post('/messages/<uuid:message_id>/publish')
@_require_message_right
def message_publish(party, message_id):
    """Publish a draft or scheduled message now."""
    a = _get_message_or_404(party, message_id)

    # The service does not check the confirmation; the editor does.
    if a.is_draft and a.sensitive and a.in_guest_feed:
        # The button sends no fields: show the editor with the stored ones.
        return render_edit_page(
            party,
            dialog='edit',
            raw_item_id=str(a.id),
            error=CONFIRM_SENSITIVE_ERROR,
        )

    return _change_message(
        party,
        message_id,
        announcement_service.publish,
        gettext('Published.'),
    )


@blueprint.post('/messages/<uuid:message_id>/delete')
@_require_message_right
def message_delete(party, message_id):
    """Delete a message."""
    return _change_message(
        party,
        message_id,
        announcement_service.delete,
        gettext('Deleted.'),
        dialog='delete',
    )


def _change_message(
    party: Party,
    message_id: UUID,
    writer,
    success: str,
    *,
    dialog: str | None = None,
):
    """Call a writer that needs nothing but the expected revision."""
    a = _get_message_or_404(party, message_id)

    revision = request.form.get('expected_revision', type=int)
    if revision is None:
        error = announcement_service.STALE_ERROR
    else:
        result = writer(
            party.id,
            a.id,
            revision,
            initiator_id=g.user.id,
            module=Origin.onsite,
        )
        if result.is_ok():
            return _done(success)
        error = result.unwrap_err()

    if dialog:
        return _refuse_dialog(party, dialog, a.id, error)
    return _refuse(error)


def _describe_saved(action: str, a: Announcement, now: datetime) -> str:
    if action == 'draft':
        return gettext('Draft saved.')
    if action == 'publish' and a.publish_at > now:
        return gettext('Scheduled.')
    if action == 'publish':
        return gettext('Published.')
    return gettext('Saved.')


# -------------------------------------------------------------------- #
# timetable


@blueprint.post('/entries')
@_require_page_right
def entry_create(party):
    """Add a timetable entry."""
    return _save_entry(party, None)


@blueprint.post('/entries/<uuid:entry_id>')
@_require_page_right
def entry_update(party, entry_id):
    """Change a timetable entry."""
    return _save_entry(party, _get_entry_or_404(party, entry_id))


def _save_entry(party: Party, entry: ScheduleEntry | None):
    entry_id = entry.id if entry else None

    def refused(error: str):
        return _refuse_dialog(party, 'entry', entry_id, error)

    tournament_id = None
    if raw_tournament_id := request.form.get('tournament_id'):
        try:
            tournament_id = UUID(raw_tournament_id)
        except ValueError:
            return refused(onsite_service.UNKNOWN_TOURNAMENT_ERROR)

    times: dict[str, datetime | None] = {'starts_at': None, 'ends_at': None}
    if tournament_id is None:
        for field in times:
            raw = request.form.get(field, '')
            if not raw:
                continue

            stored = getattr(entry, field) if entry else None
            # The field has no seconds: an unchanged value keeps the time.
            if stored and raw == to_local_input(stored):
                times[field] = stored
            else:
                times[field] = parse_local_input(raw)
                if times[field] is None:
                    return refused(INVALID_TIME_ERROR)

    fields = {
        'title': request.form.get('title', ''),
        'place': request.form.get('place', ''),
        'tournament_id': tournament_id,
        'initiator_id': g.user.id,
        **times,
    }
    if entry is None:
        result = onsite_service.create_entry(party.id, **fields)
    else:
        result = onsite_service.update_entry(
            party.id,
            entry.id,
            expected_revision=_get_expected_revision(),
            **fields,
        )

    if result.is_err():
        return refused(result.unwrap_err())

    return _done(gettext('Saved.'))


@blueprint.post('/entries/<uuid:entry_id>/delete')
@_require_page_right
def entry_delete(party, entry_id):
    """Delete a timetable entry."""
    return _change_entry(
        party,
        entry_id,
        onsite_service.delete_entry,
        lambda _: gettext('Deleted.'),
    )


@blueprint.post('/entries/<uuid:entry_id>/start')
@_require_page_right
def entry_start(party, entry_id):
    """Start a manual entry now."""
    return _change_entry(
        party,
        entry_id,
        onsite_service.start_entry_now,
        lambda e: gettext(
            'Running now, ends at %(time)s.',
            time=format_time(e.ends_at, 'short'),
        ),
    )


@blueprint.post('/entries/<uuid:entry_id>/end')
@_require_page_right
def entry_end(party, entry_id):
    """End a manual entry now."""
    return _change_entry(
        party,
        entry_id,
        onsite_service.end_entry_now,
        lambda _: gettext('Entry ended.'),
    )


@blueprint.post('/entries/<uuid:entry_id>/accept')
@_require_page_right
def entry_accept(party, entry_id):
    """Announce the tournament's new start time."""
    return _change_entry(
        party,
        entry_id,
        onsite_service.accept_moved_time,
        lambda _: gettext('The new time counts as announced.'),
    )


def _change_entry(party: Party, entry_id: UUID, writer, describe):
    entry = _get_entry_or_404(party, entry_id)

    result = writer(party.id, entry.id, initiator_id=g.user.id)
    if result.is_err():
        return _refuse(result.unwrap_err())

    return _done(describe(result.unwrap()))


# -------------------------------------------------------------------- #
# servers


@blueprint.post('/servers')
@_require_page_right
def server_create(party):
    """Add a server address."""
    return _save_server(party, None)


@blueprint.post('/servers/<uuid:server_id>')
@_require_page_right
def server_update(party, server_id):
    """Change a server address."""
    return _save_server(party, _get_server_or_404(party, server_id))


def _save_server(party: Party, server: Server | None):
    def refused(error: str):
        return _refuse_dialog(
            party, 'server', server.id if server else None, error
        )

    try:
        kind = ServerKind(request.form.get('kind'))
    except ValueError:
        return refused(INVALID_INPUT_ERROR)

    fields = {
        'name': request.form.get('name', ''),
        'address': request.form.get('address', ''),
        'kind': kind,
        'initiator_id': g.user.id,
    }
    if server is None:
        result = onsite_service.create_server(party.id, hidden=False, **fields)
    else:
        result = onsite_service.update_server(
            party.id,
            server.id,
            expected_revision=_get_expected_revision(),
            **fields,
        )

    if result.is_err():
        return refused(result.unwrap_err())

    return _done(gettext('Saved.'))


@blueprint.post('/servers/<uuid:server_id>/visibility')
@_require_page_right
def server_set_visibility(party, server_id):
    """Show or hide a server address."""
    server = _get_server_or_404(party, server_id)

    result = onsite_service.set_server_visibility(
        party.id,
        server.id,
        hidden=request.form.get('hidden') == '1',
        initiator_id=g.user.id,
    )
    if result.is_err():
        return _refuse(result.unwrap_err())

    return _done(gettext('Saved.'))


@blueprint.post('/servers/<uuid:server_id>/delete')
@_require_page_right
def server_delete(party, server_id):
    """Delete a server address."""
    server = _get_server_or_404(party, server_id)

    result = onsite_service.delete_server(
        party.id, server.id, initiator_id=g.user.id
    )
    if result.is_err():
        return _refuse(result.unwrap_err())

    return _done(gettext('Deleted.'))


# -------------------------------------------------------------------- #
# notes


@blueprint.post('/notes')
@_require_page_right
def note_create(party):
    """Add a piece of venue information."""
    return _save_note(party, None)


@blueprint.post('/notes/<uuid:note_id>')
@_require_page_right
def note_update(party, note_id):
    """Change a piece of venue information."""
    return _save_note(party, _get_note_or_404(party, note_id))


def _save_note(party: Party, note: Note | None):
    fields = {
        'title': request.form.get('title', ''),
        'body': request.form.get('body', ''),
        'initiator_id': g.user.id,
    }
    if note is None:
        result = onsite_service.create_note(party.id, **fields)
    else:
        result = onsite_service.update_note(
            party.id,
            note.id,
            expected_revision=_get_expected_revision(),
            **fields,
        )

    if result.is_err():
        return _refuse_dialog(
            party, 'note', note.id if note else None, result.unwrap_err()
        )

    return _done(gettext('Saved.'))


@blueprint.post('/notes/<uuid:note_id>/delete')
@_require_page_right
def note_delete(party, note_id):
    """Delete a piece of venue information."""
    note = _get_note_or_404(party, note_id)

    result = onsite_service.delete_note(
        party.id, note.id, initiator_id=g.user.id
    )
    if result.is_err():
        return _refuse(result.unwrap_err())

    return _done(gettext('Deleted.'))


# -------------------------------------------------------------------- #
# lookups


def _get_message_or_404(party: Party, message_id: UUID | None) -> Announcement:
    """Return a message of the party that the guest page can show."""
    a = None
    if message_id is not None:
        a = announcement_repository.find_announcement(
            party.id, AnnouncementID(message_id)
        )
    if a is None or not a.in_guest_feed:
        abort(404)
    return a


def _get_entry_or_404(party: Party, entry_id: UUID | None) -> ScheduleEntry:
    entry = None
    if entry_id is not None:
        entry = onsite_service.find_entry(party.id, ScheduleEntryID(entry_id))
    if entry is None:
        abort(404)
    return entry


def _get_server_or_404(party: Party, server_id: UUID | None) -> Server:
    server = None
    if server_id is not None:
        server = onsite_service.find_server(party.id, ServerID(server_id))
    if server is None:
        abort(404)
    return server


def _get_note_or_404(party: Party, note_id: UUID | None) -> Note:
    note = None
    if note_id is not None:
        note = onsite_service.find_note(party.id, NoteID(note_id))
    if note is None:
        abort(404)
    return note
