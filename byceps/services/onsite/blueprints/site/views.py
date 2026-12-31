"""
byceps.services.onsite.blueprints.site.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The guest page. Guests get plain view models only. With `?edit=1`,
permitted orgas get the edit mode; its POST routes are in `edit_views`.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib.util import find_spec
import math
import re
from uuid import UUID

from flask import (
    abort,
    g,
    jsonify,
    render_template,
    request,
    Response,
    url_for,
)
from flask_babel import (
    format_date,
    format_datetime,
    format_time,
    get_locale,
    gettext,
    to_user_timezone,
)

from byceps.services.announcement import (
    announcement_delivery_service,
    announcement_domain_service,
    announcement_repository,
    display_name_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    build_row,
    format_when,
    MessageRow,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import (
    Announcement,
    AnnouncementID,
    AnnouncementPriority,
    AnnouncementStatus,
    StripItem,
)
from byceps.services.authn.session.models import CurrentUser
from byceps.services.global_setting import global_setting_service
from byceps.services.onsite import (
    onsite_access_service,
    onsite_domain_service,
    onsite_service,
)
from byceps.services.onsite.models import (
    OnsiteMode,
    OnsiteSettings,
    TimetableItem,
)
from byceps.services.party.models import Party, PartyID
from byceps.util.framework.blueprint import create_blueprint
from byceps.util.views import login_required, redirect_to


blueprint = create_blueprint('onsite', __name__)


_REVISION_PATTERN = re.compile('[0-9]{1,9}')

_WAITING = (AnnouncementStatus.draft, AnnouncementStatus.scheduled)

# Linked tournaments further away get no "in ... min".
_SOON = timedelta(minutes=60)


@dataclass(frozen=True, kw_only=True)
class MessageEntry:
    kind: str | None  # `None`: the first text
    time: str
    text: str


@dataclass(frozen=True, kw_only=True)
class MessageView:
    id: AnnouncementID
    title: str
    category: str
    priority: str
    status: str
    unread: bool
    text_revision: int
    kind: str | None  # of the latest update
    text: str
    time: str
    valid_until: str | None
    history: tuple[MessageEntry, ...]
    search_text: str
    # Edit mode only:
    row: MessageRow | None = None
    destinations: tuple[tuple[str, str], ...] = ()  # (icon, text)


@dataclass(frozen=True, kw_only=True)
class EntryView:
    id: UUID
    title: str
    place: str
    state: str
    slot: str | None  # `None`: time to follow
    until: str | None
    minutes: int | None
    moved_from: str | None
    # Edit mode only:
    tournament_url: str | None = None
    can_start: bool = False
    can_end: bool = False
    can_accept: bool = False


@dataclass(frozen=True, kw_only=True)
class ServerView:
    id: UUID
    name: str
    address: str
    kind: str
    hidden: bool = False


@dataclass(frozen=True, kw_only=True)
class NoteView:
    id: UUID
    title: str
    body: str


@dataclass(frozen=True, kw_only=True)
class EditRights:
    page: bool  # timetable, servers, notes
    messages: bool

    @property
    def any(self) -> bool:
        return self.page or self.messages


@dataclass(frozen=True, kw_only=True)
class NavigationItem:
    label: str
    url: str
    unread: int


@blueprint.after_request
def _forbid_caching(response: Response) -> Response:
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/')
@login_required
def index():
    """Show the on-site page of the current party."""
    party = get_party_or_404()
    now = datetime.utcnow()

    if not onsite_access_service.may_view(g.user.id, party.id):
        context = _build_frame_context(party, now)
        return render_template(
            'site/onsite/index.html', gate='denied', **context
        ), 403

    if _is_edit_requested(party):
        return edit_views.render_edit_page(
            party,
            dialog=request.args.get('dialog'),
            raw_item_id=request.args.get('id'),
        )

    settings = onsite_service.find_settings(party.id)
    if not onsite_domain_service.is_open(settings, party, now):
        return render_template(
            'site/onsite/index.html',
            **_build_closed_context(settings, party, now),
        )

    context = build_page_context(party, g.user, now)
    return render_template('site/onsite/index.html', gate=None, **context)


@blueprint.get('/state')
def state():
    """Return the rendered content of the page and the unread count."""
    party = get_party_or_404()
    now = datetime.utcnow()
    edit = _is_edit_requested(party)
    if not edit:
        _require_open_page(party, now)

    context = build_page_context(party, g.user, now, edit=edit)
    html = render_template('site/onsite/_content.html', **context)

    # The edit mode of the messages shows none as unread.
    unread = (
        announcement_delivery_service.count_unread(party.id, g.user.id, now)
        if context['edit_messages']
        else len(context['unread'])
    )

    return jsonify(html=html, unread=unread)


@blueprint.post('/read')
def mark_read():
    """Mark the messages that the page has shown as read."""
    party = get_party_or_404()
    now = datetime.utcnow()
    _require_open_page(party, now)

    revisions = _parse_revisions(request.form.getlist('read'))
    announcement_delivery_service.mark_read(party.id, g.user.id, revisions, now)

    return redirect_to('.index')


@blueprint.app_template_global()
def onsite_navigation() -> NavigationItem | None:
    """Return the navigation entry of the page, if the user may open it."""
    party = g.party
    if not party or not g.user.authenticated:
        return None

    now = datetime.utcnow()
    if not onsite_access_service.may_view(g.user.id, party.id) or not _is_open(
        party, now
    ):
        return None

    return NavigationItem(
        label=_resolve_name(NameKey.guest_navigation, party),
        url=url_for('onsite.index'),
        unread=announcement_delivery_service.count_unread(
            party.id, g.user.id, now
        ),
    )


@blueprint.app_template_global()
def announcement_strip() -> list[StripItem]:
    """Return the pinned messages for checked-in guests."""
    party = g.party
    if (
        not party
        or not g.user.authenticated
        or request.blueprint == blueprint.name
    ):
        return []

    now = datetime.utcnow()
    # Pins first: a page without them costs one query.
    items = announcement_delivery_service.get_strip(party.id, now)
    if (
        not items
        or not _is_open(party, now)
        or not onsite_access_service.is_checked_in(g.user.id, party.id)
    ):
        return []

    return items


def get_edit_rights(party_id: PartyID) -> EditRights:
    """Return what the current user may edit for the party."""
    return EditRights(
        page=onsite_access_service.may_edit(g.user, party_id),
        messages=onsite_access_service.may_edit_messages(g.user, party_id),
    )


def _is_edit_requested(party: Party) -> bool:
    return request.args.get('edit') == '1' and get_edit_rights(party.id).any


def get_party_or_404() -> Party:
    """Return the party of the current site, or abort."""
    if not g.party:
        abort(404)

    return g.party


def _is_open(party: Party, now: datetime) -> bool:
    settings = onsite_service.find_settings(party.id)
    return onsite_domain_service.is_open(settings, party, now)


def _require_open_page(party: Party, now: datetime) -> None:
    if not g.user.authenticated or not onsite_access_service.may_view(
        g.user.id, party.id
    ):
        abort(403)

    if not _is_open(party, now):
        abort(404)


def _parse_revisions(values: list[str]) -> dict[AnnouncementID, int]:
    """Parse `<announcement ID>:<text revision>` pairs, or abort."""
    revisions = {}
    for value in values:
        id_text, _, revision_text = value.partition(':')
        try:
            announcement_id = UUID(id_text)
        except ValueError:
            abort(400)

        if str(announcement_id) != id_text or not _REVISION_PATTERN.fullmatch(
            revision_text
        ):
            abort(400)

        revisions[AnnouncementID(announcement_id)] = int(revision_text)

    return revisions


def _resolve_name(key: NameKey, party: Party) -> str:
    return display_name_service.resolve_name(
        key, get_locale().language, party, g.site.id
    )


def _build_frame_context(party: Party, now: datetime) -> dict:
    """Return what every variant of the page needs."""
    orga = get_edit_rights(party.id).any
    return {
        'admin_url': _find_admin_url(party) if orga else None,
        'edit': False,
        'orga': orga,
        'closed_note': _build_closed_note(party, now) if orga else None,
        'party_title': party.title,
        'heading': _resolve_name(NameKey.guest_heading, party),
        'browser_title': _resolve_name(NameKey.browser_title, party),
        'during_party': party.starts_at <= now < party.ends_at,
    }


def _find_admin_url(party: Party) -> str | None:
    """Return the page of the party in the admin, if the user may see it."""
    if not (
        g.user.has_permission('admin.access')
        and g.user.has_permission('onsite.view')
    ):
        return None

    root = global_setting_service.find_setting_value('admin_url_root')
    return f'https://{root}/onsite/parties/{party.id}' if root else None


def _build_closed_note(party: Party, now: datetime) -> str | None:
    """Tell an orga that guests do not get the page now."""
    settings = onsite_service.find_settings(party.id)
    if onsite_domain_service.is_open(settings, party, now):
        return None

    opens_at = _get_opening_time(settings, party)
    if _is_early(settings, opens_at, now):
        return gettext(
            'It opens for guests on %(day)s.', day=_format_day(opens_at)
        )

    return gettext('It is closed for guests.')


def _get_opening_time(
    settings: OnsiteSettings | None, party: Party
) -> datetime:
    return (settings.opens_at if settings else None) or (
        party.starts_at - onsite_domain_service.OPENS_BEFORE_START
    )


def _is_early(
    settings: OnsiteSettings | None, opens_at: datetime, now: datetime
) -> bool:
    mode = settings.mode if settings else OnsiteMode.auto
    return mode == OnsiteMode.auto and now < opens_at


def _build_closed_context(
    settings: OnsiteSettings | None, party: Party, now: datetime
) -> dict:
    opens_at = _get_opening_time(settings, party)
    early = _is_early(settings, opens_at, now)

    return _build_frame_context(party, now) | {
        'gate': 'early' if early else 'closed',
        'opens_day': _format_day(opens_at),
        'opens_time': format_time(opens_at, 'HH:mm'),
    }


def build_page_context(
    party: Party, user: CurrentUser, now: datetime, *, edit: bool = False
) -> dict:
    """Return the context of the page content.

    `edit` has an effect only as far as the user's rights go.
    """
    rights = get_edit_rights(party.id)
    edit_page = edit and rights.page
    edit_messages = edit and rights.messages

    return (
        _build_frame_context(party, now)
        | _build_message_context(party, user, now, edit_messages)
        | _build_plan_context(party, now, edit_page)
        | _build_server_context(party, now, edit_page or edit_messages)
        | {
            'edit': edit_page or edit_messages,
            'edit_page': edit_page,
            'edit_messages': edit_messages,
            'today': _format_day(now),
            'clock': _format_clock(now),
            'notes': [
                NoteView(id=note.id, title=note.title, body=note.body)
                for note in onsite_service.get_notes(party.id)
            ],
        }
    )


def _build_message_context(
    party: Party, user: CurrentUser, now: datetime, edit: bool
) -> dict:
    if edit:
        # Screen-only messages are not part of this page.
        announcements = [
            a
            for a in announcement_repository.get_announcements_for_party(
                party.id
            )
            if a.in_guest_feed
        ]
        rows = {a.id: build_row(a, now) for a in announcements}
        pinned_list = sorted(
            (a for a in announcements if rows[a.id].pinned),
            key=lambda a: (
                a.priority is AnnouncementPriority.urgent,
                _newest_at(a),
            ),
            reverse=True,
        )
        rest = [a for a in announcements if not rows[a.id].pinned]
        waiting = sorted(
            (a for a in rest if rows[a.id].status in _WAITING),
            key=lambda a: a.publish_at,
        )
        others_list = waiting + sorted(
            (a for a in rest if rows[a.id].status not in _WAITING),
            key=_newest_at,
            reverse=True,
        )
        unread_ids: frozenset[AnnouncementID] = frozenset()
        feed_name = _resolve_name(NameKey.guest_navigation, party)
        screen_names = get_screen_names(party.id)
    else:
        feed = announcement_delivery_service.get_feed(party.id, user.id, now)
        pinned_list, others_list = list(feed.pinned), list(feed.others)
        unread_ids = feed.unread_ids
        rows = {}

    def build(a: Announcement) -> MessageView:
        row = rows.get(a.id)
        destinations = (
            _build_destinations(row, party, now, feed_name, screen_names)
            if row
            else ()
        )
        return _build_message(
            a, a.id in unread_ids, party, now, row, destinations
        )

    pinned = [build(a) for a in pinned_list]

    days: dict[str, list[MessageView]] = {}
    for a in others_list:
        if a.id in rows and rows[a.id].status in _WAITING:
            label = gettext('Not yet published')
        else:
            day = to_user_timezone(_newest_at(a)).date()
            label = format_date(day, 'EEEE, d. MMMM')
        days.setdefault(label, []).append(build(a))

    others = [message for messages in days.values() for message in messages]

    return {
        'pinned': pinned,
        'days': list(days.items()),
        'unread': [m for m in pinned + others if m.unread],
    }


def count_screens(party_id: PartyID) -> int:
    """Count the party's screens, none without the module."""
    return len(get_screen_names(party_id))


