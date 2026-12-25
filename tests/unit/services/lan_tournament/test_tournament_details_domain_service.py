"""
tests.unit.services.lan_tournament.test_tournament_details_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import dataclasses
from datetime import datetime, timedelta, timezone, UTC
import json
from pathlib import Path
from types import SimpleNamespace

from babel.messages.pofile import read_po
import pytest

from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    Aggregation,
    CheckinMode,
    NoShowRule,
    PUBLIC_DETAIL_FIELDS,
    ResultKind,
    SeedingMethod,
    SideChoice,
    TieRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.validation_message import (
    ValidationMessage,
)
from byceps.services.lan_tournament.tournament_details_domain_service import (
    build_public_details,
    PUBLIC_DETAIL_CHOICE_LABELS,
    PUBLIC_DETAIL_FLAG_LABEL,
    PUBLIC_DETAIL_LABELS,
    PUBLIC_DETAIL_OFF_LABEL,
    PublicDetail,
    details_from_json,
    details_to_json,
    normalize_details,
)


PO_FILE = (
    Path(__file__).resolve().parents[4]
    / 'byceps/translations/de/LC_MESSAGES/messages.po'
)

START = datetime(2026, 10, 9, 18, 0)

FULL = TournamentDetails(
    seeding_method=SeedingMethod.RATING,
    participation_prizes=True,
    max_substitutes=0,
    individual_signup=False,
    team_search=True,
    waitlist_enabled=False,
    waitlist_auto_promote=False,
    best_of=1,
    best_of_semifinal=3,
    best_of_final=5,
    best_of_third_place=7,
    consolation_round=True,
    map_pool='de_dust2\nde_nuke',
    side_choice=SideChoice.HIGHER_SEED,
    map_veto=True,
    result_kind=ResultKind.TIME,
    attempts=3,
    aggregation=Aggregation.AVERAGE,
    submission_deadline=datetime(2026, 10, 10, 12, 0),
    tie_rule=TieRule.SHARED,
    screenshot_required=True,
    orga_verification=True,
    planned_end=datetime(2026, 10, 9, 23, 0),
    match_minutes=30,
    changeover_minutes=0,
    parallel_matches=4,
    playoff_break_minutes=0,
    registration_opens_at=datetime(2026, 10, 1, 10, 0),
    registration_closes_at=datetime(2026, 10, 9, 17, 0),
    checkin_opens_at=datetime(2026, 10, 9, 17, 0),
    checkin_closes_at=datetime(2026, 10, 9, 17, 55),
    checkin_mode=CheckinMode.CAPTAIN,
    no_show_rule=NoShowRule.REMOVE,
    late_signup=True,
    reminders=True,
    onsite_only=True,
    contact='orga@example.org',
    discord='#turnier',
    internal_notes='Line one\nLine two',
)


def _normalize(
    raw, *, start_time=START, contestant_type=None, game_format=None
):
    return normalize_details(
        raw,
        start_time=start_time,
        contestant_type=contestant_type,
        game_format=game_format,
    )


@pytest.mark.parametrize('data', [None, {}])
def test_empty_document_gives_defaults(data):
    assert details_from_json(data) == TournamentDetails()
    assert details_to_json(TournamentDetails()) == {}
    assert _normalize({}).unwrap() == TournamentDetails()


def test_json_round_trip_keeps_all_fields():
    unset = [
        f.name
        for f in dataclasses.fields(FULL)
        if getattr(FULL, f.name) == f.default
    ]
    assert unset == []

    data = json.loads(json.dumps(details_to_json(FULL)))

    assert len(data) == 39
    assert data['planned_end'] == '2026-10-09T23:00:00Z'
    assert data['seeding_method'] == 'RATING'
    assert details_from_json(data) == FULL
    assert _normalize(data).unwrap() == FULL
    assert _normalize(dataclasses.asdict(FULL)).unwrap() == FULL


def test_times_with_offset_become_naive_utc():
    aware = datetime(2026, 10, 9, 22, 0, tzinfo=timezone(timedelta(hours=2)))

    details = _normalize(
        {
            'planned_end': aware,
            'checkin_opens_at': '2026-10-09T19:00:00+02:00',
        }
    ).unwrap()

    assert details.planned_end == datetime(2026, 10, 9, 20, 0)
    assert details.checkin_opens_at == datetime(2026, 10, 9, 17, 0)


@pytest.mark.parametrize(
    'data',
    [
        [],
        'text',
        42,
        {'unknown': 1, 'planned_end': 5},
        {'max_substitutes': True, 'attempts': 10**100, 'best_of': 2},
        {'best_of': True, 'best_of_final': 3.0, 'map_veto': 1},
        {'seeding_method': ['RANDOM'], 'side_choice': {'a': 1}},
        {'tie_rule': 'nope', 'checkin_mode': 1},
        {'contact': 'a\x00b', 'discord': '\ud800', 'map_pool': ['x']},
        {'internal_notes': 'x' * 10_001, 'late_signup': 'true'},
        {'planned_end': '2026-10-09T20:00:00', 'checkin_opens_at': 'x' * 999},
        {'planned_end': '0001-01-01T00:00:00+14:00'},
        {'planned_end': '9999-12-31T23:59:59-14:00'},
        {'planned_end': '1800-01-01T00:00:00Z'},
    ],
)
def test_stored_garbage_is_dropped(data):
    assert details_from_json(data) == TournamentDetails()


def test_stored_garbage_keeps_valid_neighbours():
    details = details_from_json({'attempts': 3, 'best_of': 'x', 'junk': None})

    assert details == TournamentDetails(attempts=3)


@pytest.mark.parametrize(
    ('field', 'minimum', 'maximum'),
    [
        ('max_substitutes', 0, 32),
        ('attempts', 1, 99),
        ('match_minutes', 1, 1440),
        ('changeover_minutes', 0, 240),
        ('parallel_matches', 1, 1024),
        ('playoff_break_minutes', 0, 1440),
    ],
)
def test_number_ranges(field, minimum, maximum):
    for value in (minimum, maximum):
        assert getattr(_normalize({field: value}).unwrap(), field) == value

    assert _normalize({field: minimum - 1}).unwrap_err() == {
        field: ValidationMessage(
            'Number must be at least %(min)s.', (('min', minimum),)
        )
    }
    assert _normalize({field: maximum + 1}).unwrap_err() == {
        field: ValidationMessage('At most %(max)s.', (('max', maximum),))
    }


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('attempts', True),
        ('attempts', '3'),
        ('best_of', True),
        ('best_of', 2),
        ('map_veto', 1),
        ('seeding_method', 'random'),
        ('planned_end', 'tomorrow'),
        ('contact', 7),
        ('contact', 'a\x00b'),
        ('contact', 'x' * 201),
        ('discord', 'x' * 201),
        ('map_pool', 'x' * 2001),
        ('internal_notes', 'x' * 10_001),
    ],
    ids=lambda v: str(v)[:20],
)
def test_invalid_values_are_refused(field, value):
    assert list(_normalize({field: value}).unwrap_err()) == [field]


def test_blank_values_are_unset():
    raw = {'best_of': '', 'seeding_method': '', 'contact': '  ', 'x': 1}

    assert _normalize(raw).unwrap() == TournamentDetails()


@pytest.mark.parametrize('end', [START, START - timedelta(minutes=1)])
def test_end_before_start_is_refused(end):
    assert _normalize({'planned_end': end}).unwrap_err() == {
        'planned_end': ValidationMessage('The end must be after the start.')
    }


def test_end_is_compared_with_an_aware_start():
    result = _normalize(
        {'planned_end': START}, start_time=START.replace(tzinfo=UTC)
    )

    assert list(result.unwrap_err()) == ['planned_end']


@pytest.mark.parametrize(
    ('opens', 'closes'),
    [
        ('registration_opens_at', 'registration_closes_at'),
        ('checkin_opens_at', 'checkin_closes_at'),
    ],
)
def test_window_end_must_not_be_before_its_start(opens, closes):
    assert _normalize({opens: START, closes: START}).is_ok()

    errors = _normalize(
        {opens: START, closes: START - timedelta(minutes=1)}
    ).unwrap_err()

    assert errors == {
        closes: ValidationMessage('The end must not be before the start.')
    }


def test_fields_of_other_formats_are_reset():
    raw = details_to_json(FULL)

    ffa = _normalize(
        raw,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.FREE_FOR_ALL,
    ).unwrap()
    highscore = _normalize(
        raw,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.HIGHSCORE,
    ).unwrap()
    one_v_one = _normalize(raw, game_format=GameFormat.ONE_V_ONE).unwrap()

    assert ffa.best_of is None
    assert ffa.map_pool is None
    assert ffa.consolation_round is False
    assert ffa.attempts is None
    assert ffa.team_search is True
    assert ffa.checkin_mode == CheckinMode.CAPTAIN
    assert highscore.best_of is None
    assert highscore.attempts == 3
    assert highscore.max_substitutes is None
    assert highscore.individual_signup is True
    assert highscore.waitlist_enabled is False
    assert highscore.waitlist_auto_promote is False
    assert highscore.team_search is False
    assert highscore.checkin_mode is None
    assert one_v_one.best_of == 1
    assert one_v_one.result_kind is None
    assert one_v_one.submission_deadline is None


def test_invalid_value_of_an_unfit_field_is_not_reported():
    result = _normalize({'best_of': 2}, game_format=GameFormat.FREE_FOR_ALL)

    assert result.unwrap() == TournamentDetails()


def test_public_fields_exclude_internal_notes():
    private = {
        'internal_notes',
        'match_minutes',
        'changeover_minutes',
        'parallel_matches',
        'playoff_break_minutes',
        'reminders',
        'waitlist_auto_promote',
    }
    names = {f.name for f in dataclasses.fields(TournamentDetails)}

    assert len(PUBLIC_DETAIL_FIELDS) == len(set(PUBLIC_DETAIL_FIELDS))
    assert set(PUBLIC_DETAIL_FIELDS) == names - private


def _tournament(details):
    return SimpleNamespace(details=details)


def test_every_public_field_and_choice_has_a_label():
    enum_members = [
        member
        for enum_class in (
            SeedingMethod,
            SideChoice,
            ResultKind,
            Aggregation,
            TieRule,
            CheckinMode,
            NoShowRule,
        )
        for member in enum_class
    ]

    assert set(PUBLIC_DETAIL_LABELS) == set(PUBLIC_DETAIL_FIELDS)
    assert set(PUBLIC_DETAIL_CHOICE_LABELS) == set(enum_members)


def test_every_public_msgid_has_german():
    with PO_FILE.open('rb') as f:
        catalog = read_po(f, locale='de')
    msgids = [
        *PUBLIC_DETAIL_LABELS.values(),
        *PUBLIC_DETAIL_CHOICE_LABELS.values(),
        PUBLIC_DETAIL_FLAG_LABEL,
        PUBLIC_DETAIL_OFF_LABEL,
    ]

    missing = [
        msgid
        for msgid in msgids
        if not (message := catalog.get(msgid)) or not message.string
    ]

    assert missing == []


def test_public_details_leave_out_unset_and_private_values():
    details = TournamentDetails(
        max_substitutes=0, match_minutes=30, internal_notes='secret'
    )

    entries = build_public_details(_tournament(details))

    assert entries == [
        PublicDetail('Substitutes per team', 0, 'number', enforced=True)
    ]
    assert build_public_details(_tournament(TournamentDetails())) == []


def test_public_details_kinds():
    entries = build_public_details(_tournament(FULL))

    by_label = {entry.label: entry for entry in entries}
    assert len(entries) == len(PUBLIC_DETAIL_FIELDS)
    assert by_label['Team search'].kind == 'flag'
    assert by_label['Team search'].value == 'Yes'
    assert by_label['Side choice'].value == 'Higher seed'
    assert by_label['Planned end'].value == FULL.planned_end
    assert by_label['Map pool'].kind == 'text'
