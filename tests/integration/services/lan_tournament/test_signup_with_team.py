"""
tests.integration.services.lan_tournament.test_signup_with_team
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Sign-up in one step, by creating or joining a team.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service as coins,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_service,
    tournament_team_service as teams,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service


COST = 3
SIGN_UP_ERROR = 'Sign up with a team: create one or join one.'


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TeamSignupAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    """Build a party with coins and an open team tournament."""
    created = []

    def _make(*, individual_signup=False, max_teams=4, team_size=4):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'teamsignup{suffix}', f'Team Signup Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-teamsignup-{suffix}'),
            f'LAN Party Team Signup {suffix}',
        )
        category = make_ticket_category(party.id, 'Team Signup Entry')

        def user(name, *, ticket=True):
            u = make_user(f'{name}{uuid4().hex[:8]}')
            if ticket:
                ticket_creation_service.create_ticket(category, u, user=u)
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Team Signup {suffix}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=team_size,
            max_teams=max_teams,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(individual_signup=individual_signup),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        db.session.execute(
            update(DbTournament)
            .where(DbTournament.id == tournament_id)
            .values(coin_cost=COST)
        )
        db.session.commit()
        assert coins.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=False,
            initiator=admin,
        ).is_ok()

        created.append(tournament_id)

        return SimpleNamespace(
            party=party, tournament_id=tournament_id, user=user
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


@contextmanager
def _capture(signal):
    events = []

    def _receiver(sender, *, event):
        events.append(event)

    signal.connect(_receiver)
    try:
        yield events
    finally:
        signal.disconnect(_receiver)


def _create(world, user, *, join_code=None):
    return teams.create_team(
        world.tournament_id,
        f'Team {uuid4().hex[:8]}',
        user.id,
        join_code=join_code,
        by_player=True,
    )


def _participant(world, user):
    db.session.rollback()
    return tournament_repository.find_participant_by_user(
        world.tournament_id, user.id
    )


def _set_cost(world, cost):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == world.tournament_id)
        .values(coin_cost=cost)
    )
    db.session.commit()


def test_single_signup_refused_when_off(make_world):
    world = make_world()
    user = world.user('solo')

    result = participants.join_tournament(world.tournament_id, user.id)

    assert result.unwrap_err() == SIGN_UP_ERROR
    assert _participant(world, user) is None


def test_create_team_registers_captain(make_world):
    world = make_world(max_teams=1)
    captain = world.user('captain')
    assert teams.check_team_creation(
        tournament_repository.get_tournament(world.tournament_id), captain.id
    ).is_ok()

    with _capture(signals.participant_joined) as joined:
        result = _create(world, captain)

    team = result.unwrap()[0]
    participant = _participant(world, captain)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]

    # A full tournament takes a waiting team, which costs nothing yet.
    _set_cost(world, 11)
    second = world.user('second')
    waiting = _create(world, second).unwrap()[0]
    assert tournament_waitlist_repository.get_waiting_team_ids(
        world.tournament_id
    ) == {waiting.id}
    assert _participant(world, second).coin_cost_bound == 0

    # Joining the waiting team needs no coins either.
    mate = world.user('mate')
    assert teams.join_team_by_user(waiting.id, mate.id).is_ok()
    assert _participant(world, mate).coin_cost_bound == 0


def test_join_team_registers_player(make_world):
    world = make_world(team_size=3)
    captain = world.user('captain')
    team = _create(world, captain, join_code='sesame').unwrap()[0]
    player = world.user('player')

    wrong = teams.join_team_by_user(team.id, player.id, 'wrong')
    assert wrong.unwrap_err() == 'Invalid join code.'
    assert _participant(world, player) is None

    with (
        _capture(signals.participant_joined) as joined,
        _capture(signals.team_member_joined) as members,
    ):
        result = teams.join_team_by_user(team.id, player.id, 'sesame')

    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, player)
    assert participant.team_id == team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]
    assert [e.participant_id for e in members] == [participant.id]

    again = teams.join_team_by_user(team.id, player.id, 'sesame')
    assert again.unwrap_err() == 'Participant is already on a team.'

    # A ticketless user cannot sign up through a team.
    stranger = world.user('stranger', ticket=False)
    refused = teams.join_team_by_user(team.id, stranger.id, 'sesame')
    assert refused.unwrap_err() == (
        'You must have a valid ticket for this party to join.'
    )
    assert _participant(world, stranger) is None
    assert _create(world, stranger).is_err()
    assert _participant(world, stranger) is None


def test_too_few_coins_registers_nobody(make_world):
    world = make_world()
    captain = world.user('captain')
    team = _create(world, captain).unwrap()[0]
    _set_cost(world, 11)
    player = world.user('player')
    founder = world.user('founder')

    assert teams.join_team_by_user(team.id, player.id).is_err()
    assert _create(world, founder).is_err()

    assert _participant(world, player) is None
    assert _participant(world, founder) is None
    assert (
        len(tournament_repository.get_teams_for_tournament(world.tournament_id))
        == 1
    )


def test_on_keeps_two_steps(make_world):
    world = make_world(individual_signup=True)
    captain = world.user('captain')

    assert _create(world, captain).unwrap_err() == (
        'The team captain must be a registered participant in this tournament.'
    )
    assert _participant(world, captain) is None
    assert participants.join_tournament(world.tournament_id, captain.id).is_ok()
    team = _create(world, captain).unwrap()[0]

    player = world.user('player')
    refused = teams.join_team_by_user(team.id, player.id)
    assert refused.unwrap_err() == 'You must join the tournament first.'
    assert _participant(world, player) is None
    assert participants.join_tournament(world.tournament_id, player.id).is_ok()
    assert teams.join_team_by_user(team.id, player.id).is_ok()
    assert _participant(world, player).team_id == team.id


def test_player_who_left_a_team_is_not_signed_up_again(make_world):
    world = make_world()
    first = _create(world, world.user('captain')).unwrap()[0]
    second = _create(world, world.user('other')).unwrap()[0]
    player = world.user('player')
    assert teams.join_team_by_user(first.id, player.id).is_ok()
    participant_id = _participant(world, player).id
    # Any new coin check would fail from here on.
    _set_cost(world, 11)

    def _assert_without_team():
        participant = _participant(world, player)
        assert participant.id == participant_id
        assert participant.team_id is None
        assert participant.coin_cost_bound == COST

    with _capture(signals.participant_joined) as joined:
        assert teams.leave_team(participant_id).is_ok()
        _assert_without_team()

        result = teams.join_team_by_user(second.id, player.id)
        assert result.is_ok(), result.unwrap_err()
        assert _participant(world, player).team_id == second.id

        assert teams.leave_team(participant_id).is_ok()
        _assert_without_team()

        founded = _create(world, player)
        assert founded.is_ok(), founded.unwrap_err()

    participant = _participant(world, player)
    assert participant.id == participant_id
    assert participant.team_id == founded.unwrap()[0].id
    assert participant.coin_cost_bound == COST
    assert joined == []