def get_screen_names(party_id: PartyID) -> dict[str, str]:
    """Return the titles of the party's screens by their keys."""
    if find_spec('byceps.services.projector') is None:
        return {}

    from byceps.services.projector import screen_source_service

    return {
        source.key: source.title
        for source in screen_source_service.get_sources(party_id)
    }


def _build_destinations(
    row: MessageRow,
    party: Party,
    now: datetime,
    feed_name: str,
    screen_names: dict[str, str],
) -> tuple[tuple[str, str], ...]:
    """Tell where and how long a message appears."""
    a = row.a
    status = row.status
    if status in (AnnouncementStatus.draft, AnnouncementStatus.withdrawn):
        return ()

    expired = status is AnnouncementStatus.expired
    live = status in (
        AnnouncementStatus.active,
        AnnouncementStatus.scheduled,
    )
    all_screens = gettext('All %(count)s screens', count=len(screen_names))

    destinations = []
    if not (a.hide_after_expiry and expired):
        destinations.append(('feed', feed_name))

    if row.pin_ends_at and (
        row.pinned or status is AnnouncementStatus.scheduled
    ):
        destinations.append(('site', gettext('Strip on the website')))
        destinations.append(('screen', all_screens))
    elif live and a.all_screens:
        destinations.append(('screen', all_screens))
    elif live and a.screen_keys:
        names = [screen_names[k] for k in a.screen_keys if k in screen_names]
        if names:
            destinations.append(('screen', ', '.join(names)))

    def when(moment: datetime) -> str:
        return format_when(moment, now, party)

    if status is AnnouncementStatus.scheduled:
        until = gettext(
            'from %(start)s, until %(end)s',
            start=when(a.publish_at),
            end=when(a.expires_at),
        )
    elif status is AnnouncementStatus.active:
        until = gettext('valid until %(time)s', time=when(a.expires_at))
    elif status is AnnouncementStatus.resolved and a.resolved_at:
        until = gettext('resolved at %(time)s', time=when(a.resolved_at))
    else:
        until = gettext('expired at %(time)s', time=when(a.expires_at))
    destinations.append(('clock', until))

    return tuple(destinations)


