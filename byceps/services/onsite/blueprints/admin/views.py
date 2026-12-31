"""
byceps.services.onsite.blueprints.admin.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
from importlib.util import find_spec
from uuid import UUID

from flask import abort, g, render_template, request, url_for
from flask_babel import (
    format_date,
    format_time,
    get_locale,
    gettext,
    lazy_gettext,
    ngettext,
)

from byceps.services.announcement import (
    announcement_log_service,
    announcement_purge_service,
    announcement_repository,
    display_name_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    build_log_rows,
    build_message_form,
    build_pin_form,
    build_review,
    build_row,
    build_update_form,
    group_messages,
    INVALID_INPUT_ERROR,
    INVALID_TIME_ERROR,
    parse_local_input,
    to_local_input,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import AnnouncementID
from byceps.services.more.blueprints.admin import item_service
from byceps.services.more.blueprints.admin.item_service import MoreItem
from byceps.services.onsite import (
    onsite_domain_service,
    onsite_service,
    tournament_link_service,
)
from byceps.services.onsite.models import (
    NoteID,
    OnsiteMode,
    ScheduleEntry,
    ScheduleEntryID,
    ServerID,
    ServerKind,
)
from byceps.services.party import party_service, party_setting_service
from byceps.services.party.models import Party, PartyID
from byceps.services.site import site_service
from byceps.services.user import user_service
from byceps.util.framework.blueprint import create_blueprint
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.views import permission_required, redirect_to


blueprint = create_blueprint('onsite_admin', __name__)


def _resolve_name(key: NameKey, party: Party) -> str:
    return display_name_service.resolve_name(key, get_locale().language, party)


# --- Monkey-patch "More" party items to include the on-site page ---
if not getattr(item_service.get_party_items, '_onsite_patched', False):
    _original_get_party_items = item_service.get_party_items

    def _get_party_items_with_onsite(party):
        items = _original_get_party_items(party)
        items.append(
            MoreItem(
                label=_resolve_name(NameKey.onsite_admin, party),
                icon='date',
                url=url_for('onsite_admin.index', party_id=party.id),
                required_permission='onsite.view',
            )
        )
        return items

    _get_party_items_with_onsite._onsite_patched = True  # type: ignore[attr-defined]
    item_service.get_party_items = _get_party_items_with_onsite


TABS = ('news', 'plan', 'server', 'info', 'set', 'log')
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
NAME_FIELDS = (
    (NameKey.guest_navigation, lazy_gettext('Menu item on the website')),
    (NameKey.guest_heading, lazy_gettext('Heading of the guest page')),
    (NameKey.browser_title, lazy_gettext('Title in the browser tab')),
    (NameKey.onsite_admin, lazy_gettext('Area “On Site” in the admin')),
    (
        NameKey.projector_admin,
        lazy_gettext('Area “Projector Shows” in the admin'),
    ),
)
NAME_LOCALES = ('de', 'en')
STALE_ERRORS = (
    onsite_service.STALE_ENTRY_ERROR,
    onsite_service.STALE_SERVER_ERROR,
    onsite_service.STALE_NOTE_ERROR,
)
TOURNAMENT_STATUS_LABELS = {
    'DRAFT': lazy_gettext('Draft'),
    'REGISTRATION_OPEN': lazy_gettext('Open for registration'),
    'REGISTRATION_CLOSED': lazy_gettext('Registration closed'),
    'ONGOING': lazy_gettext('running'),
    'PAUSED': lazy_gettext('paused'),
    'COMPLETED': lazy_gettext('finished'),
    'CANCELLED': lazy_gettext('cancelled'),
}


# -------------------------------------------------------------------- #
# page


@blueprint.get('/parties/<party_id>')
@permission_required('onsite.view')
def index(party_id):
    """Show a tab of the party's on-site page, maybe with a dialog."""
    party = get_party_or_404(party_id)

    tab = request.args.get('tab')
    if tab not in TABS:
        tab = 'news'
    if tab == 'log' and not g.user.has_permission('announcement.view_log'):
        abort(403)

    item_id = None
    if 'id' in request.args:
        try:
            item_id = UUID(request.args['id'])
        except ValueError:
            abort(404)

    return render_page(
        party,
        tab,
        dialog=request.args.get('dialog'),
        item_id=item_id,
        lang=request.args.get('lang'),
    )


