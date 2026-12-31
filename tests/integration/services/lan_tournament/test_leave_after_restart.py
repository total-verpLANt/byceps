"""
tests.integration.services.lan_tournament.test_leave_after_restart
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Leave a tournament or lose a team before the start, also after a restart.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

from datetime import datetime, UTC

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_participant_service as participants,
    tournament_repository,
    tournament_restart_service,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
    tournament_substitute_repository,
    tournament_team_service as teams,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.score_submission import (
    ScoreSubmission,
    ScoreSubmissionID,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus as S,
)
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_substitute_service import (
    _activated,
    _ok,
    _purge,
    _row,
    CANDIDATE,
    CAPTAIN_A,
    CAPTAIN_B,
    enqueue,  # noqa: F401
    MEMBER_B,
    TEAMLESS,
    TICKETLESS,
    users,  # noqa: F401
    world,  # noqa: F401
)


LEAVE_REFUSED = (
    'You can only leave before the tournament starts. '
    'Contact an admin to be removed.'
)


@pytest.fixture
def build(party, users):
    """Build tournaments and remove them afterwards."""
    created = []

    def _build(**kwargs):
        kwargs.setdefault('game_format', GameFormat.ONE_V_ONE)
        kwargs.setdefault(
            'elimination_mode', EliminationMode.SINGLE_ELIMINATION
        )
        tournament, _ = _ok(
            tournament_service.create_tournament(
                party.id,
                f'Leave {generate_uuid7()}',
                tournament_status=S.REGISTRATION_OPEN,
                **kwargs,
            )
        )
        created.append(tournament.id)
        return tournament

    yield _build
    for tournament_id in created:
        _purge(tournament_id)


def _add(tournament, user):
    added, _ = _ok(participants.admin_add_participant(tournament.id, user.id))
    return added


def _add_team(tournament, user):
    _add(tournament, user)
    team, _ = _ok(
        teams.create_team(tournament.id, f'T {generate_uuid7()}', user.id)
    )
    return team


def _find(tournament_id, user):
    db.session.rollback()
    return tournament_repository.find_participant_by_user(
        tournament_id, user.id
    )


def _status(tournament, status):
    _ok(
        tournament_service.change_status(
            tournament.id, status, ack_open_matches=True
        )
    )


def _team_count(tournament_id, team_id):
    return db.session.execute(
        text(
            'SELECT count(*) FROM lan_tournament_teams'
            ' WHERE tournament_id = :t AND id = :team'
        ),
        {'t': tournament_id, 'team': team_id},
    ).scalar_one()


def _score_count(team_id):
    return db.session.execute(
        text(
            'SELECT count(*) FROM lan_tournament_score_submissions'
            ' WHERE team_id = :team'
        ),
        {'team': team_id},
    ).scalar_one()


def _live_substitutions(tournament_id):
    return db.session.execute(
        text(
            'SELECT count(*) FROM lan_tournament_substitutions'
            ' WHERE tournament_id = :t'
            " AND status IN ('REQUESTED', 'ACCEPTED', 'ACTIVE')"
        ),
        {'t': tournament_id},
    ).scalar_one()


def _restart(w):
    _ok(
        tournament_restart_service.create_team_with_restart(
            w.tournament.id,
            f'Late {generate_uuid7()}',
            w.users[TEAMLESS].id,
            reason='late',
            confirm_restart=True,
            initiator_id=w.users[TICKETLESS].id,
        )
    )


def _removed_member(w):
    _ok(
        participants.admin_remove_participant(
            w.tournament.id,
            _row(w, MEMBER_B).id,
            initiator=w.users[TICKETLESS],
        )
    )
    return [CAPTAIN_B]


def _substituted_captain(w):
    _activated(w, CAPTAIN_B, CANDIDATE, requester=CAPTAIN_B)
    return [MEMBER_B, CANDIDATE]


def _leave_team(w, user_index):
    return teams.leave_team(_find(w.tournament.id, w.users[user_index]).id)


def _leave_tournament(w, user_index):
    row = _find(w.tournament.id, w.users[user_index])
    return participants.leave_tournament(w.tournament.id, row.id)


def _admin_remove(w, user_index):
    row = _find(w.tournament.id, w.users[user_index])
    return participants.admin_remove_participant(
        w.tournament.id, row.id, initiator=w.users[TICKETLESS]
    )


@pytest.mark.parametrize(
    'leave', [_leave_team, _leave_tournament, _admin_remove]
)
@pytest.mark.parametrize('history', [_removed_member, _substituted_captain])
def test_last_member_goes_after_restart(world, history, leave):
    w = world()
    remaining = history(w)
    _restart(w)
    team = tournament_repository.get_team(w.team_b.id)
    # The captain goes last.
    remaining.sort(key=lambda i: w.users[i].id == team.captain_user_id)

    for user_index in remaining:
        _ok(leave(w, user_index))

    for user_index in remaining:
        assert _find(w.tournament.id, w.users[user_index]) is None
    assert _team_count(w.tournament.id, w.team_b.id) == 0
    assert (
        tournament_substitute_repository.get_active_outgoing_participant_ids(
            [w.tournament.id]
        )
        == set()
    )


def test_remove_team_member_empties_team_after_restart(world):
    w = world()
    _substituted_captain(w)
    _restart(w)
    team = tournament_repository.get_team(w.team_b.id)
    member, candidate = w.users[MEMBER_B], w.users[CANDIDATE]
    captain, other = (
        (member, candidate)
        if team.captain_user_id == member.id
        else (candidate, member)
    )
    _ok(teams.remove_team_member(w.team_b.id, other.id))
    # Old data can name a captain who is not a member.
    tournament_repository.update_team_captain(
        w.team_b.id, w.users[CAPTAIN_A].id
    )

    _ok(teams.remove_team_member(w.team_b.id, captain.id))

    assert _team_count(w.tournament.id, w.team_b.id) == 0
    assert _live_substitutions(w.tournament.id) == 0


def _highscore(build, users, *indexes):
    """Build a running team highscore with one score for every team."""
    tournament = build(
        contestant_type=ContestantType.TEAM,
        max_players_in_team=2,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    scored = [_add_team(tournament, users[i]) for i in indexes]
    _status(tournament, S.REGISTRATION_CLOSED)
    _status(tournament, S.ONGOING)
    for score, team in enumerate(scored, start=1):
        _ok(
            tournament_score_service.submit_score(
                tournament.id, score, team_id=team.id
            )
        )
    return tournament, scored


def _restarted_highscore(build, users, *indexes):
    """Build a restarted highscore with scores from before the restart.

    A restart deletes the scores. Older restarts kept them, so they are
    stored again.
    """
    tournament, scored = _highscore(build, users, *indexes)
    _ok(
        tournament_restart_service.create_team_with_restart(
            tournament.id,
            f'Late {generate_uuid7()}',
            users[TEAMLESS].id,
            reason='late',
            confirm_restart=True,
            initiator_id=users[TICKETLESS].id,
        )
    )
    for score, team in enumerate(scored, start=1):
        assert _score_count(team.id) == 0
        tournament_repository.create_score_submission(
            ScoreSubmission(
                id=ScoreSubmissionID(generate_uuid7()),
                tournament_id=tournament.id,
                participant_id=None,
                team_id=team.id,
                score=score,
                submitted_at=datetime.now(UTC).replace(tzinfo=None),
                submitted_by=None,
                is_official=True,
                note=None,
            )
        )
    return tournament, scored


def _purge_ticketless(tournament, team, user, party_id):
    return participants.remove_participants_without_tickets(
        tournament.id, party_id
    )


def _delete_team(tournament, team, user, party_id):
    return teams.delete_team(team.id)


def _highscore_leave_team(tournament, team, user, party_id):
    return teams.leave_team(_find(tournament.id, user).id)


def _highscore_leave_tournament(tournament, team, user, party_id):
    return participants.leave_tournament(
        tournament.id, _find(tournament.id, user).id
    )


def _highscore_admin_remove(tournament, team, user, party_id):
    return participants.admin_remove_participant(
        tournament.id, _find(tournament.id, user).id
    )


@pytest.mark.parametrize(
    'remove',
    [
        _highscore_leave_team,
        _highscore_leave_tournament,
        _highscore_admin_remove,
        _purge_ticketless,
        _delete_team,
    ],
)
def test_team_with_scores_goes_after_restart(build, users, party, remove):
    # The last user has no ticket, so the purge removes them.
    tournament, (kept, gone) = _restarted_highscore(
        build, users, CAPTAIN_A, TICKETLESS
    )

    _ok(remove(tournament, gone, users[TICKETLESS], party.id))

    assert _team_count(tournament.id, gone.id) == 0
    assert _score_count(gone.id) == 0
    assert _score_count(kept.id) == 1


@pytest.mark.parametrize('status', [S.ONGOING, S.COMPLETED])
def test_delete_team_keeps_scores_of_started_tournament(build, users, status):
    tournament, (team, _) = _highscore(build, users, CAPTAIN_A, CAPTAIN_B)
    if status is S.COMPLETED:
        _status(tournament, status)

    result = teams.delete_team(team.id)

    assert result.unwrap_err() == teams.TEAM_DELETE_STARTED_ERROR
    assert _team_count(tournament.id, team.id) == 1
    assert _score_count(team.id) == 1


def test_max_players_does_not_limit_waiting_teams(build, users):
    tournament = build(
        contestant_type=ContestantType.TEAM,
        max_players_in_team=1,
        max_teams=2,
        max_players=2,
        details=TournamentDetails(waitlist_enabled=True),
    )

    for i in (CAPTAIN_A, CAPTAIN_B, MEMBER_B):
        _ok(
            teams.create_team(
                tournament.id,
                f'T {generate_uuid7()}',
                users[i].id,
                by_player=True,
            )
        )

    assert (
        len(tournament_waitlist_repository.get_waiting_team_ids(tournament.id))
        == 1
    )


def test_admin_adds_to_team_tournament_above_max_players(build, users):
    tournament = build(
        contestant_type=ContestantType.TEAM,
        max_players_in_team=2,
        max_players=1,
    )
    _add(tournament, users[CAPTAIN_A])

    _add(tournament, users[CAPTAIN_B])


def _close_with_matches(tournament, admin):
    _status(tournament, S.REGISTRATION_CLOSED)
    board = _ok(
        tournament_seeding_service.get_board(
            tournament.id, initiator_id=admin.id
        )
    )
    _ok(
        tournament_seeding_service.generate_from_seeding(
            tournament.id,
            expected_version=board.version,
            initiator_id=admin.id,
        )
    )
    assert tournament_repository.get_matches_for_tournament(tournament.id)


@pytest.mark.parametrize('generated', [False, True])
def test_leave_solo_after_closing(build, users, generated):
    tournament = build(
        max_players=3, details=TournamentDetails(waitlist_enabled=True)
    )
    for i in range(3):
        _add(tournament, users[i])
    _ok(tournament_waitlist_service.join_waitlist(tournament.id, users[3].id))
    if generated:
        _close_with_matches(tournament, users[TICKETLESS])
    else:
        _status(tournament, S.REGISTRATION_CLOSED)
    row = _find(tournament.id, users[0])

    _ok(participants.leave_tournament(tournament.id, row.id))

    assert _find(tournament.id, users[0]) is None
    assert _find(tournament.id, users[3]) is not None


@pytest.mark.parametrize('leave', ['leave_team', 'leave_tournament'])
@pytest.mark.parametrize('generated', [False, True])
def test_leave_team_tournament_after_closing(build, users, leave, generated):
    tournament = build(
        contestant_type=ContestantType.TEAM,
        max_players_in_team=2,
        max_teams=3,
        details=TournamentDetails(waitlist_enabled=True),
    )
    created = [_add_team(tournament, users[i]) for i in range(3)]
    waiting, _ = _ok(
        teams.create_team(
            tournament.id,
            f'T {generate_uuid7()}',
            users[3].id,
            by_player=True,
        )
    )
    if generated:
        _close_with_matches(tournament, users[TICKETLESS])
    else:
        _status(tournament, S.REGISTRATION_CLOSED)
    row = _find(tournament.id, users[0])

    if leave == 'leave_team':
        _ok(teams.leave_team(row.id))
    else:
        _ok(participants.leave_tournament(tournament.id, row.id))

    assert _find(tournament.id, users[0]) is None
    assert _team_count(tournament.id, created[0].id) == 0
    assert (
        tournament_waitlist_repository.find_open_entry_by_team(waiting.id)
        is None
    )


@pytest.mark.parametrize('status', [S.ONGOING, S.PAUSED, S.COMPLETED])
def test_leave_refused_after_the_start(build, users, status):
    tournament = build(max_players=4)
    _add(tournament, users[0])
    _add(tournament, users[1])
    _close_with_matches(tournament, users[TICKETLESS])
    _status(tournament, S.ONGOING)
    if status is not S.ONGOING:
        _status(tournament, status)
    row = _find(tournament.id, users[0])

    result = participants.leave_tournament(tournament.id, row.id)

    assert result.unwrap_err() == LEAVE_REFUSED
    assert _find(tournament.id, users[0]) is not None