def _build_plan_context(party: Party, now: datetime, edit: bool) -> dict:
    timetable = onsite_service.get_timetable(party, now)

    def build(items: tuple[TimetableItem, ...]) -> list[EntryView]:
        return [_build_entry(item, party, now, edit) for item in items]

    upcoming = timetable.next + timetable.later
    context = {
        'plan_now': build(timetable.now),
        'plan_next': build(timetable.next),
        'plan_all': build(timetable.over + upcoming + timetable.without_time),
        'plan_has_open': bool(upcoming or timetable.without_time),
    }

    if edit:
        items = (
            timetable.over
            + timetable.now
            + upcoming
            + timetable.without_time
            + timetable.hidden
        )
        context['plan_edit'] = build(
            tuple(sorted(items, key=lambda i: i.starts_at or datetime.max))
        )

    return context


def _build_server_context(party: Party, now: datetime, edit: bool) -> dict:
    """Return the servers, but only while guests may see the addresses.

    Orgas in edit mode see them at any time.
    """
    in_window = onsite_domain_service.may_show_addresses(party, now)
    if not in_window and not edit:
        return {
            'servers': None,
            'outside_window': True,
            'before_party': now < party.starts_at,
            'starts_day': _format_day(party.starts_at),
            'starts_time': format_time(party.starts_at, 'HH:mm'),
        }

    show_hidden = edit and get_edit_rights(party.id).page

    return {
        'outside_window': not in_window,
        'servers': [
            ServerView(
                id=server.id,
                name=server.name,
                address=server.address,
                kind=server.kind.name,
                hidden=server.hidden,
            )
            for server in onsite_service.get_servers(party.id)
            if show_hidden or not server.hidden
        ],
    }


