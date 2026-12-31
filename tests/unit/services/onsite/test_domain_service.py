from datetime import datetime, timedelta
from uuid import UUID

import pytest

from byceps.services.brand.models import BrandID
from byceps.services.onsite import onsite_domain_service
from byceps.services.onsite.models import (
    EntryState,
    LinkedTournament,
    OnsiteMode,
    OnsiteSettings,
    ScheduleEntry,
    ScheduleEntryID,
)
from byceps.services.party.models import Party, PartyID


PARTY_ID = PartyID('gv37')
TOURNAMENT_ID = UUID(int=100)

START = datetime(2027, 3, 5, 14, 0)
END = datetime(2027, 3, 7, 12, 0)
NOW = datetime(2027, 3, 5, 18, 0)
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)

PARTY = Party(
    id=PARTY_ID,
    brand_id=BrandID('gv'),
    title='GV37',
    starts_at=START,
    ends_at=END,
    max_ticket_quantity=None,
    ticket_management_enabled=True,
    seat_management_enabled=True,
    hidden=False,
    canceled=False,
    archived=False,
)


def _settings(mode, opens_at=None, closes_at=None):
    return OnsiteSettings(
        party_id=PARTY_ID, mode=mode, opens_at=opens_at, closes_at=closes_at
    )


def _entry(number=1, starts_at=NOW, ends_at=None, tournament_id=None):
    return ScheduleEntry(
        id=ScheduleEntryID(UUID(int=number)),
        party_id=PARTY_ID,
        title=f'Entry {number}',
        place='Foyer',
        starts_at=starts_at,
        ends_at=ends_at,
        original_starts_at=None,
        original_ends_at=None,
        tournament_id=tournament_id,
    )


def _build(entry, status_name, start_time, now=NOW):
    tournament = LinkedTournament(
        id=TOURNAMENT_ID,
        name='CS2',
        status_name=status_name,
        start_time=start_time,
    )
    return onsite_domain_service.build_timetable(
        [entry], {TOURNAMENT_ID: tournament}, PARTY, now
    )


def _ids(items):
    return [item.entry.id.int for item in items]


# fmt: off
@pytest.mark.parametrize(
    ('settings', 'now', 'expected'),
    [
        (None,                              START - timedelta(days=7) - SECOND, False),
        (None,                              START - timedelta(days=7),          True),
        (None,                              END + timedelta(days=14) - SECOND,  True),
        (None,                              END + timedelta(days=14),           False),
        (_settings(OnsiteMode.auto),        START - timedelta(days=7),          True),
        (_settings(OnsiteMode.auto, START), START - SECOND,                     False),
        (_settings(OnsiteMode.auto, START), START,                              True),
        (_settings(OnsiteMode.auto, closes_at=END), END - SECOND,               True),
        (_settings(OnsiteMode.auto, closes_at=END), END,                        False),
    ],
)
# fmt: on
def test_window(settings, now, expected):
    assert onsite_domain_service.is_open(settings, PARTY, now) == expected


# fmt: off
@pytest.mark.parametrize(
    ('settings', 'now', 'expected'),
    [
        (_settings(OnsiteMode.open),               START - timedelta(days=99), True),
        (_settings(OnsiteMode.open, START, END),   END + timedelta(days=99),   True),
        (_settings(OnsiteMode.closed),             NOW,                        False),
        (_settings(OnsiteMode.closed, START, END), NOW,                        False),
    ],
)
# fmt: on
def test_manual_mode_overrides_the_window(settings, now, expected):
    assert onsite_domain_service.is_open(settings, PARTY, now) == expected


# fmt: off
@pytest.mark.parametrize(
    ('now', 'expected'),
    [
        (START - SECOND, False),
        (START,          True),
        (END - SECOND,   True),
        (END,            False),
    ],
)
# fmt: on
def test_addresses_only_during_the_party(now, expected):
    assert onsite_domain_service.may_show_addresses(PARTY, now) == expected


def test_overlapping_entries_are_all_now():
    entries = [
        _entry(1, NOW - HOUR, NOW + HOUR),
        _entry(2, NOW - 2 * HOUR, NOW + 2 * HOUR),
        _entry(3, NOW, NOW + HOUR),
        _entry(4, NOW - HOUR, NOW),
        _entry(5, NOW + 4 * HOUR, NOW + 5 * HOUR),
        _entry(6, NOW + HOUR, NOW + 2 * HOUR),
        _entry(7, NOW + 2 * HOUR, NOW + 3 * HOUR),
        _entry(8, NOW + 3 * HOUR, NOW + 4 * HOUR),
    ]

    timetable = onsite_domain_service.build_timetable(entries, {}, PARTY, NOW)

    assert _ids(timetable.now) == [2, 1, 3]
    assert _ids(timetable.over) == [4]
    assert _ids(timetable.next) == [6, 7, 8]
    assert _ids(timetable.later) == [5]


