"""
tests.integration.services.lan_tournament.test_team_roster_limit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A team roster holds the active places plus the substitutes.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import delete

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_invitation_service as invitations,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_service,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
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
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


# The last user has no ticket; the one before is the orga.
ORGA, TICKETLESS = 8, 9


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    token = generate_uuid7().hex[-8:]
    created = [make_user(f'Roster{i}-{token}') for i in range(TICKETLESS + 1)]
    category = make_ticket_category(party.id, f'Roster Limit {token}')
    for user in created[:TICKETLESS]:
        ticket_creation_service.create_ticket(category, user, user=user)
    return created


@pytest.fixture
def world(party, users, monkeypatch):
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())
    created = []

    def build(*, active, subs=0, team=True):
        result = tournament_service.create_tournament(
            party.id,
            f'Roster limit {generate_uuid7()}',
            contestant_type=ContestantType.TEAM,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            max_players_in_team=active,
            details=TournamentDetails(max_substitutes=subs or None),
        )
        tournament, _ = _ok(result)
        created.append(tournament.id)
        w = SimpleNamespace(tournament=tournament, users=users, team=None)
        if team:
            _register(w, 0)
            w.team, _ = _ok(
                team_service.create_team(
                    tournament.id, f'Team {generate_uuid7()}', users[0].id
                )
            )
        return w

    yield build

    for tournament_id in created:
        db.session.rollback()
        tournament_service.delete_tournament(tournament_id)
        for model in (DbMatchInvitation, DbMatchPairing, DbTournamentLogEntry):
            db.session.execute(
                delete(model).where(model.tournament_id == tournament_id)
            )
        db.session.commit()


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _register(w, *indexes):
    for i in indexes:
        _ok(
            participant_service.admin_add_participant(
                w.tournament.id, w.users[i].id
            )
        )


def _row(w, i):
    return tournament_repository.find_participant_by_user(
        w.tournament.id, w.users[i].id
    )


def _join(w, *indexes):
    """Register the users who are new, then join them in the given order."""
    for i in indexes:
        if _row(w, i) is None:
            _register(w, i)
        _ok(team_service.join_team(_row(w, i).id, w.team.id))


def _subs(w):
    """Return the user indexes of the team's substitutes."""
    flagged = {
        m.user_id
        for m in team_service.get_team_members(w.team.id)
        if m.substitute_player
    }
    return {i for i, user in enumerate(w.users) if user.id in flagged}


def _size(w):
    return len(team_service.get_team_members(w.team.id))


def _set_status(w, status):
    db.session.get(
        DbTournament, w.tournament.id
    ).tournament_status = status.name
    db.session.commit()


def test_join_up_to_active_plus_substitutes(world):
    w = world(active=2, subs=1)
    _join(w, 1, 2)
    _register(w, 3)

    refused = team_service.join_team(_row(w, 3).id, w.team.id)

    assert refused.unwrap_err() == 'Team is full.'
    assert _size(w) == 3
    assert _subs(w) == {2}

    # The orga's one-step creation has the same limit.
    other = world(active=2, subs=1, team=False)
    ids = [w.users[i].id for i in range(4)]
    too_many = team_service.admin_create_team_with_members(
        other.tournament.id, 'Four', ids, initiator=w.users[ORGA]
    )
    assert too_many.unwrap_err() == 'Team is full.'

    other.team = _ok(
        team_service.admin_create_team_with_members(
            other.tournament.id, 'Three', ids[:3], initiator=w.users[ORGA]
        )
    )
    assert _size(other) == 3
    assert _subs(other) == {2}


@pytest.mark.parametrize('path', ['admin_add_member', 'admin_add_participant'])
def test_orga_add_uses_same_limit(world, path):
    w = world(active=2, subs=1)

    def add(i):
        if path == 'admin_add_participant':
            return participant_service.admin_add_participant(
                w.tournament.id, w.users[i].id, team_id=w.team.id
            )
        _register(w, i)
        return team_service.admin_add_member(w.team.id, w.users[i].id)

    _ok(add(1))
    _ok(add(2))

    assert add(3).unwrap_err() == 'Team is full.'
    assert _size(w) == 3
    assert _subs(w) == {2}