def _build_entry(
    item: TimetableItem, party: Party, now: datetime, edit: bool
) -> EntryView:
    state = item.state.name

    minutes = None
    if state == 'later' and item.starts_at:
        remaining = item.starts_at - now
        if timedelta() < remaining <= _SOON:
            minutes = math.ceil(remaining.total_seconds() / 60)

    actions: dict = {}
    if edit:
        tournament = item.tournament
        actions = {
            'tournament_url': url_for(
                'lan_tournament.view', tournament_id=tournament.id
            )
            if tournament and tournament.status_name != 'DRAFT'
            else None,
            'can_start': not tournament
            and state == 'later'
            and item.ends_at is not None,
            'can_end': not tournament and state == 'now',
            'can_accept': bool(tournament and item.moved_from)
            and item.starts_at is not None
            and state not in ('now', 'hidden'),
        }

    return EntryView(
        **actions,
        id=item.entry.id,
        title=item.entry.title,
        place=item.entry.place,
        state=state,
        slot=format_when(item.starts_at, now, party)
        if item.starts_at
        else None,
        until=format_when(item.ends_at, now, party)
        if state == 'now' and item.ends_at
        else None,
        minutes=minutes,
        moved_from=format_when(item.moved_from, now, party)
        if state != 'now' and item.moved_from
        else None,
    )


