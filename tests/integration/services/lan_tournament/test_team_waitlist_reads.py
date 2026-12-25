"""
tests.integration.services.lan_tournament.test_team_waitlist_reads
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A team with an open waitlist entry is left out of the team reads and
holds no coins.
"""

from dataclasses import replace
from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_history_service as history,
    tournament_coin_repository,
    tournament_coin_service as coins,
    tournament_elimination_service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_substitute_service,
    tournament_team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.coin import CoinMovementKind
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


COST = 3


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'WaitReadsAdmin{uuid4().hex[:8]}')


@pytest.fixture
def world(make_brand, make_party, make_user, make_ticket_category, admin):
    """A party with coins and one team tournament with three teams."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'waitreads{suffix}', f'Wait Reads Brand {suffix}')
    party = make_party(
        brand,
        PartyID(f'lan-party-waitreads-{suffix}'),
        f'LAN Party Wait Reads {suffix}',
    )
    category = make_ticket_category(party.id, 'Wait Reads Entry')

    def ticketed_user(name):
        user = make_user(f'{name}{uuid4().hex[:8]}')
        ticket_creation_service.create_ticket(category, user, user=user)
        return user

    result = tournament_service.create_tournament(
        party.id,
        f'Wait Reads {suffix}',
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=2,
        max_teams=2,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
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

    teams, captains, members = [], [], []
    for label in ('Alpha', 'Bravo', 'Charlie'):
        captain = ticketed_user(f'Cap{label}')
        team = TournamentTeam(
            id=TournamentTeamID(generate_uuid7()),
            tournament_id=tournament.id,
            name=f'Team {label}',
            tag=label[:3].upper(),
            description=None,
            image_url=None,
            captain_user_id=captain.id,
            join_code=None,
            created_at=datetime.now(UTC),
        )
        tournament_repository.create_team(team)
        participant = TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=captain.id,
            tournament_id=tournament.id,
            substitute_player=False,
            team_id=team.id,
            created_at=datetime.now(UTC),
            coin_cost_bound=COST,
        )
        tournament_repository.create_participant(participant)
        db.session.commit()
        teams.append(team)
        captains.append(captain)
        members.append(participant)

    yield SimpleNamespace(
        party=party,
        tournament=tournament_repository.get_tournament(
            tournament.id, fresh=True
        ),
        teams=teams,
        captains=captains,
        members=members,
        ticketed_user=ticketed_user,
    )

    db.session.rollback()
    tournament_service.delete_tournament(tournament.id)


def _set_auto_promote_off(world):
    tournament = tournament_repository.get_tournament(
        world.tournament.id, fresh=True
    )
    tournament_repository.update_tournament(
        replace(
            tournament,
            details=replace(tournament.details, waitlist_auto_promote=False),
        )
    )


def _queue(world, index):
    """Put the team on the waitlist."""
    tournament_waitlist_repository.create_entry_flush(
        world.tournament.id,
        world.captains[index].id,
        datetime.now(UTC),
        team_id=world.teams[index].id,
    )
    db.session.commit()


def _team_ids(world, **kwargs):
    return [
        t.id
        for t in tournament_repository.get_teams_for_tournament(
            world.tournament.id, **kwargs
        )
    ]


def test_waiting_team_not_in_team_list(world):
    tournament_id = world.tournament.id
    alpha, bravo, charlie = (t.id for t in world.teams)

    _queue(world, 2)

    assert _team_ids(world) == [alpha, bravo]
    assert _team_ids(world, include_removed=True) == [alpha, bravo]
    assert _team_ids(world, include_waiting=True) == [alpha, bravo, charlie]
    assert [
        t.id
        for t in tournament_team_service.get_teams_for_tournament(tournament_id)
    ] == [alpha, bravo]
    assert tournament_repository.get_team_counts_for_tournaments(
        [tournament_id]
    ) == {tournament_id: 2}
    assert (
        tournament_repository.get_team_member_counts(tournament_id)[charlie]
        == 1
    )

    # A closed entry says nothing: the team has moved up.
    entry = tournament_waitlist_repository.find_open_entry_by_team(charlie)
    db.session.execute(
        db.text(
            'UPDATE lan_tournament_waitlist_entries'
            " SET closed_at = now(), close_reason = 'promoted'"
            ' WHERE id = :id'
        ),
        {'id': entry.id},
    )
    db.session.commit()

    assert _team_ids(world) == [alpha, bravo, charlie]


def test_waiting_team_frees_coins(world):
    captain = world.captains[2]
    before = coins.get_balance(world.party.id, captain.id)
    assert (before.bound, before.free) == (COST, 10 - COST)

    _queue(world, 2)

    after = coins.get_balance(world.party.id, captain.id)
    assert (after.bound, after.free) == (0, 10)
    other = coins.get_balance(world.party.id, world.captains[0].id)
    assert other.bound == COST


def test_waiting_team_not_in_seeding_roster(world):
    _queue(world, 2)

    board = tournament_seeding_service.get_board(world.tournament.id)

    assert board.is_ok(), board.unwrap_err()
    assert sorted(board.unwrap().state.roster) == sorted(
        str(t.id) for t in world.teams[:2]
    )


def test_name_of_waiting_team_is_taken(world):
    # With the automatic on, the freed place would go to the waiting team.
    _set_auto_promote_off(world)
    _queue(world, 2)
    newcomer = world.ticketed_user('Newcomer')

    assert (
        tournament_repository.find_active_team_by_name(
            world.tournament.id, 'team charlie'
        ).id
        == world.teams[2].id
    )
    assert (
        tournament_repository.find_active_team_by_tag(
            world.tournament.id, 'cha'
        ).id
        == world.teams[2].id
    )
    # Alpha leaves a place, so the team limit is not what refuses.
    tournament_repository.soft_delete_participants_by_ids(
        {world.members[0].id}, datetime.now(UTC)
    )
    db.session.commit()
    assert tournament_team_service.delete_team(world.teams[0].id).is_ok()
    result = tournament_team_service.create_team(
        world.tournament.id, 'Team Charlie', newcomer.id
    )
    assert result.is_err()
    assert result.unwrap_err() == (
        'A team with this name already exists in this tournament.'
    )


def test_history_kind_waitlisted(world):
    history.record_movements(world.party.id)

    _queue(world, 2)
    movements = history.record_movements(world.party.id)

    assert [(m.user_id, m.kind, m.delta) for m in movements] == [
        (world.captains[2].id, CoinMovementKind.WAITLISTED, COST)
    ]
    stored = tournament_coin_repository.get_history(
        world.party.id, offset=0, limit=1
    )
    assert stored[0].kind == CoinMovementKind.WAITLISTED


def test_waiting_is_not_out(world):
    tournament = world.tournament
    captain = world.captains[2]
    free_agent = world.ticketed_user('FreeAgent')

    _queue(world, 2)

    states = tournament_elimination_service.get_out_states(tournament.id)
    assert states[str(world.teams[2].id)] is OutReason.WAITING
    assert states[str(world.teams[0].id)] is OutReason.NOT_OUT
    assert tournament_substitute_service.is_eligible_candidate(
        tournament, free_agent.id
    ).is_ok()
    result = tournament_substitute_service.is_eligible_candidate(
        tournament, captain.id
    )
    assert result.is_err()
    assert result.unwrap_err() == (
        tournament_substitute_service.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    )
