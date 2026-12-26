"""
tests.integration.services.lan_tournament.test_roster_swap_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The roster-swap flush helpers and the held-original guard of the
participant service, on the real database.
"""

from datetime import datetime, timedelta, UTC

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'RosterSwap{i}') for i in range(8)]


@pytest.fixture(scope='module', autouse=True)
def tickets(make_ticket_category, party, users):
    category = make_ticket_category(party.id, 'Roster Swap Entry')
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)


def _team_tournament(party, teams, *, status=TournamentStatus.ONGOING):
    """Create the teams; the first user of each list is the captain."""
    result = tournament_service.create_tournament(
        party.id,
        f'Roster swap {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_players_in_team=3,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()

    created = []
    for captain, *members in teams:
        added = participant_service.admin_add_participant(
            tournament.id, captain.id
        )
        assert added.is_ok(), added.unwrap_err()
        team_result = team_service.create_team(
            tournament.id, f'Team {generate_uuid7()}', captain.id
        )
        assert team_result.is_ok(), team_result.unwrap_err()
        team, _ = team_result.unwrap()
        for member in members:
            added = participant_service.admin_add_participant(
                tournament.id, member.id, team_id=team.id
            )
            assert added.is_ok(), added.unwrap_err()
        created.append(team)

    _set_status(tournament.id, status)
    return tournament, created


def _set_status(tournament_id, status):
    db.session.get(DbTournament, tournament_id).tournament_status = status.name
    db.session.commit()


def _team_user_ids(team_id):
    return {m.user_id for m in team_service.get_team_members(team_id)}


def _active_row(tournament_id, user):
    return tournament_repository.find_participant_by_user(
        tournament_id, user.id
    )


def _removed_row(tournament_id, user):
    return tournament_repository.find_soft_deleted_participant_by_user(
        tournament_id, user.id
    )


def _soft_remove(tournament_id, user, *, now=None):
    now = now or datetime.now(UTC)
    participant = _active_row(tournament_id, user)
    participant_service._soft_remove_member_flush(participant, now=now)
    db.session.commit()
    return participant


def _hold_original(tournament, team, outgoing, candidate, *, status):
    """Soft-remove the user and create a substitution that holds the row."""
    participant = _soft_remove(tournament.id, outgoing)
    substitution = tournament_substitute_repository.create_substitution_flush(
        tournament_id=tournament.id,
        team_id=team.id,
        outgoing_participant_id=participant.id,
        outgoing_user_id=outgoing.id,
        outgoing_was_captain=False,
        candidate_user_id=candidate.id,
        source=SubstitutionSource.REQUEST,
        requested_by=candidate.id,
        requested_at=datetime.now(UTC),
    )
    assert substitution is not None
    if status is not SubstitutionStatus.REQUESTED:
        moved = tournament_substitute_repository.transition_status_flush(
            substitution.id,
            expected=SubstitutionStatus.REQUESTED,
            new=SubstitutionStatus.ACTIVE,
        )
        assert moved
    if status is SubstitutionStatus.RETURNED:
        returned = tournament_substitute_repository.transition_status_flush(
            substitution.id,
            expected=SubstitutionStatus.ACTIVE,
            new=SubstitutionStatus.RETURNED,
            returned_by=candidate.id,
            returned_at=datetime.now(UTC),
        )
        assert returned
    db.session.commit()
    return participant


# -------------------------------------------------------------------- #
# _attach_member_flush
# -------------------------------------------------------------------- #


def test_attach_moves_the_row_and_repoints_the_team(party, users):
    tournament, (team_a, team_b) = _team_tournament(
        party, [users[:2], users[2:5]]
    )
    before = _active_row(tournament.id, users[3])

    moved = participant_service._attach_member_flush(
        tournament, team_a, users[3].id, now=datetime.now(UTC)
    )
    db.session.commit()

    assert moved.id == before.id
    assert moved.team_id == team_a.id
    assert moved.substitute_player is False
    assert _active_row(tournament.id, users[3]).id == before.id
    assert _team_user_ids(team_a.id) == {
        users[0].id,
        users[1].id,
        users[3].id,
    }
    assert _team_user_ids(team_b.id) == {users[2].id, users[4].id}
    assert team_service.get_team(team_b.id).captain_user_id == users[2].id


def test_attach_hands_the_captaincy_of_the_previous_team_over(party, users):
    tournament, (team_a, team_b) = _team_tournament(
        party, [users[:2], users[2:5]]
    )

    participant_service._attach_member_flush(
        tournament, team_a, users[2].id, now=datetime.now(UTC)
    )
    db.session.commit()

    assert _team_user_ids(team_b.id) == {users[3].id, users[4].id}
    assert team_service.get_team(team_b.id).captain_user_id == users[3].id
    assert team_service.get_team(team_a.id).captain_user_id == users[0].id


def test_attach_leaves_an_emptied_team_alone(party, users, monkeypatch):
    tournament, (team_a, team_b) = _team_tournament(
        party, [users[:2], users[2:3]]
    )

    def _no_defwin(*args, **kwargs):
        raise AssertionError('a defwin ran')

    monkeypatch.setattr(
        tournament_match_service, 'handle_defwin_for_removed_team', _no_defwin
    )
    monkeypatch.setattr(
        tournament_match_service,
        'handle_defwin_for_removed_participant',
        _no_defwin,
    )

    participant_service._attach_member_flush(
        tournament, team_a, users[2].id, now=datetime.now(UTC)
    )
    db.session.commit()

    emptied = tournament_repository.find_team(team_b.id)
    assert emptied is not None
    assert emptied.removed_at is None
    assert emptied.captain_user_id == users[2].id
    assert _team_user_ids(team_b.id) == set()
    assert users[2].id in _team_user_ids(team_a.id)


@pytest.mark.parametrize('previously_removed', [False, True])
def test_attach_creates_or_reactivates_a_row_on_the_team(
    party, users, previously_removed
):
    tournament, (team_a,) = _team_tournament(party, [users[:2]])
    removed_id = None
    if previously_removed:
        added = participant_service.admin_add_participant(
            tournament.id, users[6].id, team_id=team_a.id
        )
        assert added.is_ok(), added.unwrap_err()
        removed_id = _soft_remove(tournament.id, users[6]).id
        assert _active_row(tournament.id, users[6]) is None

    now = datetime.now(UTC) + timedelta(minutes=5)

    attached = participant_service._attach_member_flush(
        tournament, team_a, users[6].id, now=now
    )
    db.session.commit()

    assert attached.team_id == team_a.id
    assert attached.substitute_player is False
    assert attached.removed_at is None
    assert attached.created_at == now
    if previously_removed:
        assert attached.id == removed_id
    row = _active_row(tournament.id, users[6])
    assert row.id == attached.id
    assert row.team_id == team_a.id
    assert row.created_at == now.replace(tzinfo=None)
    assert users[6].id in _team_user_ids(team_a.id)


# -------------------------------------------------------------------- #
# _soft_remove_member_flush, _reactivate_member_flush
# -------------------------------------------------------------------- #


def test_soft_remove_sets_removed_at_without_defwin_or_forfeit(
    party, users, monkeypatch
):
    tournament, (team_a, team_b) = _team_tournament(
        party, [users[:2], users[2:3]]
    )

    def _no_defwin(*args, **kwargs):
        raise AssertionError('a defwin ran')

    monkeypatch.setattr(
        tournament_match_service, 'handle_defwin_for_removed_team', _no_defwin
    )
    monkeypatch.setattr(
        tournament_match_service,
        'handle_defwin_for_removed_participant',
        _no_defwin,
    )
    now = datetime.now(UTC)

    _soft_remove(tournament.id, users[1], now=now)
    _soft_remove(tournament.id, users[2], now=now)

    assert _active_row(tournament.id, users[1]) is None
    removed = _removed_row(tournament.id, users[1])
    assert removed.removed_at == now
    assert removed.team_id == team_a.id
    assert _team_user_ids(team_a.id) == {users[0].id}
    emptied = tournament_repository.find_team(team_b.id)
    assert emptied.removed_at is None
    assert _removed_row(tournament.id, users[2]).team_id == team_b.id


def test_reactivate_restores_a_removed_row_into_a_team(party, users):
    tournament, (team_a, team_b) = _team_tournament(
        party, [users[:2], users[2:4]]
    )
    removed = _soft_remove(tournament.id, users[1])
    later = datetime.now(UTC) + timedelta(minutes=5)

    restored = participant_service._reactivate_member_flush(
        removed, team_b.id, now=later, coin_cost_bound=3
    )
    db.session.commit()

    assert restored.id == removed.id
    assert restored.team_id == team_b.id
    assert restored.removed_at is None
    assert restored.substitute_player is False
    row = _active_row(tournament.id, users[1])
    assert row.id == removed.id
    assert row.team_id == team_b.id
    assert row.created_at == later.replace(tzinfo=None)
    assert row.coin_cost_bound == restored.coin_cost_bound == 3
    assert _team_user_ids(team_a.id) == {users[0].id}
    assert _team_user_ids(team_b.id) == {
        users[2].id,
        users[3].id,
        users[1].id,
    }


def test_helpers_flush_without_committing(party, users):
    tournament, (team_a, team_b) = _team_tournament(
        party, [users[:2], users[2:4]]
    )
    now = datetime.now(UTC)

    participant_service._attach_member_flush(
        tournament, team_a, users[3].id, now=now
    )
    participant_service._soft_remove_member_flush(
        _active_row(tournament.id, users[1]), now=now
    )
    db.session.rollback()

    assert _team_user_ids(team_a.id) == {users[0].id, users[1].id}
    assert _team_user_ids(team_b.id) == {users[2].id, users[3].id}
    assert _removed_row(tournament.id, users[1]) is None


# -------------------------------------------------------------------- #
# _refuse_if_substituted_out
# -------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ('caller', 'status'),
    [
        ('join', TournamentStatus.REGISTRATION_OPEN),
        ('create', TournamentStatus.REGISTRATION_OPEN),
        ('add', TournamentStatus.REGISTRATION_OPEN),
        ('replace', TournamentStatus.ONGOING),
    ],
)
def test_a_held_original_cannot_join_or_be_added(party, users, caller, status):
    tournament, (team_a, team_b) = _team_tournament(
        party,
        [users[:2], users[2:4]],
        status=TournamentStatus.REGISTRATION_OPEN,
    )
    held = _hold_original(
        tournament, team_a, users[1], users[5], status=SubstitutionStatus.ACTIVE
    )
    _set_status(tournament.id, status)

    if caller == 'join':
        result = team_service.join_team_by_user(team_b.id, users[1].id)
    elif caller == 'create':
        result = team_service.create_team(
            tournament.id,
            f'Team {generate_uuid7()}',
            users[1].id,
            by_player=True,
        )
    elif caller == 'add':
        result = participant_service.admin_add_participant(
            tournament.id, users[1].id
        )
    else:
        result = participant_service.admin_add_participant(
            tournament.id, users[1].id, team_id=team_b.id
        )

    assert result.is_err()
    assert result.unwrap_err() == participant_service.SUBSTITUTED_OUT_ERROR
    assert _active_row(tournament.id, users[1]) is None
    row = _removed_row(tournament.id, users[1])
    assert row.id == held.id
    assert row.team_id == team_a.id


@pytest.mark.parametrize(
    'state', ['no_row', 'removed', 'requested', 'returned']
)
def test_a_user_without_an_active_substitution_is_not_refused(
    party, users, state
):
    tournament, (team_a, team_b) = _team_tournament(
        party,
        [users[:2], users[2:4]],
        status=TournamentStatus.REGISTRATION_OPEN,
    )
    outgoing = users[1]
    if state == 'no_row':
        outgoing = users[6]
    elif state == 'removed':
        _soft_remove(tournament.id, outgoing)
    else:
        _hold_original(
            tournament,
            team_a,
            outgoing,
            users[5],
            status=SubstitutionStatus[state.upper()],
        )

    guard = participant_service._refuse_if_substituted_out(
        tournament.id, outgoing.id
    )
    result = participant_service.admin_add_participant(
        tournament.id, outgoing.id
    )

    assert guard.is_ok(), guard.unwrap_err()
    assert result.is_ok(), result.unwrap_err()
    assert _active_row(tournament.id, outgoing) is not None