def _build_message(
    a: Announcement,
    unread: bool,
    party: Party,
    now: datetime,
    row: MessageRow | None,
    destinations: tuple[tuple[str, str], ...],
) -> MessageView:
    latest = a.updates[-1] if a.updates else None
    title = f'{a.title} · {a.highlight}' if a.highlight else a.title
    title = title or gettext('(Text deleted)')

    history: tuple[MessageEntry, ...] = ()
    # Purged updates have no text left to show.
    if latest and latest.text:
        history = (
            MessageEntry(
                kind=None,
                time=format_when(a.publish_at, now, party),
                text=a.body,
            ),
        ) + tuple(
            MessageEntry(
                kind=update.kind.name,
                time=format_when(update.created_at, now, party),
                text=update.text,
            )
            for update in a.updates
        )

    status = announcement_domain_service.status_at(a, now).value

    texts = [title, a.body] + [update.text for update in a.updates]

    return MessageView(
        id=a.id,
        title=title,
        category=a.category.name,
        priority=a.priority.name,
        status=status,
        unread=unread,
        text_revision=a.text_revision,
        kind=latest.kind.name if latest and latest.text else None,
        text=latest.text if latest else a.body,
        time=_format_clock(_newest_at(a)),
        valid_until=format_when(a.expires_at, now, party)
        if status == 'active' and a.expires_at < party.ends_at and not row
        else None,
        history=history,
        search_text=' '.join(texts).lower(),
        row=row,
        destinations=destinations,
    )


def _newest_at(a: Announcement) -> datetime:
    return a.updates[-1].created_at if a.updates else a.publish_at


def _format_clock(moment: datetime) -> str:
    return gettext('%(time)s o’clock', time=format_time(moment, 'HH:mm'))


def _format_day(moment: datetime) -> str:
    return format_datetime(moment, 'EEEE, d. MMMM')


# Registers the POST routes of the edit mode.
from . import edit_views  # noqa: E402
