"""
tests.unit.services.lan_tournament.test_waitlist_domain
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

import pytest

from byceps.services.lan_tournament.models.tournament import (
    Tournament,
    TournamentID,
)
from byceps.services.lan_tournament.tournament_domain_service import (
    free_slots,
    is_tournament_full,
    validate_participant_count,
)
from byceps.services.party.models import PartyID

from tests.helpers import generate_uuid


NOW = datetime(2025, 6, 15, 14, 0, 0)


def test_free_slots_unlimited_is_none():
    tournament = _create_tournament(max_players=None)

    assert free_slots(tournament, 0) is None
    assert free_slots(tournament, 500) is None


def test_free_slots_never_negative_when_replacements_exceed_cap():
    tournament = _create_tournament(max_players=8)

    assert free_slots(tournament, 8) == 0
    assert free_slots(tournament, 9) == 0
    assert free_slots(tournament, 20) == 0


# fmt: off
@pytest.mark.parametrize(
    ('max_players', 'active_count', 'expected_full'),
    [
        (None,  0, False),  # unlimited, empty
        (None, 99, False),  # unlimited, many players
        (   8,  0, False),  # empty
        (   8,  7, False),  # one slot left
        (   8,  8, True),   # exactly at the cap
        (   8,  9, True),   # replacements over the cap
        (   1,  0, False),  # single slot, empty
        (   1,  1, True),   # single slot, taken
    ],
)
# fmt: on
def test_is_tournament_full_boundary(max_players, active_count, expected_full):
    tournament = _create_tournament(max_players=max_players)

    assert is_tournament_full(tournament, active_count) is expected_full


# fmt: off
@pytest.mark.parametrize(
    ('max_players', 'current_count', 'expected_ok'),
    [
        (None, 99, True),   # unlimited
        (   8,  7, True),   # one slot left
        (   8,  8, False),  # at the cap
        (   8,  9, False),  # over the cap
    ],
)
# fmt: on
def test_validate_participant_count_contract_unchanged(
    max_players, current_count, expected_ok
):
    tournament = _create_tournament(max_players=max_players)

    result = validate_participant_count(tournament, current_count)

    assert result.is_ok() is expected_ok
    if expected_ok:
        assert result.unwrap() is None
    else:
        assert result.unwrap_err() == 'Tournament is full.'

    assert result.is_err() is is_tournament_full(tournament, current_count)


def _create_tournament(*, max_players: int | None) -> Tournament:
    return Tournament(
        id=TournamentID(generate_uuid()),
        party_id=PartyID('test-party'),
        name='Test Tournament',
        game=None,
        description=None,
        image_url=None,
        ruleset=None,
        start_time=None,
        created_at=NOW,
        min_players=None,
        max_players=max_players,
        min_teams=None,
        max_teams=None,
        min_players_in_team=None,
        max_players_in_team=None,
        contestant_type=None,
        tournament_status=None,
        game_format=None,
        elimination_mode=None,
    )
