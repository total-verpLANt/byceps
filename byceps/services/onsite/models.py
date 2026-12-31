"""
byceps.services.onsite.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.party.models import PartyID


ScheduleEntryID = NewType('ScheduleEntryID', UUID)
ServerID = NewType('ServerID', UUID)
NoteID = NewType('NoteID', UUID)


class OnsiteMode(Enum):
    auto = 'auto'
    open = 'open'
    closed = 'closed'


class ServerKind(Enum):
    game = 'game'
    voice = 'voice'
    server = 'server'


class EntryState(Enum):
    now = 'now'
    later = 'later'
    without_time = 'without_time'
    over = 'over'
    hidden = 'hidden'


@dataclass(frozen=True, kw_only=True)
class OnsiteSettings:
    party_id: PartyID
    mode: OnsiteMode
    opens_at: datetime | None
    closes_at: datetime | None


@dataclass(frozen=True, kw_only=True)
class ScheduleEntry:
    id: ScheduleEntryID
    party_id: PartyID
    title: str
    place: str
    starts_at: datetime | None
    ends_at: datetime | None
    original_starts_at: datetime | None
    original_ends_at: datetime | None
    tournament_id: UUID | None
    revision: int = 1


@dataclass(frozen=True, kw_only=True)
class Server:
    id: ServerID
    party_id: PartyID
    name: str
    address: str
    kind: ServerKind
    hidden: bool
    position: int
    revision: int = 1


@dataclass(frozen=True, kw_only=True)
class Note:
    id: NoteID
    party_id: PartyID
    title: str
    body: str
    position: int
    revision: int = 1


@dataclass(frozen=True, kw_only=True)
class LinkedTournament:
    id: UUID
    name: str
    status_name: str | None
    start_time: datetime | None


@dataclass(frozen=True, kw_only=True)
class TimetableItem:
    entry: ScheduleEntry
    tournament: LinkedTournament | None
    state: EntryState
    starts_at: datetime | None
    ends_at: datetime | None
    moved_from: datetime | None


@dataclass(frozen=True, kw_only=True)
class Timetable:
    now: tuple[TimetableItem, ...]
    next: tuple[TimetableItem, ...]
    later: tuple[TimetableItem, ...]
    without_time: tuple[TimetableItem, ...]
    over: tuple[TimetableItem, ...]
    hidden: tuple[TimetableItem, ...]
