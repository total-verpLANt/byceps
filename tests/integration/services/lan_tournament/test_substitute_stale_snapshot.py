"""
tests.integration.services.lan_tournament.test_substitute_stale_snapshot
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A substitute swap moves the candidate's existing row to the new team. The
row binds the coins of the tournament's current cost, the number the
activation gate checked, not the cost it was snapshotted with at sign-up.
"""

from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import delete, select, text, update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service as coins,
    tournament_elimination_service,
    tournament_invitation_service as invitations,
    tournament_log_service,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_service,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.match_readiness import (
    DbMatchInvitation,
    DbMatchPairing,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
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
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


PARTY_ID = PartyID('lan-party-substitute-stale-snapshot')

# Every user owns 10 coins. The cost of the tournament is 5 at sign-up.
OWNED = 10
COST = 5
ELSEWHERE_COST = 8


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('substitutestalesnapshotbrand', 'Stale Snapshot Brand')
    return make_party(brand, PARTY_ID, 'LAN Party Stale Snapshot')


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'StaleSnapAdmin{generate_uuid7().hex[-8:]}')


@pytest.fixture(scope='module')
def coin_party(party, admin):
    """Turn coins on for the party."""
    enabled = coins.set_party_coin_settings(
        party.id,
        enabled=True,
        default_coins=OWNED,
        expected_revision=0,
        confirm_overbook=False,
        initiator=admin,
    )
    assert enabled.is_ok(), enabled.unwrap_err()
    return party


@pytest.fixture(scope='module')
def new_user(party, make_user, make_ticket_category):
    """Make users with a party ticket, as a candidate needs one."""
    category = make_ticket_category(
        party.id, f'Stale Snapshot {generate_uuid7().hex[-8:]}'
    )

    def create(label):
        user = make_user(f'Snap{label}-{generate_uuid7().hex[-8:]}')
        ticket_creation_service.create_ticket(category, user, user=user)
        return user

    return create


@pytest.fixture
def enqueue(monkeypatch):
    """Stand in for the queue that the invitation dispatch uses."""
    mock = Mock()
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', mock)
    return mock


@pytest.fixture
def world(coin_party, admin, new_user, enqueue):
    """Build a running team tournament; coins are on, the cost is 5.

    Team A has a captain and two members, team B a captain and one member.
    `loose` is registered without a team.
    """
    created = []

    def build():
        tournament = _create_tournament(
            coin_party,
            created,
            contestant_type=ContestantType.TEAM,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            max_players_in_team=3,
        )
        users = SimpleNamespace(
            captain_a=new_user('CaptainA'),
            member_a=new_user('MemberA'),
            other_a=new_user('OtherA'),
            captain_b=new_user('CaptainB'),
            member_b=new_user('MemberB'),
            loose=new_user('Loose'),
        )
        teams = []
        for captain, members in (
            (users.captain_a, (users.member_a, users.other_a)),
            (users.captain_b, (users.member_b,)),
        ):
            _add(tournament, captain)
            made = team_service.create_team(
                tournament.id, f'Team {generate_uuid7()}', captain.id
            )
            assert made.is_ok(), made.unwrap_err()
            team, _ = made.unwrap()
            for member in members:
                _add(tournament, member, team_id=team.id)
            teams.append(team)
        _add(tournament, users.loose)

        db.session.get(
            DbTournament, tournament.id
        ).tournament_status = TournamentStatus.ONGOING.name
        db.session.commit()
        return SimpleNamespace(
            party=coin_party,
            tournament=tournament,
            admin=admin,
            created=created,
            team_a=teams[0],
            team_b=teams[1],
            match_id=_add_match(tournament.id, teams),
            **vars(users),
        )

    yield build
    db.session.rollback()
    for tournament_id in created:
        _purge(tournament_id)


# -------------------------------------------------------------------- #
# helpers