def render_page(
    party: Party,
    tab: str,
    *,
    dialog: str | None = None,
    item_id: UUID | None = None,
    values=None,
    error: str | None = None,
    lang: str | None = None,
):
    """Render the page; after a refused POST with status 422."""
    now = datetime.utcnow()
    # For the times that the shared message templates write.
    g.announcement_party = party

    if tab == 'log' and request.method == 'GET':
        announcement_log_service.record_due_transitions_and_commit(
            party.id, now
        )

    can_manage = g.user.has_permission('onsite.manage')
    can_publish = g.user.has_permission('announcement.publish')
    can_purge = g.user.has_permission('announcement.purge_texts')

    announcements = announcement_repository.get_announcements_for_party(
        party.id
    )
    groups = group_messages(announcements, now)

    context = {
        'party': party,
        'tab': tab,
        'now': now,
        'local_now': to_local_input(now),
        'page_title': _resolve_name(NameKey.onsite_admin, party),
        'can_manage': can_manage,
        'can_publish': can_publish,
        'can_purge': can_purge,
        'can_view_log': g.user.has_permission('announcement.view_log'),
        'active_count': len(dict(groups)['current']),
        'opening': _build_opening(party, now),
        'server_name': _find_server_name(party),
        'purge_overdue': announcement_purge_service.is_purge_overdue(
            party, now
        ),
        'dialog': None,
        'values': values,
        'error': error,
        'kept_revision': _get_kept_revision(error),
    }

    if tab == 'news':
        screen_names = _get_screen_names(party.id)
        context |= {
            'groups': groups,
            'screen_names': screen_names,
            'screen_count': len(screen_names),
            'feed_name': _resolve_name(NameKey.guest_navigation, party),
        }
        if dialog in MESSAGE_DIALOGS and can_publish:
            context |= _build_message_dialog(
                party, dialog, item_id, values, now, len(screen_names)
            )
    elif tab == 'plan':
        context |= _build_plan(party, now)
        if dialog == 'entry' and can_manage:
            context |= _build_entry_dialog(party, item_id, values, now)
    elif tab == 'server':
        context['servers'] = onsite_service.get_servers(party.id)
        context['kinds'] = _get_kind_labels()
        if dialog in ('server', 'delete-server') and can_manage:
            context |= _build_server_dialog(party, dialog, item_id, values)
    elif tab == 'info':
        context['notes'] = onsite_service.get_notes(party.id)
        if dialog in ('note', 'delete-note') and can_manage:
            context |= _build_note_dialog(party, dialog, item_id, values)
    elif tab == 'set':
        context |= _build_settings(party, lang, values)
    else:
        context |= _build_log(party, announcements, can_purge)

    status = 422 if error else 200

    return render_template('admin/onsite/index.html', **context), status


def refuse(party: Party, tab: str, error: str):
    """Render the tab after a refused action that has no dialog."""
    flash_error(gettext(error))
    body, _ = render_page(party, tab)
    return body, 422


def _build_opening(party: Party, now: datetime) -> dict:
    settings = onsite_service.find_settings(party.id)
    is_open = onsite_domain_service.is_open(settings, party, now)
    mode = settings.mode if settings else OnsiteMode.auto
    opens_at, closes_at = _get_window(party, settings)

    if is_open:
        label = gettext('Open')
        if mode == OnsiteMode.auto:
            label = gettext(
                'Open until %(date)s', date=format_date(closes_at, 'd. MMMM')
            )
    elif mode == OnsiteMode.auto and now < opens_at:
        label = gettext(
            'Opens on %(date)s', date=format_date(opens_at, 'd. MMMM')
        )
    else:
        label = gettext('Always closed')

    return {'is_open': is_open, 'label': label}