def test_return_of_original_uses_same_limit(world):
    w = world(active=2, subs=1)
    _join(w, 1, 2)
    _set_status(w, TournamentStatus.ONGOING)

    # The substitute of the substitute player takes over the bench.
    offered = _ok(
        substitutes.admin_insert_substitute(
            w.tournament.id,
            outgoing_participant_id=_row(w, 2).id,
            candidate_user_id=w.users[3].id,
            initiator=w.users[ORGA],
            reason='ill',
        )
    )
    _ok(
        substitutes.accept_substitution(
            w.tournament.id, offered.id, candidate=w.users[3]
        )
    )
    assert _size(w) == 3
    assert _subs(w) == {3}

    def give_back():
        return substitutes.return_original(
            w.tournament.id,
            offered.id,
            initiator=w.users[ORGA],
            reason='back',
        )

    # A third player fills the place: no room for the original.
    _ok(team_service.remove_team_member(w.team.id, w.users[3].id))
    _ok(
        participant_service.admin_add_participant(
            w.tournament.id, w.users[4].id, team_id=w.team.id
        )
    )
    assert give_back().unwrap_err() == substitutes.SUBSTITUTE_TEAM_FULL_ERROR

    _ok(team_service.remove_team_member(w.team.id, w.users[4].id))
    _ok(give_back())
    assert _size(w) == 3
    assert _subs(w) == {2}


def test_no_substitutes_keeps_old_limit(world):
    w = world(active=2)
    _join(w, 1)
    _register(w, 2)

    refused = team_service.join_team(_row(w, 2).id, w.team.id)
    added = team_service.admin_add_member(w.team.id, w.users[2].id)

    assert refused.unwrap_err() == 'Team is full.'
    assert added.unwrap_err() == 'Team is full.'
    assert _size(w) == 2
    assert _subs(w) == set()


def test_sixth_member_is_substitute(world):
    w = world(active=5, subs=2)
    # User 1 registers first but joins last but one.
    _register(w, 1)
    _join(w, 2, 3, 4, 5)
    assert _subs(w) == set()

    _join(w, 1)
    assert _subs(w) == {1}

    _join(w, 6)
    assert _subs(w) == {1, 6}


@pytest.mark.parametrize(
    'path',
    [
        'remove_team_member',
        'leave_team',
        'leave_tournament',
        'admin_remove_participant',
        'remove_participants_without_tickets',
    ],
)
def test_first_substitute_moves_up(world, path):
    w = world(active=2, subs=2)
    leaver = TICKETLESS if path == 'remove_participants_without_tickets' else 1
    _join(w, leaver, 2, 3)
    assert _subs(w) == {2, 3}

    leaver_id = _row(w, leaver).id
    if path == 'remove_team_member':
        result = team_service.remove_team_member(w.team.id, w.users[leaver].id)
    elif path == 'leave_team':
        result = team_service.leave_team(leaver_id)
    elif path == 'leave_tournament':
        result = participant_service.leave_tournament(
            w.tournament.id, leaver_id
        )
    elif path == 'admin_remove_participant':
        result = participant_service.admin_remove_participant(
            w.tournament.id, leaver_id
        )
    else:
        result = participant_service.remove_participants_without_tickets(
            w.tournament.id, w.tournament.party_id
        )
    _ok(result)

    assert _subs(w) == {3}


def test_no_substitute_moves_up_after_start(world):
    w = world(active=2, subs=2)
    _join(w, 1, 2, 3)
    _set_status(w, TournamentStatus.ONGOING)

    _ok(team_service.remove_team_member(w.team.id, w.users[1].id))

    assert _subs(w) == {2, 3}


def test_captain_is_never_substitute(world):
    w = world(active=2, subs=2)
    _join(w, 1, 2, 3)

    # A substitute who takes over swaps places with the old captain.
    _ok(team_service.transfer_captain(w.team.id, w.users[3].id))
    assert _subs(w) == {0, 2}

    # The captaincy passes to the longest-standing member, a substitute.
    _ok(
        participant_service.admin_remove_participant(
            w.tournament.id, _row(w, 3).id
        )
    )
    assert team_service.get_team(w.team.id).captain_user_id == w.users[0].id
    assert _subs(w) == {2}


def test_new_team_of_a_former_substitute_has_an_active_captain(world):
    w = world(active=1, subs=1)
    _join(w, 1)
    assert _subs(w) == {1}
    # Deleting the team detaches its members and keeps their flag.
    _ok(team_service.delete_team(w.team.id))

    w.team, _ = _ok(
        team_service.create_team(w.tournament.id, 'Next', w.users[1].id)
    )

    assert _subs(w) == set()


def test_sign_up_into_a_full_team_makes_a_substitute(world):
    w = world(active=1, subs=1)

    participant, _ = _ok(
        participant_service.join_tournament(
            w.tournament.id, w.users[1].id, team_id=w.team.id
        )
    )

    assert participant.substitute_player
    assert _subs(w) == {1}