def _create_tournament(party, created, *, cost=COST, **settings):
    result = tournament_service.create_tournament(
        party.id,
        f'Stale snapshot {generate_uuid7()}',
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        coin_cost=cost,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    created.append(tournament.id)
    return tournament


def _add(tournament, user, *, team_id=None):
    added = participant_service.admin_add_participant(
        tournament.id, user.id, team_id=team_id
    )
    assert added.is_ok(), added.unwrap_err()


def _add_match(tournament_id, teams):
    now = datetime.now(UTC).replace(tzinfo=None)
    match = DbTournamentMatch(
        generate_uuid7(), tournament_id, now, match_order=0, round=0
    )
    db.session.add(match)
    db.session.flush()
    for team in teams:
        db.session.add(
            DbTournamentMatchToContestant(
                generate_uuid7(), match.id, now, team_id=team.id
            )
        )
    db.session.commit()
    return match.id


def _decide_match(w, *, winner):
    """Confirm the match between the teams; the other team is out."""
    match = db.session.get(DbTournamentMatch, w.match_id)
    match.confirmed_by = w.admin.id
    for side in db.session.scalars(
        select(DbTournamentMatchToContestant).filter_by(
            tournament_match_id=match.id
        )
    ):
        side.score = 3 if side.team_id == winner.id else 1
    db.session.commit()


def _spend_elsewhere(w, user, cost):
    """Bind coins of the user in a solo tournament of the party."""
    elsewhere = _create_tournament(w.party, w.created, cost=cost)
    tournament_repository.create_participant(
        TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=user.id,
            tournament_id=elsewhere.id,
            substitute_player=False,
            team_id=None,
            created_at=datetime.now(UTC),
            coin_cost_bound=cost,
        )
    )
    db.session.commit()


def _set_cost(tournament, cost):
    """Change the cost as an orga does: sign-ups keep their snapshot."""
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(coin_cost=cost)
    )
    db.session.commit()


def _row(w, user):
    return tournament_repository.find_participant_by_user(
        w.tournament.id, user.id
    )


def _committed_snapshot(participant_id):
    """Read the snapshot through a connection of its own: committed rows."""
    with db.engine.connect() as connection:
        return connection.execute(
            text(
                'SELECT coin_cost_bound FROM lan_tournament_participants'
                ' WHERE id = :id'
            ),
            {'id': participant_id},
        ).scalar_one()


def _balance(w, user):
    return coins.get_balance(w.party.id, user.id)


def _offer(w, candidate):
    """Let an admin offer the candidate the place of a member of team A."""
    offered = substitutes.admin_insert_substitute(
        w.tournament.id,
        outgoing_participant_id=_row(w, w.member_a).id,
        candidate_user_id=candidate.id,
        initiator=w.admin,
        reason='stale snapshot',
    )
    assert offered.is_ok(), offered.unwrap_err()
    return offered.unwrap()


def _accept(w, substitution, candidate):
    return substitutes.accept_substitution(
        w.tournament.id, substitution.id, candidate=candidate
    )


def _overbook_entries(w):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            w.tournament.id
        )
        if e.event_type == 'participant-coin-overbooked'
    ]


def _purge(tournament_id):
    db.session.rollback()
    if tournament_repository.find_tournament(tournament_id) is not None:
        tournament_service.delete_tournament(tournament_id)
    for model in (DbMatchInvitation, DbMatchPairing, DbTournamentLogEntry):
        db.session.execute(
            delete(model).where(model.tournament_id == tournament_id)
        )
    db.session.commit()


# -------------------------------------------------------------------- #
# tests


def test_lowered_cost_binds_the_current_cost_on_the_moved_row(world):
    w = world()
    _spend_elsewhere(w, w.loose, ELSEWHERE_COST)
    before = _row(w, w.loose)
    assert before.team_id is None
    assert _committed_snapshot(before.id) == COST
    assert _balance(w, w.loose).free == OWNED - ELSEWHERE_COST
    _set_cost(w.tournament, 1)

    accepted = _accept(w, _offer(w, w.loose), w.loose)

    moved = _row(w, w.loose)
    balance = _balance(w, w.loose)
    assert accepted.is_ok(), accepted.unwrap_err()
    assert moved.id == before.id
    assert moved.created_at == before.created_at
    assert moved.team_id == w.team_a.id
    assert _committed_snapshot(moved.id) == 1
    assert balance.bound == ELSEWHERE_COST + 1
    assert balance.free == OWNED - ELSEWHERE_COST - 1
    assert balance.free >= 0
    assert moved.coin_overbooked_at is None
    assert _overbook_entries(w) == []


