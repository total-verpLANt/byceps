"""
byceps.services.announcement.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, NewType
from uuid import UUID

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID


AnnouncementID = NewType('AnnouncementID', UUID)
AnnouncementUpdateID = NewType('AnnouncementUpdateID', UUID)
AnnouncementTemplateID = NewType('AnnouncementTemplateID', UUID)
AnnouncementLogEntryID = NewType('AnnouncementLogEntryID', UUID)


class AnnouncementCategory(Enum):
    orga = 'orga'
    tournaments = 'tournaments'
    tech = 'tech'
    catering = 'catering'


class AnnouncementPriority(Enum):
    normal = 'normal'
    important = 'important'
    urgent = 'urgent'


class AnnouncementStatus(Enum):
    draft = 'draft'
    scheduled = 'scheduled'
    active = 'active'
    resolved = 'resolved'
    expired = 'expired'
    withdrawn = 'withdrawn'


class UpdateKind(Enum):
    update = 'update'
    resolved = 'resolved'
    reopened = 'reopened'
    addendum = 'addendum'


class Origin(Enum):
    onsite = 'onsite'
    projector = 'projector'


class DisplayMode(Enum):
    banner = 'banner'
    fullscreen = 'fullscreen'
    rotation = 'rotation'


class Accent(Enum):
    orange = 'orange'
    blue = 'blue'
    green = 'green'
    red = 'red'


@dataclass(frozen=True, kw_only=True)
class AnnouncementUpdate:
    id: AnnouncementUpdateID
    kind: UpdateKind
    text: str
    created_at: datetime
    created_by: UserID


@dataclass(frozen=True, kw_only=True)
class Announcement:
    id: AnnouncementID
    party_id: PartyID
    origin: Origin
    title: str
    highlight: str
    body: str
    screen_text: str
    screen_text_revision: int
    category: AnnouncementCategory
    priority: AnnouncementPriority
    sensitive: bool
    in_guest_feed: bool
    screen_keys: tuple[str, ...]
    all_screens: bool
    display_mode: DisplayMode
    banner_at_top: bool
    accent: Accent
    seconds_per_round: int = 15
    is_draft: bool
    publish_at: datetime
    expires_at: datetime
    pinned_until: datetime | None
    hide_after_expiry: bool
    resolved_at: datetime | None
    withdrawn_at: datetime | None
    text_revision: int
    revision: int
    created_at: datetime
    created_by: UserID
    updates: tuple[AnnouncementUpdate, ...]


@dataclass(frozen=True, kw_only=True)
class AnnouncementDraft:
    """The fields of an announcement that an editor can set."""

    origin: Origin
    title: str
    highlight: str
    body: str
    screen_text: str
    category: AnnouncementCategory
    priority: AnnouncementPriority
    sensitive: bool
    in_guest_feed: bool
    screen_keys: tuple[str, ...]
    all_screens: bool
    display_mode: DisplayMode
    banner_at_top: bool
    accent: Accent
    seconds_per_round: int = 15
    is_draft: bool
    publish_at: datetime
    expires_at: datetime
    pinned_until: datetime | None
    hide_after_expiry: bool


@dataclass(frozen=True, kw_only=True)
class AnnouncementTemplate:
    id: AnnouncementTemplateID | None  # `None`: unchanged built-in
    party_id: PartyID
    builtin_key: str | None
    title: str
    highlight: str
    body: str
    accent: Accent
    display_mode: DisplayMode
    minutes: int
    sensitive: bool


@dataclass(frozen=True, kw_only=True)
class LoggedName:
    """A party's display name as the log holds it."""

    party_id: PartyID
    name_key: str
    locale: str
    value: str  # empty: not set


@dataclass(frozen=True, kw_only=True)
class AnnouncementLogEntry:
    id: AnnouncementLogEntryID
    occurred_at: datetime
    party_id: PartyID
    announcement_id: AnnouncementID | None
    operation: str
    revision: int | None
    module: str
    initiator_id: UserID | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None


@dataclass(frozen=True, kw_only=True)
class Feed:
    """The messages of the guest page."""

    pinned: tuple[Announcement, ...]  # urgent first, then newest
    others: tuple[Announcement, ...]  # newest first
    unread_ids: frozenset[AnnouncementID]


@dataclass(frozen=True, kw_only=True)
class StripItem:
    """A pinned message as the website strip shows it."""

    id: AnnouncementID
    title: str
    highlight: str
    text: str
    priority: AnnouncementPriority


@dataclass(frozen=True, kw_only=True)
class ScreenMessage:
    """What a screen may know about a message."""

    id: AnnouncementID
    revision: int
    title: str | AnnouncementCategory  # category: the view translates it
    highlight: str
    text: str
    accent: Accent
    display_mode: DisplayMode
    at_top: bool
    seconds: int
    ends_at: datetime