def test_entry_over_midnight():
    entry = _entry(
        starts_at=datetime(2027, 3, 5, 23, 0),
        ends_at=datetime(2027, 3, 6, 2, 0),
    )

    def build(now):
        return onsite_domain_service.build_timetable([entry], {}, PARTY, now)

    assert _ids(build(datetime(2027, 3, 6, 0, 30)).now) == [1]
    assert _ids(build(datetime(2027, 3, 6, 2, 0)).over) == [1]


# fmt: off
@pytest.mark.parametrize(
    ('status_name', 'start_time', 'expected'),
    [
        (None,                  NOW + HOUR, EntryState.hidden),
        ('DRAFT',               NOW + HOUR, EntryState.hidden),
        ('CANCELLED',           NOW + HOUR, EntryState.hidden),
        ('REGISTRATION_OPEN',   NOW + HOUR, EntryState.later),
        ('REGISTRATION_CLOSED', NOW - HOUR, EntryState.later),
        ('REGISTRATION_OPEN',   None,       EntryState.without_time),
        ('ONGOING',             NOW + HOUR, EntryState.now),
        ('ONGOING',             None,       EntryState.now),
        ('PAUSED',              NOW - HOUR, EntryState.now),
        ('COMPLETED',           NOW + HOUR, EntryState.over),
        ('COMPLETED',           None,       EntryState.over),
    ],
)
# fmt: on
def test_linked_entry(status_name, start_time, expected):
    entry = _entry(starts_at=start_time, tournament_id=TOURNAMENT_ID)

    timetable = _build(entry, status_name, start_time)

    sections = {
        EntryState.now: timetable.now,
        EntryState.later: timetable.next,
        EntryState.without_time: timetable.without_time,
        EntryState.over: timetable.over,
        EntryState.hidden: timetable.hidden,
    }
    assert {state for state, items in sections.items() if items} == {expected}
    assert sections[expected][0].starts_at == start_time


# fmt: off
@pytest.mark.parametrize(
    ('status_name', 'start_time', 'now', 'expected'),
    [
        ('ONGOING',           NOW,  START - SECOND, EntryState.later),
        ('ONGOING',           None, START - SECOND, EntryState.without_time),
        ('ONGOING',           NOW,  START,          EntryState.now),
        ('PAUSED',            NOW,  END - SECOND,   EntryState.now),
        ('ONGOING',           NOW,  END,            EntryState.over),
        ('ONGOING',           None, END,            EntryState.without_time),
        ('REGISTRATION_OPEN', NOW,  END - SECOND,   EntryState.later),
        ('REGISTRATION_OPEN', NOW,  END,            EntryState.over),
        ('DRAFT',             NOW,  END,            EntryState.hidden),
    ],
)
# fmt: on
def test_linked_entry_ends_with_the_party(
    status_name, start_time, now, expected
):
    entry = _entry(starts_at=start_time, tournament_id=TOURNAMENT_ID)

    timetable = _build(entry, status_name, start_time, now)

    sections = {
        EntryState.now: timetable.now,
        EntryState.later: timetable.next,
        EntryState.without_time: timetable.without_time,
        EntryState.over: timetable.over,
        EntryState.hidden: timetable.hidden,
    }
    assert {state for state, items in sections.items() if items} == {expected}


def test_moved_tournament_names_the_old_time():
    entry = _entry(starts_at=NOW + HOUR, tournament_id=TOURNAMENT_ID)

    [moved] = _build(entry, 'REGISTRATION_CLOSED', NOW + 2 * HOUR).next
    [unmoved] = _build(entry, 'REGISTRATION_CLOSED', NOW + HOUR).next

    assert moved.starts_at == NOW + 2 * HOUR
    assert moved.moved_from == NOW + HOUR
    assert unmoved.moved_from is None


def test_entry_of_a_missing_tournament_keeps_its_announced_time():
    entry = _entry(
        starts_at=NOW - HOUR,
        ends_at=NOW + HOUR,
        tournament_id=TOURNAMENT_ID,
    )

    [item] = onsite_domain_service.build_timetable([entry], {}, PARTY, NOW).now

    assert item.tournament is None
    assert item.starts_at == NOW - HOUR
    assert item.moved_from is None