def test_free_tournament_binds_nothing_on_the_moved_row(world):
    w = world()
    _spend_elsewhere(w, w.loose, ELSEWHERE_COST)
    assert _committed_snapshot(_row(w, w.loose).id) == COST
    _set_cost(w.tournament, 0)

    accepted = _accept(w, _offer(w, w.loose), w.loose)

    moved = _row(w, w.loose)
    balance = _balance(w, w.loose)
    assert accepted.is_ok(), accepted.unwrap_err()
    assert moved.team_id == w.team_a.id
    assert _committed_snapshot(moved.id) == 0
    assert balance.bound == ELSEWHERE_COST
    assert balance.free == OWNED - ELSEWHERE_COST


def test_raised_cost_gates_and_binds_the_same_number(world):
    w = world()
    _spend_elsewhere(w, w.loose, 3)
    assert _balance(w, w.loose).free == 7
    substitution = _offer(w, w.loose)

    # One coin more than the candidate has left: refused, nothing moves.
    _set_cost(w.tournament, 8)
    refused = _accept(w, substitution, w.loose)

    assert refused.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    assert _row(w, w.loose).team_id is None
    assert _committed_snapshot(_row(w, w.loose).id) == COST

    # Exactly what the candidate has left: the row binds all of it.
    _set_cost(w.tournament, 7)
    accepted = _accept(w, substitution, w.loose)

    moved = _row(w, w.loose)
    balance = _balance(w, w.loose)
    assert accepted.is_ok(), accepted.unwrap_err()
    assert moved.team_id == w.team_a.id
    assert _committed_snapshot(moved.id) == 7
    assert balance.bound == 3 + 7
    assert balance.free == 0


def test_candidate_from_an_out_team_binds_the_current_cost(world):
    w = world()
    _decide_match(w, winner=w.team_a)
    out_states = tournament_elimination_service.get_out_states(w.tournament.id)
    assert out_states[str(w.team_b.id)] is OutReason.BRACKET_LOSS
    assert _row(w, w.member_b).team_id == w.team_b.id
    assert _committed_snapshot(_row(w, w.member_b).id) == COST
    _spend_elsewhere(w, w.member_b, ELSEWHERE_COST)
    assert _balance(w, w.member_b).free == OWNED - ELSEWHERE_COST
    _set_cost(w.tournament, 1)

    accepted = _accept(w, _offer(w, w.member_b), w.member_b)

    moved = _row(w, w.member_b)
    balance = _balance(w, w.member_b)
    assert accepted.is_ok(), accepted.unwrap_err()
    assert moved.team_id == w.team_a.id
    assert _committed_snapshot(moved.id) == 1
    assert balance.bound == ELSEWHERE_COST + 1
    assert balance.free >= 0


def test_moved_row_keeps_a_legitimate_overbook_marker(world):
    w = world()
    before = _row(w, w.loose)
    marked = tournament_repository.set_participant_coin_overbooked_flush(
        before.id,
        at=datetime.now(UTC),
        by=w.admin.id,
        reason='acknowledged earlier',
    )
    assert marked
    db.session.commit()

    accepted = _accept(w, _offer(w, w.loose), w.loose)

    moved = _row(w, w.loose)
    assert accepted.is_ok(), accepted.unwrap_err()
    assert moved.team_id == w.team_a.id
    assert moved.coin_overbooked_at is not None
    assert moved.coin_overbooked_by == w.admin.id
    assert moved.coin_overbook_reason == 'acknowledged earlier'
