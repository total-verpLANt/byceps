"""
byceps.services.projector.blueprints.admin.broadcast_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Editor, release and templates of the screen announcements. Only the POST
of the release dialog releases anything.
"""

from datetime import datetime, timedelta
from math import ceil
from uuid import UUID

from flask import abort, current_app, g, request, url_for
from flask_babel import format_time, gettext, lazy_gettext

from byceps.services.announcement import (
    announcement_delivery_service,
    announcement_domain_service as rules,
    announcement_repository,
    announcement_service,
    announcement_template_service as template_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    CONFIRM_SENSITIVE_ERROR,
    INVALID_INPUT_ERROR,
    INVALID_TIME_ERROR,
    parse_local_input,
    to_local_input,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import (
    Accent,
    Announcement,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementID,
    AnnouncementPriority,
    AnnouncementStatus,
    AnnouncementTemplate,
    DisplayMode,
    Origin,
)
from byceps.services.party.models import Party
from byceps.services.projector import screen_source_service
from byceps.services.projector.models import ScreenSource
from byceps.util.framework.flash import flash_success
from byceps.util.result import Err, Ok, Result
from byceps.util.views import permission_required, redirect_to

from .views import (
    _get_party_or_404,
    _get_server_names,
    _render_page,
    _resolve_name,
    blueprint,
    get_template_ref,
    MODE_LABELS,
    ORIENTATION_LABELS,
)


NO_SCREEN_ERROR = 'Please choose at least one screen.'
START_NOT_IN_FUTURE_ERROR = 'The start time must be in the future.'
PARTY_OVER_ERROR = 'The party is over by then.'
ENDED_ERROR = (
    'This announcement has ended in the meantime.'
    ' You can release your text as a new one.'
)

ACCENT_LABELS = {
    Accent.orange: lazy_gettext('GV orange'),
    Accent.blue: lazy_gettext('Blue'),
    Accent.green: lazy_gettext('Green'),
    Accent.red: lazy_gettext('Red'),
}
MODE_HINTS = {
    DisplayMode.banner: lazy_gettext(
        'A strip at the edge, the content keeps running.'
    ),
    DisplayMode.fullscreen: lazy_gettext(
        'Replaces the content while the announcement runs.'
    ),
    DisplayMode.rotation: lazy_gettext(
        'Fullscreen, taking turns with the normal content.'
    ),
}
REACHES = ('none', 'feed', 'pin')
DEFAULT_MINUTES = 10

_FIELDS = (
    'title',
    'highlight',
    'body',
    'mode',
    'at_top',
    'accent',
    'minutes',
    'shown_minutes',
    'seconds',
    'sensitive',
    'all_screens',
    'reach',
    'start',
    'start_at',
    'expected_revision',
    'template',
    'template_id',
    'builtin_key',
    'confirm_sensitive',
)


# -------------------------------------------------------------------- #
# editor pages


@blueprint.get('/parties/<party_id>/broadcasts/new')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_new(party_id):
    """Prepare a new announcement, maybe from a template or an old one."""
    party = _get_party_or_404(party_id)
    now = datetime.utcnow()
    sources = screen_source_service.get_sources(party.id)

    values = _new_values(sources, request.args.get('screen'), now)
    if 'tpl' in request.args:
        template = _get_template_or_404(party, request.args['tpl'])
        values |= _template_values(template)
    elif 'again' in request.args:
        old = _get_message_or_404(party, request.args['again'])
        if not old.title:
            abort(404)
        newest = max(old.updates, key=lambda u: u.created_at, default=None)
        values |= {
            'title': old.title,
            'highlight': old.highlight,
            'body': newest.text if newest else old.body,
            'accent': old.accent.value,
            'mode': old.display_mode.value,
            'sensitive': '1' if old.sensitive else '',
        }

    return _render_editor(party, None, values)


@blueprint.get('/parties/<party_id>/broadcasts/<uuid:message_id>')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_edit(party_id, message_id):
    """Change an announcement; the running version stays until release."""
    party = _get_party_or_404(party_id)
    a = _get_message_or_404(party, message_id)
    now = datetime.utcnow()

    if a.origin is Origin.onsite:
        if (
            'onsite_admin.index' not in current_app.view_functions
            or not g.user.has_permission('onsite.view')
        ):
            abort(404)
        return redirect_to(
            'onsite_admin.index',
            party_id=party.id,
            tab='news',
            dialog='edit',
            id=a.id,
        )

    if not a.title:
        abort(404)

    # A closed message cannot run again: send a copy.
    if _is_closed(a, now):
        return redirect_to('.broadcast_new', party_id=party.id, again=a.id)

    sources = screen_source_service.get_sources(party.id)
    values = _stored_values(a, sources, now)
    dialog = request.args.get('dialog')
    error = None
    if dialog == 'release':
        parsed = _parse(values, a, party, sources, now, action='review')
        if parsed.is_err():
            dialog, error = None, parsed.unwrap_err()

    return _render_editor(party, a, values, dialog=dialog, error=error)


@blueprint.post('/parties/<party_id>/broadcasts')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_create(party_id):
    """Handle a button of the editor for a new announcement."""
    return _handle_editor(_get_party_or_404(party_id), None)


@blueprint.post('/parties/<party_id>/broadcasts/<uuid:message_id>')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_save(party_id, message_id):
    """Handle a button of the editor for an existing announcement."""
    party = _get_party_or_404(party_id)
    return _handle_editor(party, _get_own_message_or_404(party, message_id))


def _handle_editor(party: Party, a: Announcement | None):
    """Review, save a draft or template, or load a template."""
    now = datetime.utcnow()
    sources = screen_source_service.get_sources(party.id)
    values = _read_form()
    action = request.form.get('action')

    if action != 'template' and _is_closed(a, now):
        return _render_editor(party, None, values, error=ENDED_ERROR)

    if action == 'back':
        return _render_editor(party, a, values)

    if action == 'load-template':
        if values.get('template'):
            template = _get_template_or_404(party, values['template'])
            values |= _template_values(template)
        return _render_editor(party, a, values)

    if action == 'template':
        return _save_as_template(party, a, values)

    action = 'draft' if action == 'draft' else 'review'
    parsed = _parse(values, a, party, sources, now, action=action)
    if parsed.is_err():
        return _render_editor(party, a, values, error=parsed.unwrap_err())
    draft, revision = parsed.unwrap()

    if action == 'review':
        return _render_editor(party, a, values, dialog='release')

    result = _write(party, a, draft, revision)
    if result.is_err():
        return _render_editor(party, a, values, error=result.unwrap_err())

    flash_success(gettext('Draft saved.'))
    return redirect_to('.index', party_id=party.id, tab='news')


@blueprint.post('/parties/<party_id>/broadcasts/release')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_release_new(party_id):
    """Release a new announcement."""
    return _release(_get_party_or_404(party_id), None)


@blueprint.post('/parties/<party_id>/broadcasts/<uuid:message_id>/release')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_release(party_id, message_id):
    """Release a draft, or the new version of an announcement."""
    party = _get_party_or_404(party_id)
    return _release(party, _get_own_message_or_404(party, message_id))


def _release(party: Party, a: Announcement | None):
    now = datetime.utcnow()
    sources = screen_source_service.get_sources(party.id)
    values = _read_form()

    if _is_closed(a, now):
        return _render_editor(party, None, values, error=ENDED_ERROR)

    # Everything is checked again: the review step is not trusted.
    parsed = _parse(values, a, party, sources, now, action='release')
    if parsed.is_err():
        error = parsed.unwrap_err()
        dialog = 'release' if error == CONFIRM_SENSITIVE_ERROR else None
        return _render_editor(party, a, values, dialog=dialog, error=error)
    draft, revision = parsed.unwrap()

    result = _write(party, a, draft, revision)
    if result.is_err():
        return _render_editor(party, a, values, error=result.unwrap_err())

    scheduled = result.unwrap().publish_at > datetime.utcnow()
    flash_success(gettext('Scheduled.') if scheduled else gettext('Released.'))
    screen = next(iter(result.unwrap().screen_keys), None)
    return redirect_to('.index', party_id=party.id, tab='over', screen=screen)


def _is_closed(a: Announcement | None, now: datetime) -> bool:
    return a is not None and rules.status_at(a, now) not in (
        AnnouncementStatus.draft,
        AnnouncementStatus.scheduled,
        AnnouncementStatus.active,
    )


def _write(
    party: Party,
    a: Announcement | None,
    draft: AnnouncementDraft,
    revision: int,
) -> Result[Announcement, str]:
    if a is None:
        return announcement_service.create_announcement(
            party.id, draft, initiator_id=g.user.id, module=Origin.projector
        )

    return announcement_service.edit_announcement(
        party.id,
        a.id,
        draft,
        revision,
        initiator_id=g.user.id,
        module=Origin.projector,
    )


# -------------------------------------------------------------------- #
# actions of the list


@blueprint.post('/parties/<party_id>/broadcasts/<uuid:message_id>/delete')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_delete(party_id, message_id):
    """Delete a draft or scheduled announcement."""
    party = _get_party_or_404(party_id)
    a = _get_own_message_or_404(party, message_id)

    revision = request.form.get('expected_revision', type=int)
    if revision is None:
        error = announcement_service.STALE_ERROR
    else:
        result = announcement_service.delete(
            party.id,
            a.id,
            revision,
            initiator_id=g.user.id,
            module=Origin.projector,
        )
        if result.is_ok():
            flash_success(gettext('Deleted.'))
            return redirect_to('.index', party_id=party.id, tab='news')
        error = result.unwrap_err()

    return _render_page(party, 'news', error=error)


@blueprint.post('/parties/<party_id>/broadcasts/<uuid:message_id>/extend')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_extend(party_id, message_id):
    """Let an announcement run five minutes longer."""
    return _change_running(
        party_id,
        message_id,
        announcement_service.extend,
        lambda a: gettext(
            'Runs until %(time)s.',
            time=format_time(rules.air_ends_at(a), 'short'),
        ),
    )


@blueprint.post('/parties/<party_id>/broadcasts/<uuid:message_id>/end')
@permission_required('projector.view')
@permission_required('announcement.publish')
def broadcast_end(party_id, message_id):
    """Take an announcement off all screens."""
    return _change_running(
        party_id,
        message_id,
        announcement_service.end_broadcast,
        lambda a: gettext('Ended.'),
    )


def _change_running(party_id: str, message_id: UUID, writer, describe):
    """Call a writer on a message of either origin."""
    party = _get_party_or_404(party_id)
    a = _get_message_or_404(party, message_id)
    tab = 'over' if request.form.get('tab') == 'over' else 'news'

    revision = request.form.get('expected_revision', type=int)
    if revision is None:
        return _render_page(party, tab, error=announcement_service.STALE_ERROR)

    result = writer(
        party.id,
        a.id,
        revision,
        initiator_id=g.user.id,
        module=Origin.projector,
    )
    if result.is_err():
        return _render_page(party, tab, error=result.unwrap_err())

    flash_success(describe(result.unwrap()))
    return redirect_to('.index', party_id=party.id, tab=tab)


# -------------------------------------------------------------------- #
# templates


@blueprint.get('/parties/<party_id>/templates/edit')
@permission_required('projector.view')
@permission_required('announcement.publish')
def template_edit(party_id):
    """Edit a template, or a new one."""
    party = _get_party_or_404(party_id)
    sources = screen_source_service.get_sources(party.id)
    values = _new_values(sources, None, datetime.utcnow())

    template = None
    if 'tpl' in request.args:
        template = _get_template_or_404(party, request.args['tpl'])
        values |= _template_values(template)
        values |= {
            'template_id': str(template.id or ''),
            'builtin_key': template.builtin_key or '',
        }

    return _render_template_editor(
        party, template, values, dialog=request.args.get('dialog')
    )


@blueprint.post('/parties/<party_id>/templates')
@permission_required('projector.view')
@permission_required('announcement.publish')
def template_save(party_id):
    """Create or change a template."""
    party = _get_party_or_404(party_id)
    values = _read_form()
    template = _find_posted_template(party, values)

    try:
        accent = Accent(values.get('accent'))
        mode = DisplayMode(values.get('mode'))
    except ValueError:
        return _render_template_editor(
            party, template, values, error=INVALID_INPUT_ERROR
        )

    minutes = _parse_number(values.get('minutes', ''))
    if minutes is None:
        return _render_template_editor(
            party, template, values, error=template_service.MINUTES_ERROR
        )

    result = template_service.save_template(
        party.id,
        template_id=template.id if template else None,
        builtin_key=template.builtin_key if template else None,
        title=values.get('title', ''),
        highlight=values.get('highlight', ''),
        body=values.get('body', '').replace('\r\n', '\n'),
        accent=accent,
        display_mode=mode,
        minutes=minutes,
        sensitive=bool(values.get('sensitive')),
        initiator_id=g.user.id,
    )
    if result.is_err():
        return _render_template_editor(
            party, template, values, error=result.unwrap_err()
        )

    flash_success(gettext('Template saved.'))
    return redirect_to('.index', party_id=party.id, tab='tpl')


@blueprint.post('/parties/<party_id>/templates/delete')
@permission_required('projector.view')
@permission_required('announcement.publish')
def template_delete(party_id):
    """Delete a template."""
    party = _get_party_or_404(party_id)
    template = _find_posted_template(party, _read_form())
    if template is None:
        abort(404)

    result = template_service.delete_template(
        party.id,
        template_id=template.id,
        builtin_key=template.builtin_key,
        initiator_id=g.user.id,
    )
    if result.is_err():
        return _render_page(party, 'tpl', error=result.unwrap_err())

    flash_success(gettext('Template deleted.'))
    return redirect_to('.index', party_id=party.id, tab='tpl')


def _save_as_template(party: Party, a: Announcement | None, values: dict):
    """Store the typed message as a template, without the highlight."""
    try:
        accent = Accent(values.get('accent'))
        mode = DisplayMode(values.get('mode'))
    except ValueError:
        return _render_editor(party, a, values, error=INVALID_INPUT_ERROR)

    minutes = _parse_number(values.get('minutes', ''))
    if minutes is None:
        return _render_editor(
            party, a, values, error=template_service.MINUTES_ERROR
        )

    result = template_service.save_template(
        party.id,
        title=values.get('title', ''),
        highlight='',
        body=values.get('body', '').replace('\r\n', '\n'),
        accent=accent,
        display_mode=mode,
        minutes=minutes,
        sensitive=bool(values.get('sensitive')),
        initiator_id=g.user.id,
    )
    if result.is_err():
        return _render_editor(party, a, values, error=result.unwrap_err())

    flash_success(gettext('Saved as a template, without the highlight.'))
    return _render_editor(party, a, values)


# -------------------------------------------------------------------- #
# values of the form


def _read_form() -> dict:
    values: dict = {
        name: request.form[name] for name in _FIELDS if name in request.form
    }
    values['screen_keys'] = request.form.getlist('screen_key')
    return values


def _new_values(
    sources: list[ScreenSource], screen: str | None, now: datetime
) -> dict:
    keys = [s.key for s in sources]
    if screen not in keys:
        screen = keys[0] if keys else None

    # In ten minutes, rounded up to five.
    later = now + timedelta(minutes=10)
    later += timedelta(minutes=-later.minute % 5)
    later = later.replace(second=0, microsecond=0)

    return {
        'title': '',
        'highlight': '',
        'body': '',
        'mode': DisplayMode.banner.value,
        'at_top': '',
        'accent': Accent.orange.value,
        'minutes': str(DEFAULT_MINUTES),
        'shown_minutes': '',
        'seconds': '15',
        'sensitive': '',
        'all_screens': '',
        'screen_keys': [screen] if screen else [],
        'reach': 'none',
        'start': '',
        'start_at': to_local_input(later),
    }


def _stored_values(
    a: Announcement, sources: list[ScreenSource], now: datetime
) -> dict:
    values = _new_values(sources, None, now)

    if rules.is_on_air(a, now):
        duration = rules.air_ends_at(a) - now
    else:
        duration = a.expires_at - a.publish_at
    minutes = ceil(duration.total_seconds() / 60)
    minutes = min(
        template_service.MAX_MINUTES,
        max(template_service.MIN_MINUTES, minutes),
    )

    pin_ends_at = rules.pin_ends_at(a)
    # The times of a draft only tell how long the pin will last.
    if pin_ends_at is not None and (a.is_draft or pin_ends_at > now):
        reach = 'pin'
    else:
        reach = 'feed' if a.in_guest_feed else 'none'

    known = {s.key for s in sources}
    values |= {
        'title': a.title,
        'highlight': a.highlight,
        'body': a.body,
        'mode': a.display_mode.value,
        'at_top': '1' if a.banner_at_top else '',
        'accent': a.accent.value,
        'minutes': str(minutes),
        'shown_minutes': str(minutes),
        'seconds': str(a.seconds_per_round),
        'sensitive': '1' if a.sensitive else '',
        'all_screens': '1' if a.all_screens else '',
        # A screen that no longer exists has no checkbox and is dropped.
        'screen_keys': [key for key in a.screen_keys if key in known],
        'reach': reach,
        'expected_revision': str(a.revision),
    }
    if a.publish_at > now:
        values |= {'start': '1', 'start_at': to_local_input(a.publish_at)}

    return values


def _template_values(template: AnnouncementTemplate) -> dict:
    # Website visibility stays as it is, also for personal details.
    return {
        'title': template.title,
        'highlight': template.highlight,
        'body': template.body,
        'accent': template.accent.value,
        'mode': template.display_mode.value,
        'minutes': str(template.minutes),
        'shown_minutes': '',
        'sensitive': '1' if template.sensitive else '',
    }


def _parse_number(value: str) -> int | None:
    if len(value) > 6:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _parse(
    values: dict,
    a: Announcement | None,
    party: Party,
    sources: list[ScreenSource],
    now: datetime,
    *,
    action: str,
) -> Result[tuple[AnnouncementDraft, int], str]:
    """Return draft and expected revision for `review`, `release` or
    `draft`. What the editor does not show is kept.
    """
    revision = 0
    if a is not None:
        sent = _parse_number(values.get('expected_revision', ''))
        if sent != a.revision:
            return Err(announcement_service.STALE_ERROR)
        revision = a.revision

    keys = tuple(dict.fromkeys(values['screen_keys']))
    if not set(keys) <= {s.key for s in sources}:
        return Err(rules.UNKNOWN_SCREEN_ERROR)

    try:
        mode = DisplayMode(values.get('mode'))
        accent = Accent(values.get('accent'))
    except ValueError:
        return Err(INVALID_INPUT_ERROR)
    reach = values.get('reach')
    if reach not in REACHES:
        return Err(INVALID_INPUT_ERROR)

    minutes = _parse_number(values.get('minutes', ''))
    if minutes is None or not (
        template_service.MIN_MINUTES <= minutes <= template_service.MAX_MINUTES
    ):
        return Err(template_service.MINUTES_ERROR)
    seconds = _parse_number(values.get('seconds', ''))
    if seconds is None:
        return Err(rules.SECONDS_PER_ROUND_ERROR)

    running = None
    if a is not None:
        if rules.status_at(a, now) is AnnouncementStatus.active:
            running = a
    if running and action == 'draft':
        return Err(announcement_service.ALREADY_PUBLISHED_ERROR)
    # An unchanged duration keeps the stored times with their seconds.
    kept = None
    if values.get('minutes') == values.get('shown_minutes'):
        kept = a

    if running:
        # It went live while the editor was open.
        if values.get('start') and (
            values.get('start_at') != to_local_input(running.publish_at)
        ):
            return Err(announcement_service.ALREADY_PUBLISHED_ERROR)
        publish_at = running.publish_at
    elif values.get('start'):
        entered = values.get('start_at', '')
        if a is not None and entered == to_local_input(a.publish_at):
            publish_at = a.publish_at
        else:
            planned = parse_local_input(entered)
            if planned is None:
                return Err(INVALID_TIME_ERROR)
            publish_at = planned
        if publish_at <= now:
            return Err(START_NOT_IN_FUTURE_ERROR)
    else:
        publish_at = now

    if running and kept:
        # The editor showed the time on the screens.
        expires_at = running.expires_at
        if reach != 'pin' and rules.is_on_air(running, now):
            expires_at = rules.air_ends_at(running)
        elif reach != 'pin':
            # A pin that ended since the review had shown less time.
            shown_end = now + timedelta(minutes=minutes)
            expires_at = min(expires_at, shown_end)
    else:
        start = now if running else publish_at
        if start >= party.ends_at:
            return Err(PARTY_OVER_ERROR)
        duration = timedelta(minutes=minutes)
        if kept:
            duration = kept.expires_at - kept.publish_at
        expires_at = min(party.ends_at, start + duration)

    pinned_until = None
    if reach == 'pin':
        pinned_until = expires_at
        if kept and kept.pinned_until is not None:
            if running:
                if kept.pinned_until > now:
                    pinned_until = kept.pinned_until
            else:
                pinned_until = rules.move_pin_end(kept, publish_at, expires_at)

    sensitive = bool(values.get('sensitive'))
    hide_after_expiry = sensitive
    if a is not None:
        hide_after_expiry = a.hide_after_expiry or (
            sensitive and not a.sensitive
        )
    at_top = a.banner_at_top if a else False
    if 'at_top' in values:
        at_top = bool(values['at_top'])
    all_screens = bool(values.get('all_screens')) and reach != 'pin'
    if all_screens or reach == 'pin':
        keys = ()

    def clean(name: str) -> str:
        return values.get(name, '').replace('\r\n', '\n').strip()

    draft = AnnouncementDraft(
        origin=Origin.projector,
        title=clean('title'),
        highlight=clean('highlight'),
        body=clean('body'),
        screen_text=a.screen_text if a else '',
        category=a.category if a else AnnouncementCategory.orga,
        priority=a.priority if a else AnnouncementPriority.normal,
        sensitive=sensitive,
        in_guest_feed=reach != 'none',
        screen_keys=keys,
        all_screens=all_screens,
        display_mode=mode,
        banner_at_top=at_top,
        accent=accent,
        seconds_per_round=seconds,
        is_draft=action == 'draft',
        publish_at=publish_at,
        expires_at=expires_at,
        pinned_until=pinned_until,
        hide_after_expiry=hide_after_expiry,
    )

    if action != 'draft' and not (reach == 'pin' or all_screens or keys):
        return Err(NO_SCREEN_ERROR)

    validation = rules.validate_draft(
        draft, now, stored_title=a.title if a else None
    )
    if validation.is_err():
        return Err(validation.unwrap_err())

    if (
        action == 'release'
        and sensitive
        and draft.in_guest_feed
        and not values.get('confirm_sensitive')
    ):
        return Err(CONFIRM_SENSITIVE_ERROR)

    return Ok((draft, revision))


# -------------------------------------------------------------------- #
# rendering


def _render_editor(
    party: Party,
    a: Announcement | None,
    values: dict,
    *,
    dialog: str | None = None,
    error: str | None = None,
):
    now = datetime.utcnow()
    status = None if a is None else rules.status_at(a, now)
    if a is not None and error == announcement_service.STALE_ERROR:
        # After this notice the typed text can replace the other change.
        # Its times are not the ones that the form shows.
        values = values | {
            'expected_revision': str(a.revision),
            'shown_minutes': '',
        }
    if a is None:
        save_url = url_for('.broadcast_create', party_id=party.id)
        release_url = url_for('.broadcast_release_new', party_id=party.id)
    else:
        save_url = url_for(
            '.broadcast_save', party_id=party.id, message_id=a.id
        )
        release_url = url_for(
            '.broadcast_release', party_id=party.id, message_id=a.id
        )

    if dialog == 'delete' and status not in (
        AnnouncementStatus.draft,
        AnnouncementStatus.scheduled,
    ):
        dialog = None

    newest = None
    if a is not None:
        newest = max(a.updates, key=lambda u: u.created_at, default=None)

    editor = _editor_context(party, values) | {
        'template_mode': False,
        'message': a,
        'running': status is AnnouncementStatus.active,
        'on_air': a is not None and rules.is_on_air(a, now),
        'deletable': status
        in (AnnouncementStatus.draft, AnnouncementStatus.scheduled),
        'fallback_text': newest.text if newest else '',
        'save_url': save_url,
        'release_url': release_url,
        'editor_dialog': dialog,
        'templates': template_service.get_templates(party.id),
        'template_ref': get_template_ref,
        'strip_items': [
            item
            for item in announcement_delivery_service.get_strip(party.id, now)
            if a is None or item.id != a.id
        ],
    }
    if dialog == 'release':
        editor['review'] = _build_review(party, a, values, editor, now)

    return _render_page(party, 'news', error=error, editor=editor)


def _render_template_editor(
    party: Party,
    template: AnnouncementTemplate | None,
    values: dict,
    *,
    dialog: str | None = None,
    error: str | None = None,
):
    editor = _editor_context(party, values) | {
        'template_mode': True,
        'template': template,
        'template_ref_value': (
            get_template_ref(template) if template else None
        ),
        'message': None,
        'running': False,
        'on_air': False,
        'deletable': False,
        'fallback_text': '',
        'save_url': url_for('.template_save', party_id=party.id),
        'editor_dialog': dialog if dialog == 'delete' and template else None,
    }

    return _render_page(party, 'tpl', error=error, editor=editor)


def _editor_context(party: Party, values: dict) -> dict:
    server_names = _get_server_names(party)
    sources = screen_source_service.get_sources(party.id)
    preview_urls = {
        s.key: f'https://{server_names[0]}{s.path}?embedded=1'
        for s in sources
        if server_names
    }
    chosen = next(
        (s for s in sources if s.key in values['screen_keys']),
        sources[0] if sources else None,
    )

    return {
        'editing': True,
        'preview_script': True,
        'form': values,
        'preview_urls': preview_urls,
        'preview_source': chosen,
        'accents': ACCENT_LABELS,
        'mode_hints': MODE_HINTS,
        'modes': MODE_LABELS,
        'orientation_labels': ORIENTATION_LABELS,
        'nav_name': _resolve_name(NameKey.guest_navigation, party),
    }


def _build_review(
    party: Party,
    a: Announcement | None,
    values: dict,
    editor: dict,
    now: datetime,
) -> dict:
    """Describe the outcome of a release of the typed values."""
    sources = screen_source_service.get_sources(party.id)
    draft, _ = _parse(values, a, party, sources, now, action='review').unwrap()

    everywhere = draft.all_screens or draft.pinned_until is not None
    targets = [s for s in sources if everywhere or s.key in draft.screen_keys]
    if everywhere:
        screens = gettext('All (%(number)s)', number=len(targets))
    else:
        screens = ', '.join(s.title for s in targets)

    others = []
    if draft.display_mode is not DisplayMode.banner:
        others = [
            ' · '.join(filter(None, (other.title, other.highlight)))
            for other in announcement_repository.get_announcements_for_party(
                party.id
            )
            if (a is None or other.id != a.id)
            and other.display_mode is DisplayMode.fullscreen
            and any(
                rules.select_for_screen([other], s.key, now) for s in targets
            )
        ]

    return {
        'draft': draft,
        'screens': screens,
        'others': others,
        'planned': draft.publish_at > now,
        # A pin ends before the message.
        'ends_at': draft.pinned_until or draft.expires_at,
        'text': editor['fallback_text'] or draft.body,
        'source': next(
            (s for s in targets if s.key in values['screen_keys'][:1]),
            targets[0] if targets else None,
        ),
        'ask': draft.sensitive and draft.in_guest_feed,
    }


# -------------------------------------------------------------------- #
# lookups


def _get_message_or_404(party: Party, value: str | UUID) -> Announcement:
    try:
        message_id = AnnouncementID(UUID(str(value)))
    except ValueError:
        abort(404)

    found = announcement_repository.find_announcement(party.id, message_id)
    if found is None:
        abort(404)
    return found


def _get_own_message_or_404(party: Party, message_id: UUID) -> Announcement:
    """Return a message of this area: Vor Ort edits its own ones."""
    found = _get_message_or_404(party, message_id)
    if found.origin is not Origin.projector:
        abort(404)
    return found


def _get_template_or_404(party: Party, ref: str) -> AnnouncementTemplate:
    for template in template_service.get_templates(party.id):
        if get_template_ref(template) == ref:
            return template
    abort(404)


def _find_posted_template(
    party: Party, values: dict
) -> AnnouncementTemplate | None:
    """Return the template that the form names, `None` for a new one."""
    if values.get('template_id'):
        return _get_template_or_404(party, values['template_id'])
    if values.get('builtin_key'):
        return _get_template_or_404(party, f'builtin:{values["builtin_key"]}')
    return None