def _get_window(party: Party, settings) -> tuple[datetime, datetime]:
    opens_at = settings.opens_at if settings else None
    closes_at = settings.closes_at if settings else None
    return (
        opens_at or party.starts_at - onsite_domain_service.OPENS_BEFORE_START,
        closes_at or party.ends_at + onsite_domain_service.CLOSES_AFTER_END,
    )


def _build_message_dialog(
    party: Party,
    dialog: str,
    message_id: UUID | None,
    values,
    now: datetime,
    screen_count: int,
) -> dict:
    existing = None
    if dialog != 'new':
        if message_id is not None:
            existing = announcement_repository.find_announcement(
                party.id, AnnouncementID(message_id)
            )
        # A purged message offers no actions.
        if existing is None or not existing.title:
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
        'dialog': dialog,
        'row': build_row(existing, now) if existing else None,
        'values': values,
        'review': review,
    }


def _build_plan(party: Party, now: datetime) -> dict:
    timetable = onsite_service.get_timetable(party, now)
    items = sorted(
        (
            *timetable.now,
            *timetable.next,
            *timetable.later,
            *timetable.without_time,
            *timetable.over,
            *timetable.hidden,
        ),
        key=lambda item: item.starts_at or datetime.max,
    )

    return {
        'items': items,
        'status_labels': TOURNAMENT_STATUS_LABELS,
        'can_view_tournaments': g.user.has_permission('lan_tournament.view'),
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
        'dialog': 'entry',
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


def _get_kind_labels() -> dict[ServerKind, str]:
    return {
        ServerKind.game: gettext('Game'),
        ServerKind.voice: gettext('Voice chat'),
        ServerKind.server: gettext('Server'),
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

    return {'dialog': dialog, 'server': server, 'values': values}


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

    return {'dialog': dialog, 'note': note, 'values': values}


def _build_settings(party: Party, lang: str | None, values) -> dict:
    if lang not in NAME_LOCALES:
        lang = get_locale().language
    if lang not in NAME_LOCALES:
        lang = 'en'

    settings = onsite_service.find_settings(party.id)
    opens_at, closes_at = _get_window(party, settings)

    window = {
        'mode': (settings.mode if settings else OnsiteMode.auto).value,
        'opens_at': to_local_input(opens_at),
        'closes_at': to_local_input(closes_at),
    }
    if values is not None and 'mode' in values:
        window = values

    names = []
    for key, label in NAME_FIELDS:
        value = party_setting_service.find_setting_value(
            party.id, f'display_name.{key.value}.{lang}'
        )
        is_set = bool(value)
        fallback = (
            ''
            if is_set
            else display_name_service.resolve_name(key, lang, party)
        )
        field = f'name_{key.value}'
        if values is not None and field in values:
            value = values[field]
        names.append(
            {
                'field': field,
                'key': key.value,
                'label': label,
                'value': value or '',
                'fallback': fallback,
                'is_set': is_set,
            }
        )

    return {
        'window': window,
        'lang': lang,
        'names': names,
        'preview_nav': display_name_service.resolve_name(
            NameKey.guest_navigation, lang, party
        ),
        'preview_heading': display_name_service.resolve_name(
            NameKey.guest_heading, lang, party
        ),
    }


def _build_log(party: Party, announcements, can_purge: bool) -> dict:
    page = request.args.get('page', default=1, type=int)
    pagination = announcement_log_service.get_entries_for_party(
        party.id, page=max(page, 1)
    )
    user_ids = {e.initiator_id for e in pagination.items if e.initiator_id}

    purge_url = None
    if can_purge:
        purge_url = url_for('.purge_texts_form', party_id=party.id)

    return {
        'rows': build_log_rows(
            pagination.items, {a.id: a.title for a in announcements}
        ),
        'pagination': pagination,
        'users': user_service.get_users_indexed_by_id(user_ids),
        'area_names': {
            'onsite': _resolve_name(NameKey.onsite_admin, party),
            'projector': _resolve_name(NameKey.projector_admin, party),
        },
        'purge_url': purge_url,
    }


def _get_screen_names(party_id: PartyID) -> dict[str, str]:
    """Return the titles of the party's screens, none without the module."""
    if find_spec('byceps.services.projector') is None:
        return {}

    from byceps.services.projector import screen_source_service

    return {
        source.key: source.title
        for source in screen_source_service.get_sources(party_id)
    }


def _find_server_name(party: Party) -> str | None:
    """Return the first host name of the sites that serve this party."""
    return min(
        (
            site.server_name
            for site in site_service.get_sites_for_brand(party.brand_id)
            if site.party_id == party.id
        ),
        default=None,
    )


# -------------------------------------------------------------------- #
# timetable


@blueprint.post('/parties/<party_id>/entries')
@permission_required('onsite.manage')
def entry_create(party_id):
    """Add a timetable entry."""
    party = get_party_or_404(party_id)
    return _save_entry(party, None)


@blueprint.post('/parties/<party_id>/entries/<uuid:entry_id>')
@permission_required('onsite.manage')
def entry_update(party_id, entry_id):
    """Change a timetable entry."""
    party = get_party_or_404(party_id)
    return _save_entry(party, _get_entry_or_404(party, entry_id))


def _save_entry(party: Party, entry: ScheduleEntry | None):
    entry_id = entry.id if entry else None

    def refused(error: str):
        return render_page(
            party,
            'plan',
            dialog='entry',
            item_id=entry_id,
            values=request.form,
            error=error,
        )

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

    flash_success(gettext('Saved.'))
    return redirect_to('.index', party_id=party.id, tab='plan')


@blueprint.post('/parties/<party_id>/entries/<uuid:entry_id>/delete')
@permission_required('onsite.manage')
def entry_delete(party_id, entry_id):
    """Delete a timetable entry."""
    return _change_entry(
        party_id,
        entry_id,
        onsite_service.delete_entry,
        lambda _: gettext('Deleted.'),
    )


@blueprint.post('/parties/<party_id>/entries/<uuid:entry_id>/start')
@permission_required('onsite.manage')
def entry_start(party_id, entry_id):
    """Start a manual entry now."""
    return _change_entry(
        party_id,
        entry_id,
        onsite_service.start_entry_now,
        lambda e: gettext(
            'Running now, ends at %(time)s.',
            time=format_time(e.ends_at, 'short'),
        ),
    )


@blueprint.post('/parties/<party_id>/entries/<uuid:entry_id>/end')
@permission_required('onsite.manage')
def entry_end(party_id, entry_id):
    """End a manual entry now."""
    return _change_entry(
        party_id,
        entry_id,
        onsite_service.end_entry_now,
        lambda _: gettext('Entry ended.'),
    )


@blueprint.post('/parties/<party_id>/entries/<uuid:entry_id>/accept')
@permission_required('onsite.manage')
def entry_accept(party_id, entry_id):
    """Announce the tournament's new start time."""
    return _change_entry(
        party_id,
        entry_id,
        onsite_service.accept_moved_time,
        lambda _: gettext('The new time counts as announced.'),
    )


def _change_entry(party_id, entry_id, writer, describe):
    party = get_party_or_404(party_id)
    entry = _get_entry_or_404(party, entry_id)

    result = writer(party.id, entry.id, initiator_id=g.user.id)
    if result.is_err():
        return refuse(party, 'plan', result.unwrap_err())

    flash_success(describe(result.unwrap()))
    return redirect_to('.index', party_id=party.id, tab='plan')


# -------------------------------------------------------------------- #
# servers


@blueprint.post('/parties/<party_id>/servers')
@permission_required('onsite.manage')
def server_create(party_id):
    """Add a server address."""
    party = get_party_or_404(party_id)
    return _save_server(party, None)


@blueprint.post('/parties/<party_id>/servers/<uuid:server_id>')
@permission_required('onsite.manage')
def server_update(party_id, server_id):
    """Change a server address."""
    party = get_party_or_404(party_id)
    return _save_server(party, _get_server_or_404(party, server_id))


def _save_server(party: Party, server):
    def refused(error: str):
        return render_page(
            party,
            'server',
            dialog='server',
            item_id=server.id if server else None,
            values=request.form,
            error=error,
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

    flash_success(gettext('Saved.'))
    return redirect_to('.index', party_id=party.id, tab='server')


@blueprint.post('/parties/<party_id>/servers/<uuid:server_id>/visibility')
@permission_required('onsite.manage')
def server_set_visibility(party_id, server_id):
    """Show or hide a server address."""
    party = get_party_or_404(party_id)
    server = _get_server_or_404(party, server_id)

    result = onsite_service.set_server_visibility(
        party.id,
        server.id,
        hidden=request.form.get('hidden') == '1',
        initiator_id=g.user.id,
    )
    if result.is_err():
        return refuse(party, 'server', result.unwrap_err())

    flash_success(gettext('Saved.'))
    return redirect_to('.index', party_id=party.id, tab='server')


@blueprint.post('/parties/<party_id>/servers/<uuid:server_id>/delete')
@permission_required('onsite.manage')
def server_delete(party_id, server_id):
    """Delete a server address."""
    party = get_party_or_404(party_id)
    server = _get_server_or_404(party, server_id)

    result = onsite_service.delete_server(
        party.id, server.id, initiator_id=g.user.id
    )
    if result.is_err():
        return refuse(party, 'server', result.unwrap_err())

    flash_success(gettext('Deleted.'))
    return redirect_to('.index', party_id=party.id, tab='server')


# -------------------------------------------------------------------- #
# notes


@blueprint.post('/parties/<party_id>/notes')
@permission_required('onsite.manage')
def note_create(party_id):
    """Add a piece of venue information."""
    party = get_party_or_404(party_id)
    return _save_note(party, None)


@blueprint.post('/parties/<party_id>/notes/<uuid:note_id>')
@permission_required('onsite.manage')
def note_update(party_id, note_id):
    """Change a piece of venue information."""
    party = get_party_or_404(party_id)
    return _save_note(party, _get_note_or_404(party, note_id))


def _save_note(party: Party, note):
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
        return render_page(
            party,
            'info',
            dialog='note',
            item_id=note.id if note else None,
            values=request.form,
            error=result.unwrap_err(),
        )

    flash_success(gettext('Saved.'))
    return redirect_to('.index', party_id=party.id, tab='info')


@blueprint.post('/parties/<party_id>/notes/<uuid:note_id>/delete')
@permission_required('onsite.manage')
def note_delete(party_id, note_id):
    """Delete a piece of venue information."""
    party = get_party_or_404(party_id)
    note = _get_note_or_404(party, note_id)

    result = onsite_service.delete_note(
        party.id, note.id, initiator_id=g.user.id
    )
    if result.is_err():
        return refuse(party, 'info', result.unwrap_err())

    flash_success(gettext('Deleted.'))
    return redirect_to('.index', party_id=party.id, tab='info')


# -------------------------------------------------------------------- #
# settings and names


@blueprint.post('/parties/<party_id>/settings')
@permission_required('onsite.manage')
def settings_update(party_id):
    """Set when the guest page is open."""
    party = get_party_or_404(party_id)

    def refused(error: str):
        return render_page(party, 'set', values=request.form, error=error)

    try:
        mode = OnsiteMode(request.form.get('mode'))
    except ValueError:
        return refused(INVALID_INPUT_ERROR)

    times: dict[str, datetime | None] = {}
    defaults = _get_window(party, None)
    for field, default in zip(('opens_at', 'closes_at'), defaults, strict=True):
        raw = request.form.get(field, '')
        # The default is not stored: it follows the party's dates.
        if not raw or raw == to_local_input(default):
            times[field] = None
            continue

        times[field] = parse_local_input(raw)
        if times[field] is None:
            return refused(INVALID_TIME_ERROR)

    result = onsite_service.set_settings(
        party.id,
        mode=mode,
        opens_at=times['opens_at'],
        closes_at=times['closes_at'],
        initiator_id=g.user.id,
    )
    if result.is_err():
        return refused(result.unwrap_err())

    flash_success(gettext('Saved.'))
    return redirect_to('.index', party_id=party.id, tab='set')


@blueprint.post('/parties/<party_id>/names')
@permission_required('onsite.manage')
def names_update(party_id):
    """Set or reset the names of the areas and the guest page."""
    party = get_party_or_404(party_id)

    lang = request.form.get('locale')
    if lang not in NAME_LOCALES:
        abort(400)

    reset = request.form.get('reset')
    names = {}
    for key, _ in NAME_FIELDS:
        field = f'name_{key.value}'
        if key.value == reset:
            names[key] = ''
        elif field in request.form:
            names[key] = request.form[field].strip()

    def refused(error: str):
        return render_page(
            party, 'set', values=request.form, error=error, lang=lang
        )

    if any(
        len(value) > display_name_service.MAX_NAME_LENGTH
        for value in names.values()
    ):
        return refused(display_name_service.NAME_TOO_LONG_ERROR)

    for key, value in names.items():
        result = display_name_service.set_name(
            party.id, key, lang, value, initiator_id=g.user.id
        )
        if result.is_err():
            return refused(result.unwrap_err())

    flash_success(gettext('Saved.'))
    return redirect_to('.index', party_id=party.id, tab='set', lang=lang)


# -------------------------------------------------------------------- #
# purge


@blueprint.get('/parties/<party_id>/purge-texts')
@permission_required('announcement.purge_texts')
def purge_texts_form(party_id):
    """Ask for confirmation before all message texts are deleted."""
    party = get_party_or_404(party_id)
    return _render_purge_page(party)


@blueprint.post('/parties/<party_id>/purge-texts')
@permission_required('announcement.purge_texts')
def purge_texts(party_id):
    """Delete the texts of all messages of the party."""
    party = get_party_or_404(party_id)

    if not request.form.get('confirm'):
        return _render_purge_page(
            party, error=gettext('Please confirm the deletion.')
        ), 422

    result = announcement_purge_service.purge_texts(
        party, initiator_id=g.user.id
    )
    if result.is_err():
        return _render_purge_page(
            party, error=gettext(result.unwrap_err())
        ), 422

    count = result.unwrap()
    if count:
        messages = ngettext('%(num)s message', '%(num)s messages', count)
        flash_success(
            gettext('Texts deleted: %(messages)s.', messages=messages)
        )
    else:
        flash_success(gettext('Texts deleted.'))
    return redirect_to('.purge_texts_form', party_id=party.id)


def _render_purge_page(party: Party, *, error: str | None = None):
    now = datetime.utcnow()
    count = announcement_purge_service.count_messages_with_text(party.id)
    return render_template(
        'admin/onsite/purge_texts.html',
        party=party,
        page_title=_resolve_name(NameKey.onsite_admin, party),
        count=count,
        is_over=now >= party.ends_at,
        purged=announcement_log_service.has_entry(party.id, 'texts-purged')
        and not announcement_purge_service.has_stored_texts(party.id),
        can_view=g.user.has_permission('onsite.view')
        and g.user.has_permission('announcement.view_log'),
        error=error,
    )


# -------------------------------------------------------------------- #
# lookups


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


def get_party_or_404(party_id: str) -> Party:
    """Return the party with that ID, or abort."""
    # PostgreSQL rejects NUL characters with an error.
    if '\x00' in party_id:
        abort(404)

    party = party_service.find_party(PartyID(party_id))
    if party is None:
        abort(404)
    return party


def _get_entry_or_404(party: Party, entry_id: UUID | None) -> ScheduleEntry:
    entry = None
    if entry_id is not None:
        entry = onsite_service.find_entry(party.id, ScheduleEntryID(entry_id))
    if entry is None:
        abort(404)
    return entry


def _get_server_or_404(party: Party, server_id: UUID | None):
    server = None
    if server_id is not None:
        server = onsite_service.find_server(party.id, ServerID(server_id))
    if server is None:
        abort(404)
    return server


def _get_note_or_404(party: Party, note_id: UUID | None):
    note = None
    if note_id is not None:
        note = onsite_service.find_note(party.id, NoteID(note_id))
    if note is None:
        abort(404)
    return note


# Registers the POST routes of the messages.
from . import message_views  # noqa: E402, F401
