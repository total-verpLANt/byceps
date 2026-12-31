"""
byceps.services.announcement.announcement_form_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Forms and view models of the message editor. Form times are in the
event's local time, stored times in naive UTC.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from flask_babel import (
    format_datetime,
    lazy_gettext,
    to_user_timezone,
    to_utc,
)

from byceps.services.party.models import Party
from byceps.util.result import Err, Ok, Result

from . import announcement_domain_service as rules
from .announcement_service import (
    ALREADY_PUBLISHED_ERROR,
    NOT_ACTIVE_ERROR,
    STALE_ERROR,
)
from .display_name_service import NameKey
from .models import (
    Accent,
    Announcement,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementID,
    AnnouncementLogEntry,
    AnnouncementPriority,
    AnnouncementStatus,
    AnnouncementUpdate,
    DisplayMode,
    Origin,
)


INVALID_INPUT_ERROR = 'Please check your input.'
INVALID_TIME_ERROR = 'Please enter a valid date and time.'
CONFIRM_SENSITIVE_ERROR = (
    'Please confirm that the personal details may be on the guest page.'
)

PIN_MINUTES = (15, 30, 60, 120)
PIN_UNTIL_EXPIRY = 'validity'
PIN_KEEP = 'keep'
DEFAULT_PIN_DURATION = '30'
DEFAULT_VALIDITY = timedelta(hours=4)

_INPUT_FORMAT = '%Y-%m-%dT%H:%M'
# Times this close to the party get the weekday instead of the date.
_NEAR_PARTY = timedelta(days=1)

CATEGORY_LABELS = {
    AnnouncementCategory.orga: lazy_gettext('Orga'),
    AnnouncementCategory.tournaments: lazy_gettext('Tournaments'),
    AnnouncementCategory.tech: lazy_gettext('Technology'),
    AnnouncementCategory.catering: lazy_gettext('Catering'),
}
PRIORITY_LABELS = {
    AnnouncementPriority.normal: lazy_gettext('Normal'),
    AnnouncementPriority.important: lazy_gettext('Important'),
    AnnouncementPriority.urgent: lazy_gettext('Urgent'),
}
STATUS_LABELS = {
    AnnouncementStatus.draft: lazy_gettext('Draft'),
    AnnouncementStatus.scheduled: lazy_gettext('Scheduled'),
    AnnouncementStatus.active: lazy_gettext('Current'),
    AnnouncementStatus.resolved: lazy_gettext('Resolved'),
    AnnouncementStatus.expired: lazy_gettext('Expired'),
    AnnouncementStatus.withdrawn: lazy_gettext('Withdrawn'),
}
OPERATION_LABELS = {
    'draft-created': lazy_gettext('Draft created'),
    'draft-edited': lazy_gettext('Draft edited'),
    'published': lazy_gettext('Published'),
    'scheduled': lazy_gettext('Scheduled for publication'),
    'released': lazy_gettext('Published'),
    'edited': lazy_gettext('Edited'),
    'updated': lazy_gettext('Update added'),
    'addendum-added': lazy_gettext('Addendum added'),
    'resolved': lazy_gettext('Resolved'),
    'reopened': lazy_gettext('Reopened'),
    'pinned': lazy_gettext('Pinned at the top'),
    'unpinned': lazy_gettext('Unpinned'),
    'pin-expired': lazy_gettext('Pin expired'),
    'expired': lazy_gettext('Expired'),
    'extended': lazy_gettext('Extended'),
    'broadcast-ended': lazy_gettext('Broadcast ended'),
    'withdrawn': lazy_gettext('Withdrawn'),
    'restored': lazy_gettext('Restored'),
    'deleted': lazy_gettext('Deleted'),
    'texts-purged': lazy_gettext('Texts deleted'),
    'show-created': lazy_gettext('Show created'),
    'show-changed': lazy_gettext('Show changed'),
    'show-deleted': lazy_gettext('Show deleted'),
    'template-created': lazy_gettext('Template created'),
    'template-changed': lazy_gettext('Template changed'),
    'template-deleted': lazy_gettext('Template deleted'),
    'template-hidden': lazy_gettext('Template hidden'),
    'template-restored': lazy_gettext('Template restored'),
    'name-changed': lazy_gettext('Name changed'),
    'name-removed': lazy_gettext('Name removed'),
}
FIELD_LABELS = {
    'title': lazy_gettext('Headline'),
    'highlight': lazy_gettext('Highlight'),
    'body': lazy_gettext('Text'),
    'text': lazy_gettext('Text'),
    'screen_text': lazy_gettext('Screen text'),
    'category': lazy_gettext('Category'),
    'priority': lazy_gettext('Priority'),
    'sensitive': lazy_gettext('Personal details'),
    'in_guest_feed': lazy_gettext('On the guest page'),
    'screen_keys': lazy_gettext('Screens'),
    'all_screens': lazy_gettext('All screens'),
    'display_mode': lazy_gettext('Display mode'),
    'banner_at_top': lazy_gettext('Banner at the top'),
    'accent': lazy_gettext('Accent colour'),
    'seconds_per_round': lazy_gettext('Seconds per round'),
    'is_draft': lazy_gettext('Draft'),
    'publish_at': lazy_gettext('Publication'),
    'expires_at': lazy_gettext('Valid until'),
    'pinned_until': lazy_gettext('Pinned until'),
    'hide_after_expiry': lazy_gettext('Hide after expiry'),
    'resolved_at': lazy_gettext('Resolved'),
    'withdrawn_at': lazy_gettext('Withdrawn'),
    # shows, templates and display names
    'name': lazy_gettext('Name'),
    'value': lazy_gettext('Text for this party'),
    'orientation': lazy_gettext('Format'),
    'announcements_only': lazy_gettext('Announcements only'),
    'items': lazy_gettext('Screens'),
    'minutes': lazy_gettext('Duration'),
}
# Values that entries without a message hold as keys.
_CHOICE_LABELS = {
    'orientation': {
        'landscape': lazy_gettext('Landscape'),
        'portrait': lazy_gettext('Portrait'),
    },
    'accent': {
        'orange': lazy_gettext('GV orange'),
        'blue': lazy_gettext('Blue'),
        'green': lazy_gettext('Green'),
        'red': lazy_gettext('Red'),
    },
    'display_mode': {
        'banner': lazy_gettext('Banner'),
        'fullscreen': lazy_gettext('Fullscreen'),
        'rotation': lazy_gettext('Rotation'),
    },
}
_NAME_KEY_LABELS = {
    NameKey.guest_navigation: lazy_gettext('Menu item on the website'),
    NameKey.guest_heading: lazy_gettext('Heading of the guest page'),
    NameKey.browser_title: lazy_gettext('Title in the browser tab'),
    NameKey.onsite_admin: lazy_gettext('Area “On Site” in the admin'),
    NameKey.projector_admin: lazy_gettext(
        'Area “Projector Shows” in the admin'
    ),
}
_LANGUAGE_LABELS = {
    'de': lazy_gettext('German'),
    'en': lazy_gettext('English'),
}

_UNPUBLISHED = (AnnouncementStatus.draft, AnnouncementStatus.scheduled)
_EDITABLE_TIMES = (*_UNPUBLISHED, AnnouncementStatus.active)


@dataclass(frozen=True, kw_only=True)
class MessageRow:
    """An announcement with what the list shows about it at one time."""

    a: Announcement
    status: AnnouncementStatus
    pinned: bool
    pin_ends_at: datetime | None
    newest_update: AnnouncementUpdate | None
    screen_text_outdated: bool

    @property
    def fresh(self) -> bool:
        return self.status in _UNPUBLISHED

    @property
    def times_editable(self) -> bool:
        return self.status in _EDITABLE_TIMES


@dataclass(frozen=True, kw_only=True)
class UpdateForm:
    text: str
    screen_text: str | None
    expires_at: datetime | None
    expected_revision: int


@dataclass(frozen=True, kw_only=True)
class Review:
    """Where and how long a message will appear."""

    in_feed: bool
    pinned: bool
    screens: int
    selected_screens: int
    ends_at: datetime | None
    label: str
    highlight: str
    text: str
    fallback: str
    tone: str
    all_screens: bool
    hidden_after: bool
    # The pin ends with the validity, not before.
    until_expiry: bool


@dataclass(frozen=True, kw_only=True)
class LogRow:
    entry: AnnouncementLogEntry
    operation: str
    title: str
    changes: tuple[tuple[str, str, str], ...]


def to_local_input(value: datetime) -> str:
    """Format a stored time for a `datetime-local` field."""
    return to_user_timezone(value).strftime(_INPUT_FORMAT)


def format_when(
    moment: datetime, now: datetime, party: Party | None = None
) -> str:
    """Return the time, with the day if that is not today."""
    time = format_datetime(moment, 'HH:mm')
    if to_user_timezone(moment).date() == to_user_timezone(now).date():
        return time

    if party and (
        party.starts_at - _NEAR_PARTY < moment < party.ends_at + _NEAR_PARTY
    ):
        return f'{_format_weekday(moment)} {time}'

    return f'{format_datetime(moment, "d.M.")} {time}'


def build_time_data(party: Party | None) -> dict[str, str]:
    """Return what the editor script needs to write times alike."""
    sunday = datetime(2023, 1, 1, 12)
    weekdays = ' '.join(
        _format_weekday(sunday + timedelta(days=i)) for i in range(7)
    )
    window = ''
    if party:
        window = f'{to_local_input(party.starts_at - _NEAR_PARTY)} {to_local_input(party.ends_at + _NEAR_PARTY)}'

    return {'weekdays': weekdays, 'window': window}


def _format_weekday(moment: datetime) -> str:
    return format_datetime(moment, 'EE').rstrip('.')


def parse_local_input(value: str) -> datetime | None:
    """Read a `datetime-local` value as naive UTC, `None` if invalid."""
    try:
        local = datetime.fromisoformat(value)
    except ValueError:
        return None

    # Years far off would overflow in later calculations.
    if local.tzinfo or not 2000 <= local.year < 2100:
        return None
    return to_utc(local)


def build_row(a: Announcement, now: datetime) -> MessageRow:
    """Describe the announcement at that time."""
    return MessageRow(
        a=a,
        status=rules.status_at(a, now),
        pinned=rules.is_pinned_at(a, now),
        pin_ends_at=_pin_ends_at(a, now),
        newest_update=max(a.updates, key=lambda u: u.created_at, default=None),
        screen_text_outdated=_is_screen_text_outdated(a),
    )


def group_messages(
    announcements: Iterable[Announcement], now: datetime
) -> list[tuple[str, list[MessageRow]]]:
    """Return the rows in the groups `current`, `upcoming` and `past`."""
    rows = [build_row(a, now) for a in announcements]

    current = sorted(
        (r for r in rows if r.status is AnnouncementStatus.active),
        key=lambda r: (
            r.pinned,
            r.a.priority is AnnouncementPriority.urgent,
            _last_change(r),
        ),
        reverse=True,
    )
    upcoming = sorted(
        (r for r in rows if r.fresh), key=lambda r: r.a.publish_at
    )
    past = sorted(
        (r for r in rows if r.status not in _EDITABLE_TIMES),
        key=_last_change,
        reverse=True,
    )

    return [('current', current), ('upcoming', upcoming), ('past', past)]


def build_message_form(
    existing: Announcement | None, party: Party, now: datetime
) -> dict[str, str]:
    """Return the initial values of the message dialog."""
    if existing is None:
        expires_at = min(party.ends_at, now + DEFAULT_VALIDITY)
        if expires_at <= now:
            expires_at = now + DEFAULT_VALIDITY

        return {
            'title': '',
            'body': '',
            'screen_text': '',
            'category': AnnouncementCategory.orga.value,
            'priority': AnnouncementPriority.normal.value,
            'sensitive': '',
            'pin': '',
            'duration': DEFAULT_PIN_DURATION,
            'publish': 'now',
            'publish_at': to_local_input(now),
            'expires_at': to_local_input(expires_at),
            'after_expiry': 'keep',
            'confirm_sensitive': '',
            'expected_revision': '0',
        }

    row = build_row(existing, now)
    kept = row.pin_ends_at is not None and row.pin_ends_at > now
    # A draft keeps its pin, even if its end is over.
    pinned = row.times_editable and (
        kept or (existing.is_draft and existing.pinned_until is not None)
    )

    return {
        'title': existing.title,
        'body': existing.body,
        'screen_text': (
            '' if row.screen_text_outdated else existing.screen_text
        ),
        'category': existing.category.value,
        'priority': existing.priority.value,
        'sensitive': 'on' if existing.sensitive else '',
        'pin': 'on' if pinned else '',
        'duration': PIN_KEEP if pinned and kept else DEFAULT_PIN_DURATION,
        'publish': 'plan' if row.fresh and existing.publish_at > now else 'now',
        'publish_at': to_local_input(max(existing.publish_at, now)),
        'expires_at': to_local_input(existing.expires_at),
        'after_expiry': 'hide' if existing.hide_after_expiry else 'keep',
        'confirm_sensitive': '',
        'expected_revision': str(existing.revision),
    }


def parse_message_form(
    form: Mapping[str, str],
    *,
    existing: Announcement | None,
    party: Party,
    now: datetime,
) -> Result[tuple[AnnouncementDraft, int, str], str]:
    """Return draft, expected revision and action (`draft`, `publish`,
    `save`). Fields that the dialog does not show are kept.
    """
    status = None if existing is None else rules.status_at(existing, now)
    fresh = status is None or status in _UNPUBLISHED
    action = 'save'
    if fresh:
        action = 'draft' if form.get('action') == 'draft' else 'publish'

    expected_revision = 0
    if existing is not None:
        revision = _parse_revision(form)
        # First, so that each conflict is reported.
        if revision != existing.revision:
            return Err(STALE_ERROR)
        expected_revision = existing.revision

        # The dialog was opened before the publication or the end.
        if not fresh and form.get('action') in ('draft', 'publish'):
            if status is not AnnouncementStatus.active:
                return Err(NOT_ACTIVE_ERROR)
            if form['action'] == 'draft' or (
                form.get('publish') == 'plan'
                and form.get('publish_at')
                != to_local_input(existing.publish_at)
            ):
                return Err(ALREADY_PUBLISHED_ERROR)

    try:
        category = AnnouncementCategory(form.get('category'))
        priority = AnnouncementPriority(form.get('priority'))
    except ValueError:
        return Err(INVALID_INPUT_ERROR)

    publish_at = existing.publish_at if existing else now
    expires_at = existing.expires_at if existing else now
    pinned_until = None

    if fresh:
        publish_at = now
        if form.get('publish') == 'plan':
            planned = _parse_time(
                form.get('publish_at', ''),
                existing.publish_at if existing else None,
            )
            if planned is None:
                return Err(INVALID_TIME_ERROR)
            publish_at = planned

    if status is None or status in _EDITABLE_TIMES:
        end = _parse_time(
            form.get('expires_at', ''),
            existing.expires_at if existing else None,
        )
        if end is None:
            return Err(INVALID_TIME_ERROR)
        expires_at = end

        if form.get('pin'):
            pin = _pin_until(
                form.get('duration', ''),
                max(publish_at, now),
                expires_at,
                existing,
            )
            if pin.is_err():
                return Err(pin.unwrap_err())
            pinned_until = pin.unwrap()
    elif form.get('pin') or (
        'expires_at' in form
        and _parse_time(form['expires_at'], expires_at) != expires_at
    ):
        # It ended while the dialog was open.
        return Err(NOT_ACTIVE_ERROR)

    sensitive = bool(form.get('sensitive'))
    in_guest_feed = pinned_until is not None or (
        existing is None or existing.in_guest_feed
    )
    if (
        sensitive
        and in_guest_feed
        and action != 'draft'
        and not form.get('confirm_sensitive')
    ):
        return Err(CONFIRM_SENSITIVE_ERROR)

    hide_after_expiry = existing.hide_after_expiry if existing else False
    if 'after_expiry' in form:
        hide_after_expiry = form['after_expiry'] == 'hide'

    origin = existing.origin if existing else Origin.onsite
    # The projector's messages have no screen text field here.
    screen_text = form.get('screen_text', '')
    if existing is not None and origin is Origin.projector:
        screen_text = existing.screen_text

    draft = AnnouncementDraft(
        origin=origin,
        title=form.get('title', ''),
        highlight=existing.highlight if existing else '',
        body=form.get('body', ''),
        screen_text=screen_text,
        category=category,
        priority=priority,
        sensitive=sensitive,
        in_guest_feed=in_guest_feed,
        screen_keys=existing.screen_keys if existing else (),
        all_screens=existing.all_screens if existing else False,
        display_mode=existing.display_mode if existing else DisplayMode.banner,
        banner_at_top=existing.banner_at_top if existing else False,
        accent=existing.accent if existing else Accent.orange,
        seconds_per_round=existing.seconds_per_round if existing else 15,
        is_draft=action == 'draft',
        publish_at=publish_at,
        expires_at=expires_at,
        pinned_until=pinned_until,
        hide_after_expiry=hide_after_expiry,
    )

    return Ok((draft, expected_revision, action))


def build_update_form(
    existing: Announcement, party: Party, now: datetime
) -> dict[str, str]:
    """Return the initial values of update, resolve and reopen dialogs."""
    expires_at = party.ends_at
    if expires_at <= now:
        expires_at = now + DEFAULT_VALIDITY

    return {
        'text': '',
        'screen_text': '',
        'expires_at': to_local_input(expires_at),
        'expected_revision': str(existing.revision),
    }


def parse_update_form(
    form: Mapping[str, str], *, existing: Announcement
) -> Result[UpdateForm, str]:
    """Read an update, resolve or reopen dialog."""
    if _parse_revision(form) != existing.revision:
        return Err(STALE_ERROR)

    expires_at = None
    if 'expires_at' in form:
        expires_at = parse_local_input(form['expires_at'])
        if expires_at is None:
            return Err(INVALID_TIME_ERROR)

    return Ok(
        UpdateForm(
            text=form.get('text', ''),
            screen_text=form.get('screen_text', '').strip() or None,
            expires_at=expires_at,
            expected_revision=existing.revision,
        )
    )


def build_pin_form(existing: Announcement) -> dict[str, str]:
    """Return the initial values of the pin dialog."""
    return {
        'duration': DEFAULT_PIN_DURATION,
        'confirm_sensitive': '',
        'expected_revision': str(existing.revision),
    }


def parse_pin_form(
    form: Mapping[str, str], *, existing: Announcement, now: datetime
) -> Result[tuple[datetime, int], str]:
    """Return the end of the pin and the expected revision."""
    if _parse_revision(form) != existing.revision:
        return Err(STALE_ERROR)

    pin = _pin_until(
        form.get('duration', ''), now, existing.expires_at, existing
    )
    if pin.is_err():
        return Err(pin.unwrap_err())

    # A pin also publishes a screen-only message on the guest page.
    if (
        existing.sensitive
        and not existing.in_guest_feed
        and not form.get('confirm_sensitive')
    ):
        return Err(CONFIRM_SENSITIVE_ERROR)

    return Ok((pin.unwrap(), existing.revision))


def build_review(
    existing: Announcement | None,
    values: Mapping[str, str],
    now: datetime,
    screen_count: int,
    *,
    pin: bool | None = None,
) -> Review:
    """Describe the outcome of the dialog values; `pin` overrides them."""
    row = build_row(existing, now) if existing else None
    editable = row is None or row.times_editable
    pinned = editable and (bool(values.get('pin')) if pin is None else pin)

    publish_at = existing.publish_at if existing else now
    if row is None or row.fresh:
        publish_at = now
        if values.get('publish') == 'plan':
            publish_at = parse_local_input(values.get('publish_at', '')) or now

    ends_at = existing.expires_at if existing else None
    if editable and 'expires_at' in values:
        ends_at = parse_local_input(values['expires_at'])
    expires_at = ends_at
    if pinned and ends_at is not None:
        ends_at = _pin_until(
            values.get('duration', ''),
            max(publish_at, now),
            ends_at,
            existing,
        ).unwrap_or(ends_at)

    selected = 0
    if existing is not None and editable:
        selected = (
            screen_count if existing.all_screens else len(existing.screen_keys)
        )

    title = values.get('title', existing.title if existing else '')
    newest = row.newest_update if row else None
    highlight = ''
    if existing is not None and existing.origin is Origin.projector:
        label, highlight = title, existing.highlight
        fallback = newest.text if newest else ''
        text = fallback or values.get('body', existing.body)
        tone = existing.accent.value
    else:
        category = values.get('category') or (
            existing.category.value if existing else 'orga'
        )
        priority = values.get('priority') or (
            existing.priority.value if existing else 'normal'
        )
        label = CATEGORY_LABELS[
            AnnouncementCategory.__members__.get(
                category, AnnouncementCategory.orga
            )
        ]
        fallback = newest.text if newest else ''
        screen_text = values.get('screen_text')
        if screen_text is None and row and not row.screen_text_outdated:
            screen_text = row.a.screen_text
        text = screen_text or fallback or title
        tone = 'red' if priority == 'urgent' else 'orange'

    return Review(
        in_feed=pinned or existing is None or existing.in_guest_feed,
        pinned=pinned,
        screens=screen_count if pinned else selected,
        selected_screens=selected,
        ends_at=ends_at,
        label=str(label),
        highlight=highlight,
        text=_cut(text),
        fallback=fallback,
        tone=tone,
        all_screens=pinned
        or (editable and existing is not None and existing.all_screens),
        hidden_after=values['after_expiry'] == 'hide'
        if 'after_expiry' in values
        else existing is not None and existing.hide_after_expiry,
        until_expiry=ends_at == expires_at,
    )


def build_log_rows(
    entries: Iterable[AnnouncementLogEntry],
    titles: Mapping[AnnouncementID, str],
) -> list[LogRow]:
    """Prepare log entries; `titles` are the current message titles."""
    return [_build_log_row(entry, titles) for entry in entries]


def _build_log_row(
    entry: AnnouncementLogEntry, titles: Mapping[AnnouncementID, str]
) -> LogRow:
    before, after = entry.before, entry.after

    subject = after or before or {}
    title = subject.get('title') or subject.get('name')
    if 'name_key' in subject:
        language = _LANGUAGE_LABELS.get(subject['locale'], subject['locale'])
        label = _NAME_KEY_LABELS[NameKey(subject['name_key'])]
        title = f'{label} ({language})'
    if not title and entry.announcement_id is not None:
        title = titles.get(entry.announcement_id)

    # Without a message, a change also holds what tells its subject.
    of_message = entry.announcement_id is not None

    changes: tuple[tuple[str, str, str], ...] = ()
    if before is not None and after is not None:
        changes = tuple(
            (
                str(FIELD_LABELS[name]),
                _format_log_value(name, before.get(name), of_message),
                _format_log_value(name, after.get(name), of_message),
            )
            for name in FIELD_LABELS
            if name in after
            and (of_message or before.get(name) != after.get(name))
        )

    return LogRow(
        entry=entry,
        operation=_format_operation(entry),
        title=title or '',
        changes=changes,
    )


def _format_operation(entry: AnnouncementLogEntry) -> str:
    # A release by hand in Beamer-Shows has its own word.
    if (
        entry.operation == 'published'
        and entry.module == Origin.projector.value
    ):
        return str(lazy_gettext('Released'))
    return str(OPERATION_LABELS.get(entry.operation, entry.operation))


def _format_log_value(name: str, value: Any, of_message: bool) -> str:
    if value is None:
        return ''
    if not of_message and name in _CHOICE_LABELS:
        return str(_CHOICE_LABELS[name].get(value, value))
    if name == 'items':
        return ', '.join(
            f'{item["title"] or lazy_gettext("Unknown screen")}'
            f' ({item["seconds"]} s)'
            for item in value
        )
    if isinstance(value, bool):
        return str(lazy_gettext('Yes') if value else lazy_gettext('No'))
    if isinstance(value, list):
        return ', '.join(value)
    if name.endswith(('_at', '_until')):
        return format_datetime(datetime.fromisoformat(value), 'short')
    if name == 'category':
        return str(CATEGORY_LABELS[AnnouncementCategory(value)])
    if name == 'priority':
        return str(PRIORITY_LABELS[AnnouncementPriority(value)])
    return str(value)


def _parse_revision(form: Mapping[str, str]) -> int | None:
    try:
        return int(form.get('expected_revision', ''))
    except ValueError:
        return None


def _parse_time(value: str, stored: datetime | None) -> datetime | None:
    # The field has no seconds: an unchanged value keeps the stored time.
    if stored is not None and value == to_local_input(stored):
        return stored
    return parse_local_input(value)


def _pin_until(
    duration: str,
    start: datetime,
    expires_at: datetime,
    existing: Announcement | None,
) -> Result[datetime, str]:
    if duration == PIN_KEEP and existing and existing.pinned_until:
        if existing.is_draft:
            moved = rules.move_pin_end(existing, start, expires_at)
            return Ok(moved or expires_at)
        return Ok(existing.pinned_until)
    if duration == PIN_UNTIL_EXPIRY:
        return Ok(expires_at)
    if duration in map(str, PIN_MINUTES):
        return Ok(min(expires_at, start + timedelta(minutes=int(duration))))
    return Err(INVALID_INPUT_ERROR)


def _pin_ends_at(a: Announcement, now: datetime) -> datetime | None:
    if a.is_draft:
        # The times of a draft only tell how long the pin will last.
        return rules.move_pin_end(a, max(a.publish_at, now), a.expires_at)
    return rules.pin_ends_at(a)


def _is_screen_text_outdated(a: Announcement) -> bool:
    return (
        a.origin is Origin.onsite
        and bool(a.screen_text)
        and a.screen_text_revision != a.text_revision
    )


def _last_change(row: MessageRow) -> datetime:
    if row.newest_update:
        return row.newest_update.created_at
    return row.a.publish_at


def _cut(text: str) -> str:
    limit = rules.MAX_SCREEN_TEXT_LENGTH
    return text if len(text) <= limit else text[: limit - 1].rstrip() + '…'
