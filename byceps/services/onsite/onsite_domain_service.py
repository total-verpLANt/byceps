"""
byceps.services.onsite.onsite_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from uuid import UUID

from byceps.services.party.models import Party

from .models import (
    EntryState,
    LinkedTournament,
    OnsiteMode,
    OnsiteSettings,
    ScheduleEntry,
    Timetable,
    TimetableItem,
)


OPENS_BEFORE_START = timedelta(days=7)
CLOSES_AFTER_END = timedelta(days=14)
NEXT_COUNT = 3


def is_open(
    settings: OnsiteSettings | None, party: Party, now: datetime
) -> bool:
    """Return whether the on-site page is open to guests."""
    mode = settings.mode if settings else OnsiteMode.auto
    if mode != OnsiteMode.auto:
        return mode == OnsiteMode.open

    opens_at = settings.opens_at if settings else None
    closes_at = settings.closes_at if settings else None

    return (
        (opens_at or party.starts_at - OPENS_BEFORE_START)
        <= now
        < (closes_at or party.ends_at + CLOSES_AFTER_END)
    )


def may_show_addresses(party: Party, now: datetime) -> bool:
    """Return whether guests may see the server addresses."""
    return party.starts_at <= now < party.ends_at


def build_timetable(
    entries: Iterable[ScheduleEntry],
    tournaments: Mapping[UUID, LinkedTournament],
    party: Party,
    now: datetime,
) -> Timetable:
    """Sort the entries into the sections of the timetable."""
    items = sorted(
        (_build_item(entry, tournaments, party, now) for entry in entries),
        key=lambda item: item.starts_at or datetime.max,
    )

    def in_state(state: EntryState) -> tuple[TimetableItem, ...]:
        return tuple(item for item in items if item.state == state)

    upcoming = in_state(EntryState.later)

    return Timetable(
        now=in_state(EntryState.now),
        next=upcoming[:NEXT_COUNT],
        later=upcoming[NEXT_COUNT:],
        without_time=in_state(EntryState.without_time),
        over=in_state(EntryState.over),
        hidden=in_state(EntryState.hidden),
    )


def _build_item(
    entry: ScheduleEntry,
    tournaments: Mapping[UUID, LinkedTournament],
    party: Party,
    now: datetime,
) -> TimetableItem:
    tournament = (
        tournaments.get(entry.tournament_id) if entry.tournament_id else None
    )

    if tournament is None:
        return TimetableItem(
            entry=entry,
            tournament=None,
            state=_get_manual_state(entry, now),
            starts_at=entry.starts_at,
            ends_at=entry.ends_at,
            moved_from=None,
        )

    start_time = tournament.start_time
    moved = start_time is not None and entry.starts_at != start_time

    return TimetableItem(
        entry=entry,
        tournament=tournament,
        state=_get_linked_state(tournament, party, now),
        starts_at=start_time,
        ends_at=None,
        moved_from=entry.starts_at if moved else None,
    )


def _get_manual_state(entry: ScheduleEntry, now: datetime) -> EntryState:
    if entry.starts_at is None:
        return EntryState.without_time

    if now < entry.starts_at:
        return EntryState.later

    if entry.ends_at is not None and now < entry.ends_at:
        return EntryState.now

    return EntryState.over


def _get_linked_state(
    tournament: LinkedTournament, party: Party, now: datetime
) -> EntryState:
    match tournament.status_name:
        case None | 'DRAFT' | 'CANCELLED':
            return EntryState.hidden
        case 'COMPLETED':
            return EntryState.over
        case 'ONGOING' | 'PAUSED' if party.starts_at <= now < party.ends_at:
            return EntryState.now

    if tournament.start_time is None:
        return EntryState.without_time

    if now >= party.ends_at:
        return EntryState.over

    return EntryState.later
