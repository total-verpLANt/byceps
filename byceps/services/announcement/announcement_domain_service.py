"""
byceps.services.announcement.announcement_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Iterable
from datetime import datetime
import re
import unicodedata

from byceps.util.result import Err, Ok, Result

from .models import (
    Announcement,
    AnnouncementDraft,
    AnnouncementPriority,
    AnnouncementStatus,
    Origin,
)


MAX_TITLE_LENGTH = 90
MAX_BROADCAST_TITLE_LENGTH = 32
MAX_HIGHLIGHT_LENGTH = 32
MAX_BODY_LENGTH = 650
MAX_SCREEN_TEXT_LENGTH = 120
MAX_UPDATE_TEXT_LENGTH = 600
MIN_SECONDS_PER_ROUND = 5
MAX_SECONDS_PER_ROUND = 120

TITLE_LENGTH_ERROR = 'The title must have 1 to 90 characters.'
BROADCAST_TITLE_LENGTH_ERROR = 'The title must have 1 to 32 characters.'
BROADCAST_INCOMPLETE_ERROR = (
    'Please fill in the headline and a text or highlight.'
)
HIGHLIGHT_LENGTH_ERROR = 'The highlight must not exceed 32 characters.'
BODY_LENGTH_ERROR = 'The text must not exceed 650 characters.'
SCREEN_TEXT_LENGTH_ERROR = 'The screen text must not exceed 120 characters.'
UPDATE_TEXT_LENGTH_ERROR = 'The update must have 1 to 600 characters.'
FORBIDDEN_CHARACTER_ERROR = 'The text contains a character that is not allowed.'
BODY_REQUIRED_ERROR = 'The message needs a text.'
EXPIRY_NOT_AFTER_RELEASE_ERROR = 'The message must end after its publication.'
PIN_NOT_AFTER_RELEASE_ERROR = 'The pin must end after the publication.'
UNKNOWN_SCREEN_ERROR = 'The screen is unknown.'
SECONDS_PER_ROUND_ERROR = 'The time per round must be 5 to 120 seconds.'

_BIDI_CONTROLS = frozenset(
    '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'
)
_SCREEN_KEY_PATTERN = re.compile(
    r'(?:tournament|show):[a-z0-9-]+|menu:[a-z0-9-]+:(?:landscape|portrait)'
)


def status_at(a: Announcement, now: datetime) -> AnnouncementStatus:
    """Return the status of the announcement at that time."""
    if a.withdrawn_at is not None:
        return AnnouncementStatus.withdrawn
    if a.is_draft:
        return AnnouncementStatus.draft
    if a.publish_at > now:
        return AnnouncementStatus.scheduled
    if a.resolved_at is not None:
        return AnnouncementStatus.resolved
    if a.expires_at <= now:
        return AnnouncementStatus.expired
    return AnnouncementStatus.active


def pin_ends_at(a: Announcement) -> datetime | None:
    """Return when the pin ends, at the latest with the announcement."""
    if a.pinned_until is None:
        return None
    return min(a.pinned_until, a.expires_at)


def move_pin_end(
    a: Announcement, publish_at: datetime, expires_at: datetime
) -> datetime | None:
    """Return the end of a pin of the same length at other times."""
    if a.pinned_until is None:
        return None
    if a.pinned_until >= a.expires_at:
        return expires_at
    return min(expires_at, publish_at + (a.pinned_until - a.publish_at))


def is_pinned_at(a: Announcement, now: datetime) -> bool:
    """Tell if the pin has an effect at that time."""
    ends_at = pin_ends_at(a)
    return (
        ends_at is not None
        and now < ends_at
        and status_at(a, now) is AnnouncementStatus.active
    )


def is_visible_to_guests(a: Announcement, now: datetime) -> bool:
    """Tell if guests see the announcement in the feed."""
    status = status_at(a, now)
    return (
        a.in_guest_feed
        and status
        not in (
            AnnouncementStatus.withdrawn,
            AnnouncementStatus.draft,
            AnnouncementStatus.scheduled,
        )
        and not (status is AnnouncementStatus.expired and a.hide_after_expiry)
    )


def select_for_screen(
    announcements: Iterable[Announcement], screen_key: str, now: datetime
) -> list[Announcement]:
    """Return the screen's announcements, urgent first, then newest."""
    selected = [
        a
        for a in announcements
        if status_at(a, now) is AnnouncementStatus.active
        and (
            is_pinned_at(a, now) or a.all_screens or screen_key in a.screen_keys
        )
    ]
    return sorted(selected, key=_screen_weight, reverse=True)


def text_for_screen(a: Announcement) -> str:
    """Return the text that screens show below title and highlight."""
    newest = max(a.updates, key=lambda u: u.created_at, default=None)

    if a.origin is Origin.projector:
        return newest.text if newest else a.body

    if a.screen_text and a.screen_text_revision == a.text_revision:
        return a.screen_text

    text = newest.text if newest else a.title
    if len(text) <= MAX_SCREEN_TEXT_LENGTH:
        return text
    return text[: MAX_SCREEN_TEXT_LENGTH - 1].rstrip() + '…'


