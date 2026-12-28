"""
tests.integration.services.lan_tournament.test_waiting_team_coin_conflict
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A coin conflict of a waiting team's member does not concern the start.
"""

# ruff: noqa: F811 -- the fixtures are imported

from datetime import datetime, UTC
from uuid import uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as view_helpers,
    tournament_coin_service as coins,
    tournament_match_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_team_waitlist_engine import (  # noqa: F401
    _team,
    _waiting,
    admin,
    make_world,
    world,
)


ELSEWHERE_COST = 12  # more than the 10 coins of each user


@pytest.fixture
def elsewhere(world):
    """Make a second tournament of the party to overbook users in."""
    result = tournament_service.create_tournament(
        world.party.id,
        f'Elsewhere {uuid4().hex[:8]}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament_id = result.unwrap()[0].id

    yield tournament_id

    db.session.rollback()
    tournament_service.delete_tournament(tournament_id)


def _overbook(tournament_id, user):
    tournament_repository.create_participant(
        TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=user.id,
            tournament_id=tournament_id,
            substitute_player=False,
            team_id=None,
            created_at=datetime.now(UTC),
            coin_cost_bound=ELSEWHERE_COST,
        )
    )
    db.session.commit()


def _roster(world):
    """Seat two teams, queue a third and generate the bracket."""
    active = _team(world, 'Alpha')
    _team(world, 'Bravo')
    waiting = _team(world, 'Charlie', waiting=True)
    assert _waiting(world) == {waiting.team.id}
    generated = tournament_match_service.generate_single_elimination_bracket(
        world.tournament_id
    )
    assert generated.is_ok(), generated.unwrap_err()
    return active.users[0], waiting.users[0]


def _named(world):
    tournament = tournament_repository.get_tournament(
        world.tournament_id, fresh=True
    )
    return view_helpers.start_gate(tournament).coin_conflicts


def _start(world, admin, **kwargs):
    return tournament_service.change_status(
        world.tournament_id, TournamentStatus.ONGOING, admin.id, **kwargs
    )


def test_waiting_member_raises_no_conflict(world, elsewhere, admin):
    _, waiting = _roster(world)
    _overbook(elsewhere, waiting)

    assert _named(world) == ()
    started = _start(world, admin)
    assert started.is_ok(), started.unwrap_err()


def test_active_player_raises_a_conflict(world, elsewhere, admin):
    active, _ = _roster(world)
    _overbook(elsewhere, active)

    assert _named(world) == (active.screen_name,)
    refused = _start(world, admin)
    assert refused.is_err()
    assert refused.unwrap_err() == coins.COIN_CONFLICT_START_ACK_REQUIRED_ERROR
    started = _start(world, admin, ack_coin_conflicts=True)
    assert started.is_ok(), started.unwrap_err()


def test_only_the_active_player_is_named(world, elsewhere, admin):
    active, waiting = _roster(world)
    _overbook(elsewhere, active)
    _overbook(elsewhere, waiting)

    assert _named(world) == (active.screen_name,)
