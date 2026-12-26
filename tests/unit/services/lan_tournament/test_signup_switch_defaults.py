"""
tests.unit.services.lan_tournament.test_signup_switch_defaults
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import json
from types import SimpleNamespace

import pytest

from byceps.services.lan_tournament import tournament_domain_service
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.tournament_details_domain_service import (
    build_public_details,
    details_from_json,
    details_to_json,
    normalize_details,
    PublicDetail,
)


SWITCHES = ('waitlist_enabled', 'waitlist_auto_promote')


def _normalize(raw, contestant_type):
    return normalize_details(
        raw,
        start_time=None,
        contestant_type=contestant_type,
        game_format=None,
    ).unwrap()


def _tournament(details, **kwargs):
    return SimpleNamespace(
        details=details,
        elimination_mode=None,
        **kwargs,
    )


@pytest.mark.parametrize('data', [None, {}, {'attempts': 3}])
def test_stored_row_without_keys_reads_as_on(data):
    details = details_from_json(data)

    assert [getattr(details, name) for name in SWITCHES] == [True] * 2


def test_off_survives_round_trip():
    details = TournamentDetails(**dict.fromkeys(SWITCHES, False))

    data = json.loads(json.dumps(details_to_json(details)))

    assert data == dict.fromkeys(SWITCHES, False)
    assert details_from_json(data) == details
    assert _normalize(data, ContestantType.TEAM) == details


@pytest.mark.parametrize('value', [True, False])
def test_retired_individual_signup_key_is_ignored(value):
    data = {'individual_signup': value}

    for details in (
        details_from_json(data),
        _normalize(data, ContestantType.TEAM),
        _normalize(data, ContestantType.SOLO),
    ):
        assert details == TournamentDetails()
        assert details_to_json(details) == {}
        assert not hasattr(details, 'individual_signup')
        assert build_public_details(_tournament(details)) == []


def test_solo_tournament_keeps_waitlist_switches():
    details = _normalize(dict.fromkeys(SWITCHES, False), ContestantType.SOLO)

    assert details.waitlist_enabled is False
    assert details.waitlist_auto_promote is False


def test_public_details_show_only_off():
    assert build_public_details(_tournament(TournamentDetails())) == []

    details = TournamentDetails(**dict.fromkeys(SWITCHES, False))

    assert build_public_details(_tournament(details)) == [
        PublicDetail('Waitlist', 'No', 'flag', enforced=True),
    ]


# fmt: off
@pytest.mark.parametrize(
    ('max_players_in_team', 'max_substitutes', 'expected'),
    [
        (None, None, None),
        (None, 2,    None),
        (5,    None, 5),
        (5,    0,    5),
        (5,    2,    7),
    ],
)
# fmt: on
def test_max_team_roster(max_players_in_team, max_substitutes, expected):
    tournament = _tournament(
        TournamentDetails(max_substitutes=max_substitutes),
        max_players_in_team=max_players_in_team,
    )

    assert Tournament.max_team_roster.fget(tournament) == expected


# fmt: off
@pytest.mark.parametrize(
    ('max_teams', 'team_count', 'expected'),
    [
        (None, 3, None),
        (4,    0, 4),
        (4,    4, 0),
        (4,    6, 0),
    ],
)
# fmt: on
def test_free_team_slots(max_teams, team_count, expected):
    tournament = _tournament(TournamentDetails(), max_teams=max_teams)

    assert (
        tournament_domain_service.free_team_slots(tournament, team_count)
        == expected
    )


# fmt: off
@pytest.mark.parametrize(
    ('auto_promote', 'free', 'open_entries', 'expected'),
    [
        # no limit
        (True,  None, 0, False),
        (True,  None, 1, False),
        (False, None, 0, False),
        (False, None, 1, True),
        # full
        (True,  0,    0, True),
        (False, 0,    0, True),
        # free places
        (True,  2,    0, False),
        (True,  2,    1, False),
        (False, 2,    0, False),
        (False, 2,    1, True),
    ],
)
# fmt: on
def test_is_closed_for_newcomers(auto_promote, free, open_entries, expected):
    tournament = _tournament(
        TournamentDetails(waitlist_auto_promote=auto_promote)
    )

    assert (
        tournament_domain_service.is_closed_for_newcomers(
            tournament, free=free, open_entries=open_entries
        )
        is expected
    )