def is_on_air(a: Announcement, now: datetime) -> bool:
    """Tell if at least one screen shows the announcement."""
    return status_at(a, now) is AnnouncementStatus.active and (
        is_pinned_at(a, now) or a.all_screens or bool(a.screen_keys)
    )


def air_ends_at(a: Announcement) -> datetime:
    """Return when the announcement leaves the screens."""
    ends_at = pin_ends_at(a)
    if ends_at is not None and not a.all_screens and not a.screen_keys:
        return ends_at
    return a.expires_at


def due_transitions(
    a: Announcement, now: datetime
) -> list[tuple[str, datetime]]:
    """Return the automatic steps that have happened, with their deadline."""
    if a.is_draft:
        return []

    # Nothing happens after a withdrawal, no expiry after a resolution.
    released_until = min(now, a.withdrawn_at or now)
    ended_until = min(released_until, a.resolved_at or now)

    transitions = []
    if a.publish_at <= released_until:
        transitions.append(('released', a.publish_at))
    if a.expires_at <= ended_until:
        transitions.append(('expired', a.expires_at))
    pin_end = pin_ends_at(a)
    if pin_end is not None and a.publish_at < pin_end <= ended_until:
        transitions.append(('pin-expired', pin_end))

    return sorted(transitions, key=lambda t: t[1])


def validate_draft(
    draft: AnnouncementDraft, now: datetime, *, stored_title: str | None = None
) -> Result[None, str]:
    """Check the fields; a draft needs no body and no valid times.

    A stored title that stays unchanged may be longer than the limit of
    broadcasts, which is younger than some of them.
    """
    texts = draft.title, draft.highlight, draft.screen_text
    body = draft.body.replace('\r\n', '\n')

    if any(map(has_forbidden_character, texts)) or has_forbidden_character(
        body, allow_newline=True
    ):
        return Err(FORBIDDEN_CHARACTER_ERROR)

    broadcast = draft.origin is Origin.projector
    incomplete = broadcast and not draft.is_draft
    if incomplete and not (
        draft.title.strip() and (body.strip() or draft.highlight.strip())
    ):
        return Err(BROADCAST_INCOMPLETE_ERROR)

    max_title_length = (
        MAX_BROADCAST_TITLE_LENGTH
        if broadcast and draft.title != stored_title
        else MAX_TITLE_LENGTH
    )
    if not draft.title.strip() or len(draft.title) > max_title_length:
        return Err(
            BROADCAST_TITLE_LENGTH_ERROR if broadcast else TITLE_LENGTH_ERROR
        )
    if len(draft.highlight) > MAX_HIGHLIGHT_LENGTH:
        return Err(HIGHLIGHT_LENGTH_ERROR)
    if len(body) > MAX_BODY_LENGTH:
        return Err(BODY_LENGTH_ERROR)
    if len(draft.screen_text) > MAX_SCREEN_TEXT_LENGTH:
        return Err(SCREEN_TEXT_LENGTH_ERROR)

    if not all(map(_SCREEN_KEY_PATTERN.fullmatch, draft.screen_keys)):
        return Err(UNKNOWN_SCREEN_ERROR)
    if not (
        MIN_SECONDS_PER_ROUND
        <= draft.seconds_per_round
        <= MAX_SECONDS_PER_ROUND
    ):
        return Err(SECONDS_PER_ROUND_ERROR)

    if draft.is_draft:
        return Ok(None)

    if not broadcast and not body.strip():
        return Err(BODY_REQUIRED_ERROR)

    if draft.expires_at <= draft.publish_at:
        return Err(EXPIRY_NOT_AFTER_RELEASE_ERROR)
    if (
        draft.pinned_until is not None
        and draft.pinned_until <= draft.publish_at
    ):
        return Err(PIN_NOT_AFTER_RELEASE_ERROR)

    return Ok(None)


def validate_update_text(text: str) -> Result[None, str]:
    """Check the text of an update."""
    text = text.replace('\r\n', '\n')

    if has_forbidden_character(text, allow_newline=True):
        return Err(FORBIDDEN_CHARACTER_ERROR)
    if not text.strip() or len(text) > MAX_UPDATE_TEXT_LENGTH:
        return Err(UPDATE_TEXT_LENGTH_ERROR)

    return Ok(None)


def _screen_weight(a: Announcement) -> tuple[bool, datetime]:
    newest = max((u.created_at for u in a.updates), default=a.publish_at)
    return a.priority is AnnouncementPriority.urgent, newest


def has_forbidden_character(text: str, *, allow_newline: bool = False) -> bool:
    """Tell if the text has control or bidirectional characters."""
    return any(
        (unicodedata.category(c) in ('Cc', 'Cs') or c in _BIDI_CONTROLS)
        and not (allow_newline and c == '\n')
        for c in text
    )
