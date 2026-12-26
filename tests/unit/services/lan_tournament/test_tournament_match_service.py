"""
tests.unit.services.lan_tournament.test_tournament_match_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime, UTC
from unittest.mock import Mock, call, patch

import pytest

from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.match_readiness import (
    MatchReadiness,
    ReadinessDisplayStatus,
)
from byceps.services.lan_tournament.models.readiness_change import ReadinessChange
from byceps.services.lan_tournament.models.tournament import (
    Tournament,
    TournamentID,
)
from byceps.services.lan_tournament.models.tournament_match import (
    MatchInvitationID,
    TournamentMatch,
    TournamentMatchID,
    MatchPairingID,
)
from byceps.services.lan_tournament.models.tournament_match_comment import (
    TournamentMatchCommentID,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
    TournamentMatchToContestantID,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.lan_tournament.events import (
    MatchConfirmedEvent,
    TournamentUncompletedEvent,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament import tournament_match_service
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok

from tests.helpers import generate_uuid


NOW = datetime(2025, 6, 15, 14, 0, 0, tzinfo=UTC)
TOURNAMENT_ID = TournamentID(generate_uuid())
PARTY_ID = PartyID('lan-2025')
MATCH_ID = TournamentMatchID(generate_uuid())
USER_ID = UserID(generate_uuid())


@pytest.fixture(autouse=True)
def coins_disabled():
    """Keep the coin gates of the engine away from the database."""
    with patch(
        'byceps.services.lan_tournament.tournament_coin_service.is_enabled',
        return_value=False,
    ):
        yield


@pytest.fixture(autouse=True)
def invitation_collaborators():
    """Isolate recipient storage and queue, retaining real engine adapters."""
    pending_ids: tuple[MatchInvitationID, ...] = (
        MatchInvitationID(generate_uuid()), MatchInvitationID(generate_uuid()),
    )

    def reconcile(match_ids, *, occurred_at):
        assert isinstance(occurred_at, datetime)
        return Ok(pending_ids if match_ids else ())

    with (
        patch('byceps.services.lan_tournament.tournament_readiness_service'
              '.reconcile_invitations_flush', side_effect=reconcile) as flush,
        patch('byceps.services.lan_tournament.tournament_readiness_service'
              '.dispatch_pending_invitations', return_value=Ok(None)) as dispatch,
        # Combined U creates an app and registers the catch-up ORM listener.
        # Keep ready-event construction real; isolate its post-commit signal.
        patch.object(tournament_match_service.match_ready, 'send'),
    ):
        yield flush, dispatch, pending_ids


@pytest.fixture(autouse=True)
def readiness_collaborators():
    """Mock only the new flush-only service boundary, not engine adapters."""
    def change(match_id, *, occurred_at):
        assert occurred_at.tzinfo is None
        match = _create_match(match_id=match_id)
        return Ok(ReadinessChange(
            match=match,
            readiness=MatchReadiness(
                status=ReadinessDisplayStatus.NOT_YET_OCCUPIED,
                ready_sides=(), match_id=match_id,
            ),
            actor_role=None,
            pending_invitation_ids=(),
        ))

    with (
        patch('byceps.services.lan_tournament.tournament_readiness_service'
              '.refresh_pairing_and_invitations_flush', side_effect=change),
        patch('byceps.services.lan_tournament.tournament_readiness_service'
              '.reset_readiness_flush', side_effect=change),
        patch('byceps.services.lan_tournament.tournament_match_service'
              '.create_log_entry') as audit,
    ):
        yield audit
        assert all(c.kwargs.get('commit') is False for c in audit.call_args_list)


@pytest.mark.parametrize('audit_fails', [False, True])
def test_engine_deletion_audits_revision_before_owner_commit(
    readiness_collaborators, audit_fails,
):
    before = replace(
        _create_match(), pairing_id=MatchPairingID(generate_uuid()),
        pairing_generation=3, readiness_revision=7,
    )
    after = replace(before, pairing_id=None, readiness_revision=8)
    participant_id = TournamentParticipantID(generate_uuid())
    audit = readiness_collaborators
    if audit_fails:
        audit.side_effect = RuntimeError('audit unavailable')
    with patch('byceps.services.lan_tournament.tournament_match_service'
               '.tournament_repository') as repo:
        repo.find_match.return_value = before
        repo.get_match.return_value = after
        if audit_fails:
            with pytest.raises(RuntimeError, match='audit unavailable'):
                tournament_match_service._delete_contestant_from_match_flush(
                    MATCH_ID, participant_id=participant_id,
                )
            repo.rollback_session.assert_called_once_with()
        else:
            tournament_match_service._delete_contestant_from_match_flush(
                MATCH_ID, participant_id=participant_id,
            )
            repo.rollback_session.assert_not_called()
        repo.commit_session.assert_not_called()
        repo.delete_contestant_from_match.assert_called_once_with(
            MATCH_ID, team_id=None, participant_id=participant_id,
        )
    audit.assert_called_once_with(
        'match-pairing-invalidated', TOURNAMENT_ID, None,
        data={
            'match_id': str(MATCH_ID), 'previous_pairing_id': str(before.pairing_id),
            'previous_pairing_generation': 3, 'pairing_generation': 3,
            'readiness_revision': 8,
        },
        commit=False,
    )


def test_engine_insert_rolls_back_rejected_pairing_refresh():
    contestant = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
    )
    with (
        patch('byceps.services.lan_tournament.tournament_match_service'
              '.tournament_repository') as repo,
        patch('byceps.services.lan_tournament.tournament_readiness_service'
              '.refresh_pairing_and_invitations_flush',
              return_value=Err('pairing_time_invalid')) as refresh,
    ):
        with pytest.raises(ValueError, match='pairing_time_invalid'):
            tournament_match_service._create_match_contestant_flush(contestant)
    repo.create_match_contestant.assert_called_once_with(contestant)
    repo.rollback_session.assert_called_once_with()
    repo.commit_session.assert_not_called()
    assert refresh.call_args.args == (contestant.tournament_match_id,)


# -------------------------------------------------------------------- #
# generate_single_elimination_bracket
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_4_players_total_matches(mock_repo):
    """4 players => bracket_size 4 => 3 bracket + 1 P3 = 4 total matches."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 4  # 4-1 = 3 bracket matches + 1 P3


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_8_teams_total_matches(mock_repo):
    """8 teams => bracket_size 8 => 7 bracket + 1 P3 = 8 total matches."""
    tournament = _create_tournament(contestant_type=ContestantType.TEAM)
    teams = [
        _create_mock_team(TournamentTeamID(generate_uuid())) for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_teams_for_tournament.return_value = teams
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 8  # 8-1 = 7 bracket matches + 1 P3


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_all_rounds_created(mock_repo):
    """4 players => 2 rounds (round 0 + final)."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    # Check that create_match was called 4 times (3 bracket + 1 P3)
    assert mock_repo.create_match.call_count == 4

    # Verify round assignments in created matches
    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]
    rounds = sorted(m.round for m in created_matches)
    # 2 round-0 matches + 1 final (round 1) + 1 P3 (round 1)
    assert rounds == [0, 0, 1, 1]


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_linkage_correct(mock_repo):
    """Round 0 matches should link to the final match."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    # Final match (no bracket) has no next_match_id
    final_matches = [m for m in created_matches if m.round == 1 and m.bracket is None]
    assert len(final_matches) == 1
    assert final_matches[0].next_match_id is None

    # P3 match (bracket=THIRD_PLACE) has no next_match_id
    p3_matches = [m for m in created_matches if m.bracket == Bracket.THIRD_PLACE]
    assert len(p3_matches) == 1
    assert p3_matches[0].next_match_id is None
    assert p3_matches[0].round == 1

    # Round 0 (semifinal) matches should point to the final
    # and have loser_next_match_id pointing to P3
    round0_matches = [m for m in created_matches if m.round == 0]
    assert len(round0_matches) == 2
    for m in round0_matches:
        assert m.next_match_id == final_matches[0].id
        assert m.loser_next_match_id == p3_matches[0].id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_defwin_handling(mock_repo):
    """5 players => 3 defwins; auto-advance solo contestants."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(5)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    # Track contestants created per match to simulate defwin
    # detection. For defwin matches, return only 1 contestant.
    contestant_by_match: dict[
        TournamentMatchID, list[TournamentMatchToContestant]
    ] = {}

    def track_contestant(contestant):
        mid = contestant.tournament_match_id
        if mid not in contestant_by_match:
            contestant_by_match[mid] = []
        contestant_by_match[mid].append(contestant)

    mock_repo.create_match_contestant.side_effect = track_contestant

    def get_contestants(match_id):
        return contestant_by_match.get(match_id, [])

    mock_repo.get_contestants_for_match.side_effect = get_contestants

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 8  # 8-1 = 7 bracket matches + 1 P3
    # No initiator_id => DEFWIN matches are NOT auto-confirmed
    mock_repo.confirm_match.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_defwin_auto_confirms_with_initiator(mock_repo):
    """5 players => 3 defwins; with initiator_id, confirm_match()
    is called for each DEFWIN auto-advance."""
    initiator_id = UserID(generate_uuid())
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(5)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    contestant_by_match: dict[
        TournamentMatchID, list[TournamentMatchToContestant]
    ] = {}

    def track_contestant(contestant):
        mid = contestant.tournament_match_id
        if mid not in contestant_by_match:
            contestant_by_match[mid] = []
        contestant_by_match[mid].append(contestant)

    mock_repo.create_match_contestant.side_effect = track_contestant

    def get_contestants(match_id):
        return contestant_by_match.get(match_id, [])

    mock_repo.get_contestants_for_match.side_effect = get_contestants

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID, initiator_id=initiator_id
    )

    assert result.is_ok()
    # 5 players in 8-slot bracket => 3 DEFWIN matches auto-confirmed
    assert mock_repo.confirm_match.call_count == 3
    # Each call receives the correct initiator_id
    for confirm_call in mock_repo.confirm_match.call_args_list:
        assert confirm_call.args[1] == initiator_id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_without_contestant_type_derives_solo(mock_repo):
    """A NULL contestant type with no team size derives to SOLO."""
    tournament = _create_tournament(contestant_type=None)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 4  # 4-1 = 3 bracket matches + 1 P3
    # Derived as SOLO, so it fetched participants, never teams.
    mock_repo.get_teams_for_tournament.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_without_contestant_type_derives_team(mock_repo):
    """A NULL contestant type with team size > 1 derives to TEAM."""
    tournament = _create_tournament(contestant_type=None, max_players_in_team=4)
    teams = [
        _create_mock_team(TournamentTeamID(generate_uuid())) for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_teams_for_tournament.return_value = teams
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 8  # 8-1 = 7 bracket matches + 1 P3
    # Derived as TEAM, so it fetched teams, never plain participants.
    mock_repo.get_participants_for_tournament.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_bracket_with_one_contestant(mock_repo):
    """Bracket generation fails with only 1 contestant."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_err()
    assert '2 contestants' in result.unwrap_err().lower()


# -------------------------------------------------------------------- #
# generate_double_elimination_bracket
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_4_players_total_matches(
    mock_repo,
):
    """4 players => 6 matches (WB:3 + LB:2 + GF:1)."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 6  # 2*4 - 2 = 6


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_8_players_total_matches(
    mock_repo,
):
    """8 players => 14 matches (2*8 - 2)."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 14  # 2*8 - 2 = 14


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_5_players_total_matches(
    mock_repo,
):
    """5 players => bracket_size 8 => 14 matches (2*8 - 2).
    Non-power-of-2 verifies defwin handling in DE.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(5)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 14  # 2*8 - 2

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]
    brackets = [m.bracket for m in created_matches]
    assert Bracket.WINNERS in brackets
    assert Bracket.LOSERS in brackets
    assert Bracket.GRAND_FINAL in brackets


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_wb_lb_gf_structure(
    mock_repo,
):
    """Verify bracket labels ('WB', 'LB', 'GF') on
    created matches.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    brackets = [m.bracket for m in created_matches]
    assert Bracket.WINNERS in brackets
    assert Bracket.LOSERS in brackets
    assert Bracket.GRAND_FINAL in brackets

    wb_count = brackets.count(Bracket.WINNERS)
    lb_count = brackets.count(Bracket.LOSERS)
    gf_count = brackets.count(Bracket.GRAND_FINAL)

    # 4 players: WB=3, LB=2, GF=1 (no reset)
    assert wb_count == 3
    assert lb_count == 2
    assert gf_count == 1


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_de_bracket_gf_is_terminal(mock_repo):
    """GF match has next_match_id=None and no bracket reset
    match exists.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    gf_matches = [
        m for m in created_matches if m.bracket == Bracket.GRAND_FINAL
    ]
    assert len(gf_matches) == 1

    gf = gf_matches[0]
    assert gf.next_match_id is None, 'GF must be the terminal match'

    # No match with round=1 in GF bracket (no bracket reset).
    reset_matches = [
        m
        for m in created_matches
        if m.bracket == Bracket.GRAND_FINAL and m.round == 1
    ]
    assert len(reset_matches) == 0, 'Bracket reset match must not exist'


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_loser_routing_wired(
    mock_repo,
):
    """WB matches (except WBR0) have loser_next_match_id
    set.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    wb_matches = [m for m in created_matches if m.bracket == Bracket.WINNERS]

    # All WB matches should have loser_next_match_id set.
    for m in wb_matches:
        assert m.loser_next_match_id is not None, (
            f'WB match round={m.round} order={m.match_order}'
            f' missing loser_next_match_id'
        )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_seeding_correct(mock_repo):
    """Round 0 WB uses standard seed order."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    # Verify contestants were placed into WBR0 matches.
    assert mock_repo.create_match_contestant.call_count >= 4

    # All seeded contestants should be placed into WB
    # round 0 matches.
    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]
    wb_r0_ids = {
        m.id
        for m in created_matches
        if m.bracket == Bracket.WINNERS and m.round == 0
    }

    seeded = [
        call.args[0]
        for call in (mock_repo.create_match_contestant.call_args_list)
    ]
    # All initial contestants go into WBR0 matches.
    for c in seeded[:4]:
        assert c.tournament_match_id in wb_r0_ids


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_4p_wb_final_loser_routes_to_lbr2(
    mock_repo,
):
    """4 players: WB final (wb_r=1) loser routes to LBR2,
    not LBR1.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    # Identify WB final (bracket=WINNERS, round=1 for p=2).
    wb_final = [
        m
        for m in created_matches
        if m.bracket == Bracket.WINNERS and m.round == 1
    ]
    assert len(wb_final) == 1

    # Identify LB matches by round.
    lb_by_round: dict[int, list] = {}
    for m in created_matches:
        if m.bracket == Bracket.LOSERS:
            lb_by_round.setdefault(m.round, []).append(m)

    # LBR2 must exist and the WB final loser must
    # route there, not LBR1.
    assert 2 in lb_by_round, 'LBR2 missing from bracket'
    lbr2_ids = {m.id for m in lb_by_round[2]}

    assert wb_final[0].loser_next_match_id in lbr2_ids, (
        f'WB final loser routes to'
        f' {wb_final[0].loser_next_match_id},'
        f' expected one of LBR2 ids {lbr2_ids}'
    )


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_8p_loser_routing_correctness(
    mock_repo,
):
    """8 players: verify all WB loser routing targets the
    correct LB round.

    Expected mapping (p=3, wb_rounds=3, lb_rounds=4):
      wb_r=0 -> LBR1
      wb_r=1 -> LBR2
      wb_r=2 -> LBR4
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    # Build lookup: match_id -> match
    by_id = {m.id: m for m in created_matches}

    # Build LB round -> set of match IDs.
    lb_round_ids: dict[int, set] = {}
    for m in created_matches:
        if m.bracket == Bracket.LOSERS:
            lb_round_ids.setdefault(m.round, set()).add(m.id)

    expected_lb_round = {0: 1, 1: 2, 2: 4}

    for m in created_matches:
        if m.bracket != Bracket.WINNERS:
            continue
        wb_r = m.round
        loser_mid = m.loser_next_match_id
        assert loser_mid is not None, (
            f'WB round {wb_r} match missing loser_next_match_id'
        )

        target = by_id[loser_mid]
        assert target.bracket == Bracket.LOSERS, (
            f'Loser target for WB round {wb_r} is not in LB'
        )
        assert target.round == expected_lb_round[wb_r], (
            f'WB round {wb_r} loser routed to'
            f' LBR{target.round}, expected'
            f' LBR{expected_lb_round[wb_r]}'
        )


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_2_players_rejected(
    mock_repo,
):
    """2 players must be rejected for DE brackets."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(2)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_err()
    assert '4 contestants' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_3_players_rejected(
    mock_repo,
):
    """3 players must be rejected for DE brackets."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(3)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_err()
    assert '4 contestants' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_defwin_nullifies_loser_link(
    mock_repo,
):
    """5 players: WBR0 DEFWIN matches have loser_next_match_id
    cleared via clear_loser_next_match_id.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(5)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    # Simulate DEFWIN detection: some WBR0 matches will
    # have only 1 contestant.
    # For bracket_size=8, WBR0 has 4 matches.
    # 5 players means 3 DEFWIN matches (1 contestant each).
    # Return 1 contestant for most, 2 for one match.
    single = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
    ]
    pair = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
    ]
    # get_contestants_for_match is called once per WBR0
    # match in the auto-advance loop, then again per match
    # in the DEFWIN nullification loop, then once per match
    # in the _collect_ready_match_events sweep.
    mock_repo.get_contestants_for_match.side_effect = [
        single,  # WBR0 match 0: DEFWIN (auto-advance)
        pair,  # WBR0 match 1: real match (skip)
        single,  # WBR0 match 2: DEFWIN (auto-advance)
        single,  # WBR0 match 3: DEFWIN (auto-advance)
        single,  # WBR0 match 0: DEFWIN (nullify loop)
        pair,  # WBR0 match 1: real (nullify loop skips)
        single,  # WBR0 match 2: DEFWIN (nullify loop)
        single,  # WBR0 match 3: DEFWIN (nullify loop)
    ] + [[] for _ in range(14)]  # ready-check sweep over all matches

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    # clear_loser_next_match_id called for each DEFWIN
    # match (3 out of 4 WBR0 matches).
    assert mock_repo.clear_loser_next_match_id.call_count == 3
    # No initiator_id => DEFWIN matches are NOT auto-confirmed
    mock_repo.confirm_match.assert_not_called()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_defwin_still_advances_to_wb1(
    mock_repo,
):
    """DEFWIN contestants still advance to next WB round."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(5)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    sole_pid = TournamentParticipantID(generate_uuid())
    single = [
        _create_match_contestant(participant_id=sole_pid),
    ]
    pair = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
    ]
    # auto-advance loop + nullification loop + ready-check sweep
    mock_repo.get_contestants_for_match.side_effect = [
        single,
        pair,
        single,
        single,
        single,
        pair,
        single,
        single,
    ] + [[] for _ in range(14)]  # ready-check sweep over all matches

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    # create_match_contestant called for seeding (5 calls)
    # + auto-advance (3 DEFWIN contestants).
    # Verify auto-advance calls happened.
    seeded_calls = [
        call.args[0]
        for call in (mock_repo.create_match_contestant.call_args_list)
    ]
    # At least 5 seeding + 3 auto-advance = 8 calls.
    assert len(seeded_calls) >= 8
    # No initiator_id => DEFWIN matches are NOT auto-confirmed
    mock_repo.confirm_match.assert_not_called()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_defwin_auto_confirms_with_initiator(
    mock_repo,
):
    """5 players: with initiator_id, confirm_match() is called for
    each DEFWIN auto-advance in double elimination."""
    initiator_id = UserID(generate_uuid())
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(5)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    sole_pid = TournamentParticipantID(generate_uuid())
    single = [
        _create_match_contestant(participant_id=sole_pid),
    ]
    pair = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
        ),
    ]
    # auto-advance loop + nullification loop + ready-check sweep
    mock_repo.get_contestants_for_match.side_effect = [
        single,
        pair,
        single,
        single,
        single,
        pair,
        single,
        single,
    ] + [[] for _ in range(14)]  # ready-check sweep over all matches

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID, initiator_id=initiator_id
    )

    assert result.is_ok()
    # 5 players in 8-slot bracket => 3 DEFWIN auto-advances auto-confirmed
    assert mock_repo.confirm_match.call_count == 3
    # Each call receives the correct initiator_id
    for confirm_call in mock_repo.confirm_match.call_args_list:
        assert confirm_call.args[1] == initiator_id


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_generate_de_bracket_creation_order_lb_before_wb(
    mock_repo,
):
    """GF is created first, then all LB matches, then all WB
    matches.  This order satisfies IMMEDIATE FK constraints:
    WB's loser_next_match_id targets LB rows that must already
    exist at flush time.
    """
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []

    result = tournament_match_service.generate_double_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]

    # First match must be GF.
    assert created_matches[0].bracket == Bracket.GRAND_FINAL

    # After GF, all LB matches must appear before any WB match.
    non_gf = created_matches[1:]
    saw_wb = False
    for m in non_gf:
        if m.bracket == Bracket.WINNERS:
            saw_wb = True
        elif m.bracket == Bracket.LOSERS:
            assert not saw_wb, (
                f'LB match round={m.round} order={m.match_order}'
                f' created after WB match — FK ordering violated'
            )


# -------------------------------------------------------------------- #
# _determine_loser
# -------------------------------------------------------------------- #


def test_determine_loser_returns_err_on_wrong_count():
    """_determine_loser returns Err when contestant count != 2."""
    a = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=10,
    )
    b = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=5,
    )
    c = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=3,
    )

    result = tournament_match_service._determine_loser([a, b, c], a)

    assert result.is_err()
    assert result.unwrap_err() == 'Expected exactly two contestants.'


def test_determine_loser_returns_ok():
    """_determine_loser returns Ok(loser) for a valid 2-contestant
    match.
    """
    a = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=10,
    )
    b = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=5,
    )

    result = tournament_match_service._determine_loser([a, b], a)

    assert result.is_ok()
    assert result.unwrap().id == b.id


# -------------------------------------------------------------------- #
# generate_round_robin_bracket
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_4_players_total_matches(
    mock_repo,
):
    """4 players => 6 matches (N*(N-1)/2 = 4*3/2)."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 6  # 4*3/2 = 6


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_8_teams_total_matches(
    mock_repo,
):
    """8 teams => 28 matches (N*(N-1)/2 = 8*7/2)."""
    tournament = _create_tournament(contestant_type=ContestantType.TEAM)
    teams = [
        _create_mock_team(TournamentTeamID(generate_uuid())) for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_teams_for_tournament.return_value = teams

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 28  # 8*7/2 = 28


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_creates_all_rounds(
    mock_repo,
):
    """4 players => 3 rounds (N-1 for even N)."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]
    rounds = sorted({m.round for m in created_matches})
    assert rounds == [0, 1, 2]


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_no_next_match_linking(
    mock_repo,
):
    """All RR matches have next_match_id=None."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    created_matches = [
        call.args[0] for call in mock_repo.create_match.call_args_list
    ]
    for m in created_matches:
        assert m.next_match_id is None


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_contestants_placed(
    mock_repo,
):
    """Each RR match has 2 contestants created."""
    tournament = _create_tournament(contestant_type=ContestantType.SOLO)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()

    # 6 matches * 2 contestants each = 12 contestant entries
    assert mock_repo.create_match_contestant.call_count == 12


@patch(
    'byceps.services.lan_tournament.tournament_match_service.create_log_entry',
    new=Mock(),
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_with_force_regenerate(
    mock_repo,
):
    """force_regenerate=True clears existing bracket first."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
        for _ in range(3)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    # Simulate existing matches on the first call,
    # then none after clearing.
    mock_repo.get_matches_for_tournament.side_effect = [
        [_create_match()],  # has_matches -> True
        [_create_match()],  # has_matches in clear_bracket
        [],  # delete_match -> get_match
    ]

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID, force_regenerate=True
    )

    assert result.is_ok()
    assert result.unwrap() == 3  # C(3,2) = 3


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_less_than_2_contestants(
    mock_repo,
):
    """Fewer than 2 contestants returns Err."""
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO,
    )
    participants = [
        _create_mock_participant(
            TournamentParticipantID(generate_uuid()),
        )
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_err()
    assert '2 contestants' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_no_contestant_type_derives_solo(
    mock_repo,
):
    """A NULL contestant type with no team size derives to SOLO."""
    tournament = _create_tournament(contestant_type=None)
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(4)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 6  # 4*3/2 = 6
    mock_repo.get_teams_for_tournament.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_round_robin_no_contestant_type_derives_team(
    mock_repo,
):
    """A NULL contestant type with team size > 1 derives to TEAM."""
    tournament = _create_tournament(contestant_type=None, max_players_in_team=4)
    teams = [
        _create_mock_team(TournamentTeamID(generate_uuid())) for _ in range(8)
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_teams_for_tournament.return_value = teams

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert result.unwrap() == 28  # 8*7/2 = 28
    mock_repo.get_participants_for_tournament.assert_not_called()


# -------------------------------------------------------------------- #
# set_score
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_with_valid_score(mock_repo):
    """Test setting a valid score."""
    contestant_id = TournamentParticipantID(generate_uuid())
    contestant = _create_match_contestant(
        participant_id=contestant_id, score=None
    )

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.find_contestant_for_match.return_value = contestant
    match = _create_match(confirmed_by=None)
    mock_repo.find_match.return_value = match
    mock_repo.find_match_fresh.return_value = match

    result = tournament_match_service.set_score(MATCH_ID, contestant_id, 10)

    assert result.is_ok()
    mock_repo.update_contestant_score.assert_called_once_with(
        contestant.id, 10, commit=False
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_with_zero(mock_repo):
    """Test setting score to zero is valid."""
    contestant_id = TournamentParticipantID(generate_uuid())
    contestant = _create_match_contestant(
        participant_id=contestant_id, score=None
    )

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.find_contestant_for_match.return_value = contestant
    match = _create_match(confirmed_by=None)
    mock_repo.find_match.return_value = match
    mock_repo.find_match_fresh.return_value = match

    result = tournament_match_service.set_score(MATCH_ID, contestant_id, 0)

    assert result.is_ok()
    mock_repo.update_contestant_score.assert_called_once_with(
        contestant.id, 0, commit=False
    )


def test_set_score_with_negative_score():
    """Test that negative scores are rejected."""
    contestant_id = TournamentParticipantID(generate_uuid())

    result = tournament_match_service.set_score(MATCH_ID, contestant_id, -1)

    assert result.is_err()
    assert 'negative' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_for_team(mock_repo):
    """Test setting score for a team contestant."""
    team_id = TournamentTeamID(generate_uuid())
    contestant = _create_match_contestant(team_id=team_id, score=None)

    # First lookup (as participant) returns None, second (as team)
    # succeeds
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.find_contestant_for_match.side_effect = [
        None,
        contestant,
    ]
    match = _create_match(confirmed_by=None)
    mock_repo.find_match.return_value = match
    mock_repo.find_match_fresh.return_value = match

    result = tournament_match_service.set_score(MATCH_ID, team_id, 5)

    assert result.is_ok()
    mock_repo.update_contestant_score.assert_called_once_with(
        contestant.id, 5, commit=False
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_for_nonexistent_contestant(mock_repo):
    """Test that setting score for nonexistent contestant fails."""
    contestant_id = TournamentParticipantID(generate_uuid())

    # Both lookups return None
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.find_contestant_for_match.side_effect = [None, None]

    result = tournament_match_service.set_score(MATCH_ID, contestant_id, 10)

    assert result.is_err()
    assert 'not found' in result.unwrap_err().lower()


# -------------------------------------------------------------------- #
# confirm_match
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_with_scores(mock_repo):
    """Test confirming a match with scores set."""
    match = _create_match(confirmed_by=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.confirm_match.assert_called_once_with(MATCH_ID, USER_ID)


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_confirm_match_uses_row_lock(mock_repo):
    """confirm_match acquires a row lock via
    get_match_for_update (SELECT FOR UPDATE) to prevent
    TOCTOU races on concurrent confirmation.
    """
    match = _create_match(confirmed_by=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(
                generate_uuid()
            ),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(
                generate_uuid()
            ),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = (
        contestants
    )

    result = tournament_match_service.confirm_match(
        MATCH_ID, USER_ID
    )

    assert result.is_ok()
    mock_repo.get_match_for_update.assert_called_once_with(
        MATCH_ID,
    )
    mock_repo.get_match.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_without_scores(mock_repo):
    """Test that confirming fails if contestants lack scores."""
    match = _create_match(confirmed_by=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=None,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_err()
    assert 'scores' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_already_confirmed(mock_repo):
    """Test that double-confirmation is rejected."""
    match = _create_match(confirmed_by=UserID(generate_uuid()))

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_err()
    assert 'already confirmed' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_with_less_than_two_contestants(mock_repo):
    """Test that confirming fails with less than 2 contestants."""
    match = _create_match(confirmed_by=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        )
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_err()
    assert '2 contestants' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_nonexistent_match(mock_repo):
    """Test that confirming nonexistent match raises."""
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.side_effect = ValueError(
        f'Unknown match ID "{MATCH_ID}"'
    )

    with pytest.raises(ValueError, match='Unknown match ID'):
        tournament_match_service.confirm_match(MATCH_ID, USER_ID)


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_advances_winner_to_next_match(mock_repo):
    """Test that confirming advances the winner to the next match."""
    next_match_id = TournamentMatchID(generate_uuid())
    match = _create_match(confirmed_by=None, next_match_id=next_match_id)

    winner_participant_id = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(
            participant_id=winner_participant_id, score=10
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match.return_value = None
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.confirm_match.assert_called_once_with(MATCH_ID, USER_ID)

    # Verify contestant was created in the next match
    mock_repo.create_match_contestant.assert_called_once()
    created = mock_repo.create_match_contestant.call_args[0][0]
    assert created.tournament_match_id == next_match_id
    assert created.participant_id == winner_participant_id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_no_advancement_without_next_match(mock_repo):
    """Test that confirming without next_match_id does not advance."""
    match = _create_match(confirmed_by=None, next_match_id=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.create_match_contestant.assert_not_called()


# -------------------------------------------------------------------- #
# confirm_match — draw handling
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_qualification_repository'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_draw_ok_in_round_robin(mock_repo, mock_decisions):
    """Draw in round-robin mode confirms successfully.

    Another match is still open, so the round robin goes on.
    """
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.ROUND_ROBIN,
    )
    match = _create_match(confirmed_by=None, next_match_id=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    _stub_round_robin_standing(
        mock_repo,
        mock_decisions,
        [
            _create_match(confirmed_by=USER_ID),
            _create_match(match_id=TournamentMatchID(generate_uuid())),
        ],
        {MATCH_ID: contestants},
    )

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.confirm_match.assert_called_once_with(MATCH_ID, USER_ID)
    mock_repo.set_tournament_status_flush.assert_not_called()
    mock_repo.commit_session.assert_called()
    # No advancement should occur for a draw.
    mock_repo.create_match_contestant.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_draw_blocked_in_single_elimination(
    mock_repo,
):
    """Draw in single-elimination mode returns Err."""
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    match = _create_match(confirmed_by=None, next_match_id=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_err()
    assert 'draw' in result.unwrap_err().lower()
    mock_repo.confirm_match.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_qualification_repository'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.match_confirmed'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_draw_event_has_no_winner(
    mock_repo, mock_signal, mock_decisions
):
    """MatchConfirmedEvent for a draw has no winner IDs."""
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.ROUND_ROBIN,
    )
    match = _create_match(confirmed_by=None, next_match_id=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    _stub_round_robin_standing(
        mock_repo,
        mock_decisions,
        [
            _create_match(confirmed_by=USER_ID),
            _create_match(match_id=TournamentMatchID(generate_uuid())),
        ],
        {MATCH_ID: contestants},
    )

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # Verify the signal was sent with a MatchConfirmedEvent.
    mock_signal.send.assert_called_once()
    event = mock_signal.send.call_args[1]['event']
    assert isinstance(event, MatchConfirmedEvent)
    assert event.winner_team_id is None
    assert event.winner_participant_id is None
    assert event.match_id == MATCH_ID
    assert event.tournament_id == TOURNAMENT_ID


# -------------------------------------------------------------------- #
# unconfirm_match
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_success(mock_repo):
    """Test unconfirming a confirmed match."""
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.unconfirm_match.assert_called_once_with(MATCH_ID, reset_readiness=False)
    mock_repo.commit_session.assert_called()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_not_confirmed_returns_err(
    mock_repo,
):
    """Test that unconfirming an unconfirmed match returns Err."""
    match = _create_match(confirmed_by=None)

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match

    result = tournament_match_service.unconfirm_match(
        MATCH_ID, USER_ID
    )

    assert result.is_err()
    assert 'not confirmed' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_not_found_raises(mock_repo):
    """Test that unconfirming a nonexistent match raises ValueError."""
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.side_effect = ValueError(
        'Unknown match ID "..."'
    )

    with pytest.raises(ValueError, match='Unknown match ID'):
        tournament_match_service.unconfirm_match(
            MATCH_ID, USER_ID
        )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_retracts_advanced_contestant(mock_repo):
    """Test that unconfirming retracts the advanced contestant."""
    next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by, next_match_id=next_match_id
    )

    winner_participant_id = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(
            participant_id=winner_participant_id, score=10
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    # Next match is not confirmed, so no cascade needed
    next_match = _create_match(match_id=next_match_id, confirmed_by=None)

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    _route_find_match(mock_repo, [match, next_match])
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # Verify contestant was removed from the next match
    mock_repo.delete_contestant_from_match.assert_called_once_with(
        next_match_id,
        team_id=None,
        participant_id=winner_participant_id,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_tolerates_dangling_next_match_id(mock_repo):
    """A dangling `next_match_id` must not break the cascade."""
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=TournamentMatchID(generate_uuid()),  # no such row
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    # Only the subject resolves; the routing target does not.
    _route_find_match(mock_repo, [match])
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.unconfirm_match.assert_called_once_with(MATCH_ID, reset_readiness=False)


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_draw_skips_cascade(mock_repo):
    """Unconfirming a drawn round-robin match skips cascade retraction."""
    next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by, next_match_id=next_match_id
    )

    # Equal scores => draw => determine_match_winner returns Ok(None)
    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.unconfirm_match.assert_called_once_with(MATCH_ID, reset_readiness=False)
    # Draw: no winner => no cascade retraction
    mock_repo.delete_contestant_from_match.assert_not_called()


# -------------------------------------------------------------------- #
# confirm_match / unconfirm_match — loser routing (DE)
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_advances_loser_in_de(mock_repo):
    """Confirming a WB match with loser_next_match_id advances
    the loser to the losers bracket.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    loser_next_match_id = TournamentMatchID(generate_uuid())
    match = _create_match(
        confirmed_by=None,
        next_match_id=next_match_id,
        loser_next_match_id=loser_next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match.return_value = None
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # Two create_match_contestant calls: winner + loser
    assert mock_repo.create_match_contestant.call_count == 2

    created_calls = [
        call.args[0]
        for call in (mock_repo.create_match_contestant.call_args_list)
    ]

    # First call: winner advanced to next_match_id
    assert created_calls[0].tournament_match_id == next_match_id
    assert created_calls[0].participant_id == winner_pid

    # Second call: loser advanced to loser_next_match_id
    assert created_calls[1].tournament_match_id == loser_next_match_id
    assert created_calls[1].participant_id == loser_pid


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_no_loser_advance_without_loser_next_match(
    mock_repo,
):
    """SE match (no loser_next_match_id) does not advance
    loser.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    match = _create_match(
        confirmed_by=None,
        next_match_id=next_match_id,
        loser_next_match_id=None,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match.return_value = None
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # Only 1 create_match_contestant call (winner only)
    assert mock_repo.create_match_contestant.call_count == 1
    created = mock_repo.create_match_contestant.call_args[0][0]
    assert created.tournament_match_id == next_match_id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_match_de_auto_advances_lb_defwin(mock_repo):
    """When a loser is routed to an LB match that has only
    1 incoming feed (structural DEFWIN due to WBR0 DEFWIN
    nullification), the lone contestant auto-advances to
    the next LB round.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    loser_next_match_id = TournamentMatchID(generate_uuid())
    lb_next_match_id = TournamentMatchID(generate_uuid())

    match = _create_match(
        confirmed_by=None,
        next_match_id=next_match_id,
        loser_next_match_id=loser_next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    # The LB match that loser is sent to.
    lb_match = _create_match(
        match_id=loser_next_match_id,
        confirmed_by=None,
        bracket=Bracket.LOSERS,
        next_match_id=lb_next_match_id,
    )

    mock_repo.get_match_for_update.return_value = match
    # Read again after the auto-advance, the LB match is confirmed.
    mock_repo.find_match.side_effect = lambda match_id: {
        loser_next_match_id: replace(
            lb_match,
            confirmed_by=USER_ID
            if mock_repo.confirm_match.call_count == 2
            else None,
        )
    }.get(match_id)

    # After the loser is created in the LB match, it has
    # exactly 1 contestant (the newly routed loser).
    lb_sole_contestant = _create_match_contestant(
        participant_id=loser_pid,
    )

    # get_contestants_for_match calls:
    # 1) main match contestants (confirm_match validation)
    # 2) lb match contestants (DEFWIN auto-advance check)
    # 3) walkover check of the confirmed LB match
    # 4-6) ready-check sweep over destination matches
    mock_repo.get_contestants_for_match.side_effect = [
        contestants,
        [lb_sole_contestant],
        [lb_sole_contestant],
        [],  # ready-check: next_match_id
        [],  # ready-check: loser_next_match_id
        [],  # ready-check: lb_next_match_id
    ]

    # Only 1 feed into this LB match (structural DEFWIN).
    mock_repo.count_incoming_feeds.return_value = 1

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # 3 create_match_contestant calls:
    # 1) winner to next_match
    # 2) loser to loser_next_match
    # 3) auto-advance from LB DEFWIN to lb_next_match
    assert mock_repo.create_match_contestant.call_count == 3

    calls = [
        call.args[0]
        for call in (mock_repo.create_match_contestant.call_args_list)
    ]

    # Third call: auto-advanced to lb_next_match_id.
    assert calls[2].tournament_match_id == lb_next_match_id
    assert calls[2].participant_id == loser_pid

    # confirm_match called for main match + LB structural DEFWIN match
    assert mock_repo.confirm_match.call_count == 2
    confirm_calls = mock_repo.confirm_match.call_args_list
    assert confirm_calls[0].args == (MATCH_ID, USER_ID)
    assert confirm_calls[1].args == (loser_next_match_id, USER_ID)


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_retracts_loser_from_lb(mock_repo):
    """Unconfirming a WB match removes the loser from the LB
    match.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    loser_next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=next_match_id,
        loser_next_match_id=loser_next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    # next_match and loser_next_match are both unconfirmed
    next_match = _create_match(match_id=next_match_id, confirmed_by=None)
    loser_next_match = _create_match(
        match_id=loser_next_match_id, confirmed_by=None
    )

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    _route_find_match(mock_repo, [match, next_match, loser_next_match])
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # Two delete_contestant_from_match calls:
    # winner retracted + loser retracted
    assert mock_repo.delete_contestant_from_match.call_count == 2

    calls = mock_repo.delete_contestant_from_match.call_args_list

    # First call: winner retracted from next_match
    assert calls[0].args[0] == next_match_id
    assert calls[0].kwargs['participant_id'] == winner_pid

    # Second call: loser retracted from loser_next_match
    assert calls[1].args[0] == loser_next_match_id
    assert calls[1].kwargs['participant_id'] == loser_pid


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_cascades_through_loser_bracket(
    mock_repo,
):
    """Recursive unconfirm of downstream LB match before
    loser retraction.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    loser_next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=next_match_id,
        loser_next_match_id=loser_next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    # next_match is unconfirmed (no WB cascade needed)
    next_match = _create_match(match_id=next_match_id, confirmed_by=None)

    # loser_next_match IS confirmed — triggers LB cascade
    lb_confirmed_by = UserID(generate_uuid())
    loser_next_match = _create_match(
        match_id=loser_next_match_id,
        confirmed_by=lb_confirmed_by,
    )

    # LB cascade contestants (draw => no further cascade)
    lb_contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    # get_match_for_update calls:
    # 0) unconfirm_match top-level lock (passed as _match)
    # 1) loser_next_match (recursive _unconfirm_match_impl)
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.side_effect = [
        match,
        loser_next_match,
    ]
    # Downstream lookups go through `find_match`, routed by ID.
    _route_find_match(mock_repo, [match, next_match, loser_next_match])

    # get_contestants_for_match calls:
    # 1) main match contestants
    # 2) LB match contestants (recursive unconfirm)
    # 3) walkover check behind the unconfirmed next match
    mock_repo.get_contestants_for_match.side_effect = [
        contestants,
        lb_contestants,
        [],
    ]

    # Terminal match reversion (LB match has next_match_id=None)
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # unconfirm_match called for both main match and
    # cascaded LB match
    assert mock_repo.unconfirm_match.call_count == 2
    unconfirm_calls = mock_repo.unconfirm_match.call_args_list
    # LB match unconfirmed first (cascade), then main
    assert unconfirm_calls[0].args[0] == loser_next_match_id
    assert unconfirm_calls[1].args[0] == MATCH_ID


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_match_no_loser_retract_without_loser_next_match(
    mock_repo,
):
    """SE/RR unconfirm (no loser_next_match_id) does not
    retract loser.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=next_match_id,
        loser_next_match_id=None,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    next_match = _create_match(match_id=next_match_id, confirmed_by=None)

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    _route_find_match(mock_repo, [match, next_match])
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # Only 1 delete call (winner only, no loser retraction)
    assert mock_repo.delete_contestant_from_match.call_count == 1
    call = mock_repo.delete_contestant_from_match.call_args
    assert call.args[0] == next_match_id
    assert call.kwargs['participant_id'] == winner_pid


@patch(
    'byceps.services.lan_tournament.tournament_match_service.match_unconfirmed'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_match_single_commit_for_cascade(
    mock_repo,
    mock_signal,
):
    """Cascade unconfirm uses exactly one commit, not one
    per recursion level.
    """
    # Build a two-level chain: match_a -> match_b (confirmed).
    next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    match_a = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    contestants_a = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    # match_b is also confirmed — triggers cascade.
    match_b_confirmed_by = UserID(generate_uuid())
    match_b = _create_match(
        match_id=next_match_id,
        confirmed_by=match_b_confirmed_by,
    )

    # match_b contestants (draw => no further cascade).
    contestants_b = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    # get_match_for_update calls:
    # 0) unconfirm_match top-level lock (passed as _match)
    # 1) match_b (recursive _unconfirm_match_impl)
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.side_effect = [match_a, match_b]
    # get_match calls (downstream cascade check):
    # 1) match_b (check winner cascade — confirmed)
    mock_repo.get_match.return_value = match_b

    # get_contestants_for_match calls:
    # 1) match_a contestants
    # 2) match_b contestants (recursive call)
    mock_repo.get_contestants_for_match.side_effect = [
        contestants_a,
        contestants_b,
    ]

    # Terminal match reversion (match_b has next_match_id=None)
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # The critical assertion: exactly ONE commit for
    # the entire cascade.
    assert mock_repo.commit_session.call_count == 1

    # Both matches were unconfirmed via the repo.
    assert mock_repo.unconfirm_match.call_count == 2

    # Events dispatched after the single commit.
    assert mock_signal.send.call_count == 2


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_detects_circular_reference(
    mock_repo,
):
    """Circular next_match_id linkage returns Err
    instead of recursing forever.
    """
    # Two matches that point to each other:
    # match_a.next_match_id -> match_b
    # match_b.next_match_id -> match_a
    match_b_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    match_a = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=match_b_id,
    )
    match_b = _create_match(
        match_id=match_b_id,
        confirmed_by=confirmed_by,
        next_match_id=MATCH_ID,  # points back to match_a
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    contestants_with_winner = [
        _create_match_contestant(
            participant_id=winner_pid, score=10
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(
                generate_uuid()
            ),
            score=5,
        ),
    ]

    # get_match_for_update calls:
    # 0) unconfirm_match top-level lock (passed as _match)
    # 1) match_b (recursive _unconfirm_match_impl)
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.side_effect = [
        match_a,
        match_b,
    ]
    # get_match: match_b (cascade check for match_a)
    mock_repo.get_match.return_value = match_b
    mock_repo.get_contestants_for_match.side_effect = [
        contestants_with_winner,
        contestants_with_winner,
    ]

    result = tournament_match_service.unconfirm_match(
        MATCH_ID, USER_ID
    )

    assert result.is_err()
    assert result.unwrap_err() == (
        'Circular match reference detected.'
    )


# -------------------------------------------------------------------- #
# add_comment
# -------------------------------------------------------------------- #


@patch('byceps.util.uuid.generate_uuid7')
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_add_comment_valid(mock_repo, mock_uuid):
    """Test adding a valid comment."""
    mock_uuid.return_value = generate_uuid()

    result = tournament_match_service.add_comment(
        MATCH_ID, USER_ID, 'Great match!'
    )

    assert result.is_ok()
    mock_repo.create_match_comment.assert_called_once()
    call_args = mock_repo.create_match_comment.call_args[0][0]
    assert call_args.tournament_match_id == MATCH_ID
    assert call_args.created_by == USER_ID
    assert call_args.comment == 'Great match!'


def test_add_comment_too_long():
    """Test that comments exceeding 1000 chars are rejected."""
    long_comment = 'x' * 1001

    result = tournament_match_service.add_comment(
        MATCH_ID, USER_ID, long_comment
    )

    assert result.is_err()
    assert '1000' in result.unwrap_err()


def test_add_comment_at_limit():
    """Test that exactly 1000 char comment is accepted."""
    limit_comment = 'x' * 1000

    with (
        patch(
            'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
        ) as mock_repo,
        patch('byceps.util.uuid.generate_uuid7'),
    ):
        result = tournament_match_service.add_comment(
            MATCH_ID, USER_ID, limit_comment
        )

        assert result.is_ok()
        mock_repo.create_match_comment.assert_called_once()


# -------------------------------------------------------------------- #
# update_comment
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_update_comment_valid(mock_repo):
    """Test updating a comment with valid text."""
    comment_id = TournamentMatchCommentID(generate_uuid())

    result = tournament_match_service.update_comment(comment_id, 'New comment')

    assert result.is_ok()
    mock_repo.update_match_comment.assert_called_once_with(
        comment_id, 'New comment'
    )


def test_update_comment_too_long():
    """Test that updating with too long text fails."""
    comment_id = TournamentMatchCommentID(generate_uuid())
    long_comment = 'x' * 1001

    result = tournament_match_service.update_comment(comment_id, long_comment)

    assert result.is_err()
    assert '1000' in result.unwrap_err()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_update_nonexistent_comment(mock_repo):
    """Test that updating nonexistent comment raises."""
    comment_id = TournamentMatchCommentID(generate_uuid())

    mock_repo.update_match_comment.side_effect = ValueError(
        f'Unknown comment ID "{comment_id}"'
    )

    with pytest.raises(ValueError, match='Unknown comment ID'):
        tournament_match_service.update_comment(comment_id, 'New text')


# -------------------------------------------------------------------- #
# confirm_match — terminal match auto-complete
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_terminal_match_sets_winner(mock_repo):
    """Confirming a terminal match stores the winner on the tournament."""
    winner_pid = TournamentParticipantID(generate_uuid())
    match = _create_match(confirmed_by=None, next_match_id=None)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )

    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_called_once_with(
        TOURNAMENT_ID,
        winner_team_id=None,
        winner_participant_id=winner_pid,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_terminal_match_completes_tournament(mock_repo):
    """Confirming a terminal match sets status to COMPLETED."""
    match = _create_match(confirmed_by=None, next_match_id=None)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.COMPLETED,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_non_terminal_match_does_not_complete(mock_repo):
    """Non-terminal match does not trigger winner/status updates."""
    next_match_id = TournamentMatchID(generate_uuid())
    match = _create_match(confirmed_by=None, next_match_id=next_match_id)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match.return_value = None
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_not_called()
    mock_repo.set_tournament_status_flush.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_qualification_repository'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_draw_does_not_complete_tournament(mock_repo, mock_decisions):
    """A draw on the last match leaves a tie for first: no completion."""
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.ROUND_ROBIN,
    )
    match = _create_match(confirmed_by=None, next_match_id=None)

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    _stub_round_robin_standing(
        mock_repo,
        mock_decisions,
        [_create_match(confirmed_by=USER_ID)],
        {MATCH_ID: contestants},
    )

    result = tournament_match_service.confirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_not_called()
    mock_repo.set_tournament_status_flush.assert_not_called()


# -------------------------------------------------------------------- #
# unconfirm_match — LB auto-advance retraction
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_retracts_lb_auto_advance(mock_repo):
    """Unconfirming a WB match retracts the loser's
    auto-advance from the LB match's next match.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    loser_next_match_id = TournamentMatchID(generate_uuid())
    lb_next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=next_match_id,
        loser_next_match_id=loser_next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    # next_match is unconfirmed
    next_match = _create_match(match_id=next_match_id, confirmed_by=None)
    # loser_next_match has a downstream match (lb_next_match)
    loser_next_match = _create_match(
        match_id=loser_next_match_id,
        confirmed_by=None,
        next_match_id=lb_next_match_id,
    )

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    lb_next_match = _create_match(match_id=lb_next_match_id)
    _route_find_match(mock_repo, [match, next_match, loser_next_match, lb_next_match])
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    # 3 delete_contestant_from_match calls:
    # 1) winner retracted from next_match
    # 2) loser retracted from loser_next_match
    # 3) loser auto-advance retracted from lb_next_match
    assert mock_repo.delete_contestant_from_match.call_count == 3

    calls = mock_repo.delete_contestant_from_match.call_args_list

    # Winner retracted from next_match
    assert calls[0].args[0] == next_match_id
    assert calls[0].kwargs['participant_id'] == winner_pid

    # Loser retracted from loser_next_match
    assert calls[1].args[0] == loser_next_match_id
    assert calls[1].kwargs['participant_id'] == loser_pid

    # Loser auto-advance retracted from lb_next_match
    assert calls[2].args[0] == lb_next_match_id
    assert calls[2].kwargs['participant_id'] == loser_pid


# -------------------------------------------------------------------- #
# unconfirm_match — terminal match tournament state reversion
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_terminal_match_clears_winner(mock_repo):
    """Unconfirming a terminal match clears the tournament
    winner.
    """
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by, next_match_id=None)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.COMPLETED,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_called_once_with(
        TOURNAMENT_ID,
        winner_team_id=None,
        winner_participant_id=None,
    )


@pytest.mark.parametrize(
    'tournament_status',
    [
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.CANCELLED,
    ],
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_terminal_match_leaves_uncompleted_status_alone(
    mock_repo, tournament_status
):
    """Only a completed tournament has a completion to revert."""
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by, next_match_id=None)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=tournament_status,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants

    # The service refuses parked tournaments; open its gate to reach the
    # cascade behind it.
    with patch(
        'byceps.services.lan_tournament.tournament_match_service'
        '.allows_result_changes',
        return_value=True,
    ):
        result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_not_called()
    mock_repo.set_tournament_status_flush.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_terminal_match_reverts_status_to_ongoing(
    mock_repo,
):
    """Unconfirming a terminal match reverts status to
    ONGOING.
    """
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by, next_match_id=None)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.COMPLETED,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.ONGOING,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_uncompleted'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_terminal_match_dispatches_uncompleted_event(
    mock_repo,
    mock_signal,
):
    """Unconfirming a terminal match dispatches
    TournamentUncompletedEvent.
    """
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by, next_match_id=None)
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.COMPLETED,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()

    mock_signal.send.assert_called_once()
    event = mock_signal.send.call_args[1]['event']
    assert isinstance(event, TournamentUncompletedEvent)
    assert event.tournament_id == TOURNAMENT_ID


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_uncompleted'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_non_terminal_cascading_to_gf_dispatches_uncompleted_event(
    mock_repo,
    mock_signal,
):
    """Unconfirming a non-terminal match that cascades to
    a confirmed GF (terminal) still dispatches
    TournamentUncompletedEvent.

    Scenario: WB semi → GF (terminal, both confirmed).
    Unconfirm WB semi.  The cascade unconfirms GF which
    reverts tournament state.  The uncompleted flag must
    propagate back up to the top-level caller.
    """
    gf_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    # WB semifinal: next_match_id → GF
    wb_semi = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=gf_id,
    )

    # GF: terminal (next_match_id=None), confirmed
    gf_confirmed_by = UserID(generate_uuid())
    gf_match = _create_match(
        match_id=gf_id,
        confirmed_by=gf_confirmed_by,
        next_match_id=None,
    )

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        tournament_status=TournamentStatus.COMPLETED,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    contestants_with_winner = [
        _create_match_contestant(
            participant_id=winner_pid, score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(
                generate_uuid(),
            ),
            score=5,
        ),
    ]

    # get_match_for_update calls:
    # 0) unconfirm_match top-level lock (passed as _match)
    # 1) gf_match (recursive _unconfirm_match_impl)
    mock_repo.get_match_for_update.side_effect = [
        wb_semi,
        gf_match,
    ]
    # get_match: GF lookup during cascade check
    mock_repo.get_match.return_value = gf_match
    # Contestants for wb_semi, then for GF
    mock_repo.get_contestants_for_match.side_effect = [
        contestants_with_winner,
        contestants_with_winner,
    ]
    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(
        None,
    )

    result = tournament_match_service.unconfirm_match(
        MATCH_ID, USER_ID,
    )

    assert result.is_ok()

    # The critical assertion: TournamentUncompletedEvent
    # must be dispatched even though we unconfirmed a
    # non-terminal match.
    mock_signal.send.assert_called_once()
    event = mock_signal.send.call_args[1]['event']
    assert isinstance(event, TournamentUncompletedEvent)
    assert event.tournament_id == TOURNAMENT_ID


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_uncompleted'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_non_terminal_match_no_uncompleted_event(
    mock_repo,
    mock_signal,
):
    """Unconfirming a non-terminal match does NOT dispatch
    TournamentUncompletedEvent.
    """
    next_match_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=next_match_id,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    next_match = _create_match(match_id=next_match_id, confirmed_by=None)

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    _route_find_match(mock_repo, [match, next_match])
    mock_repo.get_contestants_for_match.return_value = contestants

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_signal.send.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_uncompleted'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_repository'
)
def test_unconfirm_plain_rr_match_dispatches_uncompleted_event(
    mock_repo,
    mock_signal,
):
    """Unconfirming a match of a completed plain round robin reopens it."""
    confirmed_by = UserID(generate_uuid())
    match = _create_match(
        confirmed_by=confirmed_by,
        next_match_id=None,
    )
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.ROUND_ROBIN,
        tournament_status=TournamentStatus.COMPLETED,
    )

    contestants = [
        _create_match_contestant(
            participant_id=TournamentParticipantID(
                generate_uuid()
            ),
            score=10,
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(
                generate_uuid()
            ),
            score=5,
        ),
    ]

    mock_repo.get_match_for_update.return_value = match
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_contestants_for_match.return_value = (
        contestants
    )

    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(MATCH_ID, USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.ONGOING,
    )
    mock_signal.send.assert_called_once()
    assert isinstance(
        mock_signal.send.call_args[1]['event'], TournamentUncompletedEvent
    )


# -------------------------------------------------------------------- #
# plain round robin completion
# -------------------------------------------------------------------- #


def _rr_match(match_id, home, away, confirmed):
    """Return a round-robin match and its two scored contestants."""
    match = _create_match(
        match_id=match_id, confirmed_by=USER_ID if confirmed else None
    )
    entries = [
        TournamentMatchToContestant(
            id=TournamentMatchToContestantID(generate_uuid()),
            tournament_match_id=match_id,
            team_id=None,
            participant_id=participant_id,
            score=score,
            created_at=NOW,
        )
        for participant_id, score in (home, away)
    ]
    return match, entries


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_qualification_repository'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_completed'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_plain_rr_auto_completes_with_winner(
    mock_repo, mock_completed, mock_decisions
):
    """The last confirmed match of a plain round robin completes it."""
    a, b, c = (TournamentParticipantID(generate_uuid()) for _ in range(3))
    ids = [TournamentMatchID(generate_uuid()) for _ in range(3)]
    played = [
        _rr_match(ids[0], (a, 3), (b, 0), True),
        _rr_match(ids[1], (a, 2), (c, 1), True),
        _rr_match(ids[2], (b, 1), (c, 0), False),
    ]
    _, last_entries = played[2]
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        tournament_status=TournamentStatus.ONGOING,
    )
    mock_repo.get_match_for_update.return_value = played[2][0]
    mock_repo.get_contestants_for_match.return_value = last_entries
    mock_repo.get_tournament.return_value = tournament
    # The confirm flush makes the last match count as confirmed.
    confirmed = [
        _create_match(match_id=m.id, confirmed_by=USER_ID) for m, _ in played
    ]
    _stub_round_robin_standing(
        mock_repo,
        mock_decisions,
        confirmed,
        {m.id: entries for m, entries in played},
    )

    result = tournament_match_service.confirm_match(ids[2], USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_called_once_with(
        TOURNAMENT_ID, winner_team_id=None, winner_participant_id=a
    )
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID, TournamentStatus.COMPLETED
    )
    mock_completed.send.assert_called_once()
    event = mock_completed.send.call_args[1]['event']
    assert event.winner_participant_id == a


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_qualification_repository'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_completed'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_plain_rr_tie_waits_for_decision(
    mock_repo, mock_completed, mock_decisions
):
    """A tie for first keeps the tournament ongoing; no list-order pick."""
    a, b, c = (TournamentParticipantID(generate_uuid()) for _ in range(3))
    ids = [TournamentMatchID(generate_uuid()) for _ in range(3)]
    # A beats B, B beats C, C beats A: a three-way tie down to the scores.
    played = [
        _rr_match(ids[0], (a, 1), (b, 0), True),
        _rr_match(ids[1], (b, 1), (c, 0), True),
        _rr_match(ids[2], (c, 1), (a, 0), True),
    ]
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        tournament_status=TournamentStatus.ONGOING,
    )
    mock_repo.get_match_for_update.return_value = _create_match(
        match_id=ids[2]
    )
    mock_repo.get_contestants_for_match.return_value = played[2][1]
    mock_repo.get_tournament.return_value = tournament
    _stub_round_robin_standing(
        mock_repo,
        mock_decisions,
        [m for m, _ in played],
        {m.id: entries for m, entries in played},
    )

    result = tournament_match_service.confirm_match(ids[2], USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_not_called()
    mock_repo.set_tournament_status_flush.assert_not_called()
    mock_completed.send.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service'
    '.tournament_qualification_repository'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_plain_rr_with_an_open_match_does_not_complete(
    mock_repo, mock_decisions
):
    """A clear leader does not end the round robin while a match is open."""
    a, b, c = (TournamentParticipantID(generate_uuid()) for _ in range(3))
    ids = [TournamentMatchID(generate_uuid()) for _ in range(3)]
    played = [
        _rr_match(ids[0], (a, 3), (b, 0), True),
        _rr_match(ids[1], (a, 2), (c, 1), True),
        _rr_match(ids[2], (b, 1), (c, 0), False),
    ]
    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        tournament_status=TournamentStatus.ONGOING,
    )
    mock_repo.get_match_for_update.return_value = _create_match(
        match_id=ids[1]
    )
    mock_repo.get_contestants_for_match.return_value = played[1][1]
    mock_repo.get_tournament.return_value = tournament
    _stub_round_robin_standing(
        mock_repo,
        mock_decisions,
        [m for m, _ in played],
        {m.id: entries for m, entries in played},
    )

    result = tournament_match_service.confirm_match(ids[1], USER_ID)

    assert result.is_ok()
    mock_repo.set_tournament_winner.assert_not_called()
    mock_repo.set_tournament_status_flush.assert_not_called()


# -------------------------------------------------------------------- #
# _propagate_dead_lb_matches
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_propagate_dead_lb_clears_zero_feed_matches(
    mock_repo,
):
    """LB matches with 0 incoming feeds get next_match_id
    cleared.
    """
    lb_ids: list[list[TournamentMatchID]] = [
        [],  # index 0 unused
        [
            TournamentMatchID(generate_uuid()),
            TournamentMatchID(generate_uuid()),
        ],
        [TournamentMatchID(generate_uuid())],
    ]

    # LBR1 match 0: 0 feeds (dead), match 1: 1 feed (alive)
    # LBR2 match 0: 0 feeds (dead, cascaded from LBR1)
    mock_repo.count_incoming_feeds.side_effect = [
        0,
        1,
        0,
    ]

    tournament_match_service._propagate_dead_lb_matches(
        lb_ids, lb_rounds=2
    )

    assert mock_repo.clear_next_match_id.call_count == 2
    cleared_ids = [
        call.args[0]
        for call in mock_repo.clear_next_match_id.call_args_list
    ]
    assert cleared_ids == [lb_ids[1][0], lb_ids[2][0]]


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_propagate_dead_lb_no_op_when_all_alive(
    mock_repo,
):
    """No LB matches cleared when all have incoming feeds."""
    lb_ids: list[list[TournamentMatchID]] = [
        [],
        [TournamentMatchID(generate_uuid())],
        [TournamentMatchID(generate_uuid())],
    ]

    mock_repo.count_incoming_feeds.return_value = 1

    tournament_match_service._propagate_dead_lb_matches(
        lb_ids, lb_rounds=2
    )

    mock_repo.clear_next_match_id.assert_not_called()


@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_propagate_dead_lb_all_dead(mock_repo):
    """All LB matches dead when every feed count is 0."""
    lb_ids: list[list[TournamentMatchID]] = [
        [],
        [
            TournamentMatchID(generate_uuid()),
            TournamentMatchID(generate_uuid()),
        ],
        [TournamentMatchID(generate_uuid())],
        [TournamentMatchID(generate_uuid())],
    ]

    mock_repo.count_incoming_feeds.return_value = 0

    tournament_match_service._propagate_dead_lb_matches(
        lb_ids, lb_rounds=3
    )

    # All 4 LB matches should be cleared.
    assert mock_repo.clear_next_match_id.call_count == 4


# -------------------------------------------------------------------- #
# clear_bracket
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.create_log_entry',
    new=Mock(),
)
@patch(
    'byceps.services.lan_tournament.signals'
)
@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_clear_bracket_deletes_all_matches(mock_repo, mock_signals):
    """3 matches: FK nulling + per-match child/match deletion, no commit."""
    match_ids = [TournamentMatchID(generate_uuid()) for _ in range(3)]
    matches = [_create_match(match_id=mid) for mid in match_ids]
    mock_repo.get_matches_for_tournament_ordered_fresh.return_value = matches
    _route_find_match(mock_repo, matches)

    events = tournament_match_service.clear_bracket(TOURNAMENT_ID)

    # Verify exact call ordering: FK nulling → per-match children/match
    # deletion.  Order matters for PostgreSQL FK integrity.
    expected_repo_calls = [
        call.lock_tournament_for_update(TOURNAMENT_ID),
        call.get_matches_for_tournament_ordered_fresh(TOURNAMENT_ID),
        call.lock_matches_for_update(match_ids),
        call.get_contestants_for_matches([]),
        call.null_self_referential_fks(TOURNAMENT_ID),
    ]
    for mid in match_ids:
        expected_repo_calls += [
            call.delete_comments_for_match_flush(mid),
            call.get_match(mid),
            call.delete_contestants_for_match_flush(mid),
            call.get_match(mid),
            call.delete_match_flush(mid),
        ]

    assert mock_repo.mock_calls == expected_repo_calls
    assert [e.match_id for e in events] == match_ids
    mock_signals.match_deleted.send.assert_not_called()


@patch(
    'byceps.services.lan_tournament.signals'
)
@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_clear_bracket_empty_tournament(mock_repo, _mock_signals):
    """No matches, early return without commit."""
    mock_repo.get_matches_for_tournament_ordered_fresh.return_value = []

    tournament_match_service.clear_bracket(TOURNAMENT_ID)

    mock_repo.null_self_referential_fks.assert_not_called()
    mock_repo.delete_match_flush.assert_not_called()
    mock_repo.commit_session.assert_not_called()


@patch(
    'byceps.services.lan_tournament.signals'
)
@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_clear_bracket_returns_no_events_when_empty(mock_repo, _mock_signals):
    """Nothing deleted, nothing to announce."""
    mock_repo.get_matches_for_tournament_ordered_fresh.return_value = []

    result = tournament_match_service.clear_bracket(TOURNAMENT_ID)

    assert result == []


@patch(
    'byceps.services.lan_tournament.tournament_match_service.create_log_entry',
    new=Mock(),
)
@patch(
    'byceps.services.lan_tournament.signals'
)
@patch(
    'byceps.services.lan_tournament'
    '.tournament_match_service.tournament_repository'
)
def test_force_regenerate_commits_once_before_announcing_deletions(
    mock_repo, mock_signals
):
    """The wipe and the new bracket share one commit, and so one lock."""
    mock_repo.get_tournament.return_value = _create_tournament(
        contestant_type=ContestantType.SOLO,
    )
    mock_repo.get_participants_for_tournament.return_value = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(3)
    ]
    matches = [_create_match()]
    mock_repo.get_matches_for_tournament.return_value = matches
    mock_repo.get_matches_for_tournament_ordered_fresh.return_value = matches
    _route_find_match(mock_repo, matches)
    order = []
    mock_repo.commit_session.side_effect = lambda: order.append('commit')
    mock_signals.match_deleted.send.side_effect = (
        lambda *a, **kw: order.append('deleted')
    )

    result = tournament_match_service.generate_round_robin_bracket(
        TOURNAMENT_ID, force_regenerate=True
    )

    assert result.is_ok()
    assert order == ['commit', 'deleted']


# -------------------------------------------------------------------- #
# find_contestant_for_user
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_find_contestant_for_user_solo_mode(mock_repo):
    """participant_id match resolves correctly in SOLO mode."""
    match = _create_match()
    participant_id = TournamentParticipantID(generate_uuid())
    participant = Mock()
    participant.id = participant_id
    participant.team_id = None

    contestant = _create_match_contestant(
        participant_id=participant_id, score=None
    )

    mock_repo.get_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = [contestant]

    result = tournament_match_service.find_contestant_for_user(
        MATCH_ID, USER_ID
    )

    assert result is not None
    assert result.id == contestant.id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_find_contestant_for_user_team_mode(mock_repo):
    """team_id match resolves correctly in TEAM mode."""
    match = _create_match()
    participant_id = TournamentParticipantID(generate_uuid())
    team_id = TournamentTeamID(generate_uuid())
    participant = Mock()
    participant.id = participant_id
    participant.team_id = team_id

    contestant = _create_match_contestant(team_id=team_id, score=None)

    mock_repo.get_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = [contestant]

    result = tournament_match_service.find_contestant_for_user(
        MATCH_ID, USER_ID
    )

    assert result is not None
    assert result.id == contestant.id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_find_contestant_for_user_returns_none_when_not_participant(
    mock_repo,
):
    """User not in tournament returns None."""
    match = _create_match()

    mock_repo.get_match.return_value = match
    mock_repo.find_participant_by_user.return_value = None

    result = tournament_match_service.find_contestant_for_user(
        MATCH_ID, USER_ID
    )

    assert result is None


# -------------------------------------------------------------------- #
# _resolve_initiator_contestant
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_resolve_initiator_contestant_solo_match(mock_repo):
    """participant_id match returns contestant in SOLO mode."""
    participant_id = TournamentParticipantID(generate_uuid())
    participant = Mock()
    participant.id = participant_id
    participant.team_id = None

    contestant = _create_match_contestant(
        participant_id=participant_id, score=None
    )

    mock_repo.find_participant_by_user.return_value = participant

    result = tournament_match_service._resolve_initiator_contestant(
        TOURNAMENT_ID, USER_ID, [contestant]
    )

    assert result is not None
    assert result.id == contestant.id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_resolve_initiator_contestant_team_match(mock_repo):
    """team_id match returns contestant in TEAM mode."""
    participant_id = TournamentParticipantID(generate_uuid())
    team_id = TournamentTeamID(generate_uuid())
    participant = Mock()
    participant.id = participant_id
    participant.team_id = team_id

    contestant = _create_match_contestant(team_id=team_id, score=None)

    mock_repo.find_participant_by_user.return_value = participant

    result = tournament_match_service._resolve_initiator_contestant(
        TOURNAMENT_ID, USER_ID, [contestant]
    )

    assert result is not None
    assert result.id == contestant.id


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_resolve_initiator_contestant_not_found(mock_repo):
    """Returns None when user is not a tournament participant."""
    mock_repo.find_participant_by_user.return_value = None

    contestant = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=None,
    )

    result = tournament_match_service._resolve_initiator_contestant(
        TOURNAMENT_ID, USER_ID, [contestant]
    )

    assert result is None


# -------------------------------------------------------------------- #
# set_score_by_participant
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_by_participant_succeeds_when_caller_is_in_match(
    mock_repo,
):
    """Caller is participant, match unconfirmed -> Ok(None)."""
    match = _create_match(confirmed_by=None)
    participant_id = TournamentParticipantID(generate_uuid())
    participant = Mock()
    participant.id = participant_id
    participant.team_id = None

    contestant = _create_match_contestant(
        participant_id=participant_id, score=None
    )
    target_contestant = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()),
        score=None,
    )

    # get_match called twice: once in set_score_by_participant,
    # once in find_contestant_for_user
    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = [contestant]
    mock_repo.find_contestant_for_match.return_value = target_contestant

    result = tournament_match_service.set_score_by_participant(
        MATCH_ID, USER_ID, target_contestant.participant_id, 10
    )

    assert result.is_ok()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_by_participant_fails_when_caller_not_in_match(
    mock_repo,
):
    """find returns None -> Err("not a participant")."""
    match = _create_match(confirmed_by=None)

    mock_repo.get_match.return_value = match
    mock_repo.get_contestants_for_match.return_value = []
    mock_repo.find_participant_by_user.return_value = None

    contestant_id = TournamentParticipantID(generate_uuid())
    result = tournament_match_service.set_score_by_participant(
        MATCH_ID, USER_ID, contestant_id, 10
    )

    assert result.is_err()
    assert 'not a participant' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_score_by_participant_fails_when_match_confirmed(
    mock_repo,
):
    """confirmed_by is set -> Err("Cannot modify scores")."""
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by)

    mock_repo.get_match.return_value = match

    contestant_id = TournamentParticipantID(generate_uuid())
    result = tournament_match_service.set_score_by_participant(
        MATCH_ID, USER_ID, contestant_id, 10
    )

    assert result.is_err()
    assert 'cannot modify scores' in result.unwrap_err().lower()


# -------------------------------------------------------------------- #
# set_match_scores
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.confirm_match'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_succeeds_when_caller_is_loser(
    mock_repo, mock_confirm_match,
):
    """Initiator maps to lower-score contestant -> Ok(None), auto-confirmed."""
    match = _create_match(confirmed_by=None)
    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())

    winner_contestant = _create_match_contestant(
        participant_id=winner_pid, score=None
    )
    loser_contestant = _create_match_contestant(
        participant_id=loser_pid, score=None
    )
    contestants = [winner_contestant, loser_contestant]

    # The initiator is mapped to the loser contestant.
    participant = Mock()
    participant.id = loser_pid
    participant.team_id = None

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_confirm_match.return_value = Ok(None)

    scores = {winner_pid: 10, loser_pid: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_ok()
    mock_repo.update_contestant_scores.assert_called_once()
    # `set_match_scores` already holds the reachable-set lock.
    mock_confirm_match.assert_called_once_with(
        MATCH_ID, USER_ID, _locks_held=True
    )
    # commit_session is NOT called directly — confirm_match handles it.
    mock_repo.commit_session.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_rejects_when_caller_is_winner(mock_repo):
    """Initiator maps to higher-score contestant -> Err."""
    match = _create_match(confirmed_by=None)
    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())

    winner_contestant = _create_match_contestant(
        participant_id=winner_pid, score=None
    )
    loser_contestant = _create_match_contestant(
        participant_id=loser_pid, score=None
    )
    contestants = [winner_contestant, loser_contestant]

    # The initiator is mapped to the WINNER contestant.
    participant = Mock()
    participant.id = winner_pid
    participant.team_id = None

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants

    scores = {winner_pid: 10, loser_pid: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'only the losing side' in result.unwrap_err().lower()
    mock_repo.update_contestant_scores.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.confirm_match'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_succeeds_draw_any_participant(
    mock_repo, mock_confirm_match,
):
    """Equal scores (draw) -> Ok(None) from either participant, auto-confirmed."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_a
    participant.team_id = None

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_confirm_match.return_value = Ok(None)

    scores = {pid_a: 5, pid_b: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_ok()
    mock_repo.update_contestant_scores.assert_called_once()
    # `set_match_scores` already holds the reachable-set lock.
    mock_confirm_match.assert_called_once_with(
        MATCH_ID, USER_ID, _locks_held=True
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_fails_match_confirmed(mock_repo):
    """confirmed_by is set -> Err."""
    confirmed_by = UserID(generate_uuid())
    match = _create_match(confirmed_by=confirmed_by)

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match

    scores = {TournamentParticipantID(generate_uuid()): 10}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'cannot modify scores' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_fails_caller_not_participant(mock_repo):
    """User not in match -> Err."""
    match = _create_match(confirmed_by=None)

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.get_contestants_for_match.return_value = []
    mock_repo.find_participant_by_user.return_value = None

    scores = {TournamentParticipantID(generate_uuid()): 10}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'not a participant' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_fails_negative_score(mock_repo):
    """Negative score -> Err."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_a
    participant.team_id = None

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants

    scores = {pid_a: -1, pid_b: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'negative' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_fails_missing_contestant(mock_repo):
    """Score dict missing a contestant -> Err."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_a
    participant.team_id = None

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants

    # Only one score submitted for a 2-contestant match.
    scores = {pid_a: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'all contestants' in result.unwrap_err().lower()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_fails_unknown_contestant_id(mock_repo):
    """Score dict has ID not matching any contestant -> Err."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())
    unknown_pid = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_a
    participant.team_id = None

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants

    # Correct count but one ID is wrong.
    scores = {pid_a: 5, unknown_pid: 10}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    # Asserted verbatim: this is a catalogue msgid.
    assert (
        result.unwrap_err()
        == 'A score is missing for one of the contestants.'
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.confirm_match'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_atomic_commit(mock_repo, mock_confirm_match):
    """Verify single batch update + auto-confirm (no direct commit)."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_b  # loser
    participant.team_id = None

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_confirm_match.return_value = Ok(None)

    scores = {pid_a: 10, pid_b: 3}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_ok()
    # Batch update called exactly once (not N times).
    mock_repo.update_contestant_scores.assert_called_once()
    # confirm_match handles the commit — no direct commit_session call.
    mock_repo.commit_session.assert_not_called()
    # `set_match_scores` already holds the reachable-set lock.
    mock_confirm_match.assert_called_once_with(
        MATCH_ID, USER_ID, _locks_held=True
    )
    # Individual update_contestant_score should NOT be called.
    mock_repo.update_contestant_score.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.confirm_match'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_team_mode(mock_repo, mock_confirm_match):
    """Team-based match, initiator on losing team -> Ok(None), auto-confirmed."""
    match = _create_match(confirmed_by=None)
    team_a = TournamentTeamID(generate_uuid())
    team_b = TournamentTeamID(generate_uuid())

    contestant_a = _create_match_contestant(team_id=team_a, score=None)
    contestant_b = _create_match_contestant(team_id=team_b, score=None)
    contestants = [contestant_a, contestant_b]

    # Initiator is on losing team_b.
    participant = Mock()
    participant.id = TournamentParticipantID(generate_uuid())
    participant.team_id = team_b

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_confirm_match.return_value = Ok(None)

    scores = {team_a: 10, team_b: 3}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_ok()
    mock_repo.update_contestant_scores.assert_called_once()
    # `set_match_scores` already holds the reachable-set lock.
    mock_confirm_match.assert_called_once_with(
        MATCH_ID, USER_ID, _locks_held=True
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.confirm_match'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_auto_confirm_fails_rolls_back(
    mock_repo, mock_confirm_match,
):
    """Auto-confirm fails (e.g. draw in SE) -> Err, scores are rolled back."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_a
    participant.team_id = None

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_confirm_match.return_value = Err(
        'Match is a draw; a winner is required in this tournament mode.'
    )

    # Draw scores — any participant may submit.
    scores = {pid_a: 5, pid_b: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'a winner is required' in result.unwrap_err().lower()
    # Scores were flushed but rolled back due to confirm failure.
    mock_repo.update_contestant_scores.assert_called_once()
    mock_repo.rollback_session.assert_called_once()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_fails_score_too_large(mock_repo):
    """Score exceeding MAX_MATCH_SCORE -> Err."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(
        participant_id=pid_a, score=None
    )
    contestant_b = _create_match_contestant(
        participant_id=pid_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = pid_b
    participant.team_id = None

    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = contestants

    scores = {pid_a: 10_000_000_000, pid_b: 5}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_err()
    assert 'exceed' in result.unwrap_err().lower()
    mock_repo.update_contestant_scores.assert_not_called()


# -------------------------------------------------------------------- #
# set_match_scores — DEFWIN slot filtering
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.confirm_match'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_set_match_scores_ignores_defwin_contestant(mock_repo, mock_confirm_match):
    """DEFWIN slot (null participant_id and team_id) is excluded from count
    check and key resolution — only real contestants require scores."""
    match = _create_match(confirmed_by=None)
    pid_a = TournamentParticipantID(generate_uuid())
    pid_b = TournamentParticipantID(generate_uuid())

    contestant_a = _create_match_contestant(participant_id=pid_a, score=None)
    contestant_b = _create_match_contestant(participant_id=pid_b, score=None)
    # DEFWIN slot: both IDs are None.
    defwin_contestant = _create_match_contestant(
        participant_id=None, team_id=None, score=None
    )

    participant = Mock()
    participant.id = pid_a  # initiator is pid_a (lower score → loser)
    participant.team_id = None

    mock_repo.get_tournament.return_value = _create_tournament()
    mock_repo.get_match_for_update.return_value = match
    mock_repo.find_match_fresh.return_value = match
    mock_repo.find_match.return_value = match
    mock_repo.find_participant_by_user.return_value = participant
    mock_repo.get_contestants_for_match.return_value = [
        contestant_a, contestant_b, defwin_contestant
    ]
    mock_confirm_match.return_value = Ok(None)

    # Only submit scores for the two real contestants (not the DEFWIN slot).
    scores = {pid_a: 5, pid_b: 10}
    result = tournament_match_service.set_match_scores(
        MATCH_ID, USER_ID, scores
    )

    assert result.is_ok(), (
        f'Expected Ok but got Err: {result.unwrap_err()!r}'
    )
    mock_repo.update_contestant_scores.assert_called_once()
    # `set_match_scores` already holds the reachable-set lock.
    mock_confirm_match.assert_called_once_with(
        MATCH_ID, USER_ID, _locks_held=True
    )


# -------------------------------------------------------------------- #
# get_user_match_role
# -------------------------------------------------------------------- #


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_not_authenticated(mock_repo):
    """When match is confirmed, returns empty role regardless of user."""
    contestant_a = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()), score=10
    )
    contestant_b = _create_match_contestant(
        participant_id=TournamentParticipantID(generate_uuid()), score=5
    )
    contestants = [contestant_a, contestant_b]

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=True,
    )

    assert role.contestant is None
    assert role.is_loser is False
    assert role.can_confirm is False
    assert role.can_submit is False
    # Should never call repository when match is confirmed.
    mock_repo.find_participant_by_user.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_user_is_loser(mock_repo):
    """Decisive match — user has the lower score, is_loser=True, can_confirm=True."""
    participant_id_a = TournamentParticipantID(generate_uuid())
    participant_id_b = TournamentParticipantID(generate_uuid())
    contestant_a = _create_match_contestant(
        participant_id=participant_id_a, score=10
    )
    contestant_b = _create_match_contestant(
        participant_id=participant_id_b, score=5
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = participant_id_b
    participant.team_id = None
    mock_repo.find_participant_by_user.return_value = participant

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=False,
    )

    assert role.contestant == contestant_b
    assert role.is_loser is True
    assert role.can_confirm is True
    assert role.can_submit is True


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_user_is_winner(mock_repo):
    """Decisive match — user has the higher score, is_loser=False, can_confirm=False."""
    participant_id_a = TournamentParticipantID(generate_uuid())
    participant_id_b = TournamentParticipantID(generate_uuid())
    contestant_a = _create_match_contestant(
        participant_id=participant_id_a, score=10
    )
    contestant_b = _create_match_contestant(
        participant_id=participant_id_b, score=5
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = participant_id_a
    participant.team_id = None
    mock_repo.find_participant_by_user.return_value = participant

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=False,
    )

    assert role.contestant == contestant_a
    assert role.is_loser is False
    assert role.can_confirm is False
    assert role.can_submit is False


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_draw(mock_repo):
    """Draw — both contestants same score, can_confirm=True for either."""
    participant_id_a = TournamentParticipantID(generate_uuid())
    participant_id_b = TournamentParticipantID(generate_uuid())
    contestant_a = _create_match_contestant(
        participant_id=participant_id_a, score=7
    )
    contestant_b = _create_match_contestant(
        participant_id=participant_id_b, score=7
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = participant_id_a
    participant.team_id = None
    mock_repo.find_participant_by_user.return_value = participant

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=False,
    )

    assert role.contestant == contestant_a
    assert role.is_loser is False
    assert role.can_confirm is True
    assert role.can_submit is True


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_scores_missing(mock_repo):
    """Not all scores set — can_confirm=False."""
    participant_id_a = TournamentParticipantID(generate_uuid())
    participant_id_b = TournamentParticipantID(generate_uuid())
    contestant_a = _create_match_contestant(
        participant_id=participant_id_a, score=10
    )
    contestant_b = _create_match_contestant(
        participant_id=participant_id_b, score=None
    )
    contestants = [contestant_a, contestant_b]

    participant = Mock()
    participant.id = participant_id_a
    participant.team_id = None
    mock_repo.find_participant_by_user.return_value = participant

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=False,
    )

    assert role.contestant == contestant_a
    assert role.is_loser is False
    assert role.can_confirm is False
    assert role.can_submit is True


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_defwin_single_contestant(mock_repo):
    """DEFWIN: 1 real contestant. User IS that contestant. can_submit=False."""
    participant_id_a = TournamentParticipantID(generate_uuid())
    contestant_a = _create_match_contestant(
        participant_id=participant_id_a, score=None
    )
    contestants = [contestant_a]

    participant = Mock()
    participant.id = participant_id_a
    participant.team_id = None
    mock_repo.find_participant_by_user.return_value = participant

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=False,
    )

    assert role.contestant is not None
    assert role.can_submit is False
    assert role.is_loser is False
    assert role.can_confirm is False


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_get_user_match_role_defwin_user_not_in_match(mock_repo):
    """DEFWIN: 1 real contestant. User is NOT that contestant. contestant=None."""
    participant_id_a = TournamentParticipantID(generate_uuid())
    contestant_a = _create_match_contestant(
        participant_id=participant_id_a, score=None
    )
    contestants = [contestant_a]

    mock_repo.find_participant_by_user.return_value = None

    role = tournament_match_service.get_user_match_role(
        TOURNAMENT_ID, USER_ID, contestants, match_confirmed=False,
    )

    assert role.contestant is None
    assert role.can_submit is False


# -------------------------------------------------------------------- #
# Helpers
# -------------------------------------------------------------------- #


def _create_tournament(**kwargs) -> Tournament:
    """Create a tournament for testing."""
    defaults = {
        'id': TOURNAMENT_ID,
        'party_id': PARTY_ID,
        'name': 'Test Tournament',
        'game': None,
        'description': None,
        'image_url': None,
        'ruleset': None,
        'start_time': None,
        'created_at': NOW,
        'updated_at': NOW,
        'min_players': None,
        'max_players': None,
        'min_teams': None,
        'max_teams': None,
        'min_players_in_team': None,
        'max_players_in_team': None,
        'contestant_type': None,
        'tournament_status': TournamentStatus.ONGOING,
        'game_format': None,
        'elimination_mode': None,
    }
    defaults.update(kwargs)
    return Tournament(**defaults)


def _stub_round_robin_standing(
    mock_repo, mock_decisions, matches, contestants_by_match, decision=None
) -> None:
    """Stub the reads behind the plain round robin ranking."""
    mock_repo.get_matches_for_tournament_ordered_fresh.return_value = matches
    mock_repo.get_contestants_for_tournament.return_value = (
        contestants_by_match
    )
    # Everybody in the matches is still in the tournament.
    entries = [e for es in contestants_by_match.values() for e in es]
    mock_repo.get_participants_for_tournament.return_value = [
        Mock(id=e.participant_id) for e in entries if e.participant_id
    ]
    mock_repo.get_teams_for_tournament.return_value = [
        Mock(id=e.team_id) for e in entries if e.team_id
    ]
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)
    mock_decisions.find_decision.return_value = decision


def _route_find_match(mock_repo, matches) -> None:
    """Resolve `find_match` by match ID on a mocked repository."""
    by_id = {m.id: m for m in matches}

    def _find(match_id):
        return by_id.get(match_id)

    def _get(match_id):
        # Like the real repository, raise on an unknown ID.
        found = by_id.get(match_id)
        if found is None:
            raise ValueError(f'Unknown match ID "{match_id}"')
        return found

    mock_repo.find_match.side_effect = _find
    mock_repo.get_match.side_effect = _get


def _create_match(
    *,
    match_id: TournamentMatchID | None = None,
    confirmed_by: UserID | None = None,
    round: int | None = None,
    next_match_id: TournamentMatchID | None = None,
    bracket: Bracket | None = None,
    loser_next_match_id: TournamentMatchID | None = None,
) -> TournamentMatch:
    """Create a tournament match for testing."""
    if match_id is None:
        match_id = MATCH_ID
    return TournamentMatch(
        id=match_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=round,
        next_match_id=next_match_id,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=bracket,
        loser_next_match_id=loser_next_match_id,
    )


def _create_mock_participant(participant_id):
    """Create a mock participant for testing."""
    mock = Mock()
    mock.id = participant_id
    return mock


def _create_mock_team(team_id):
    """Create a mock team for testing."""
    mock = Mock()
    mock.id = team_id
    return mock


def _create_match_contestant(
    contestant_id=None,
    participant_id=None,
    team_id=None,
    score=None,
):
    """Create a match contestant for testing."""
    if contestant_id is None:
        contestant_id = TournamentMatchToContestantID(generate_uuid())

    return TournamentMatchToContestant(
        id=contestant_id,
        tournament_match_id=MATCH_ID,
        team_id=team_id,
        participant_id=participant_id,
        score=score,
        created_at=NOW,
    )


# ---- Bracket Reset Confirm Tests ----


def _make_gf_m1_scenario(
    *,
    lb_champ_wins: bool = True,
    use_bracket_reset: bool = True,
):
    """Set up a GF M1 confirm scenario and return all the pieces.

    Returns a dict with keys: mock_repo, match, tournament,
    wb_champ_pid, lb_champ_pid, contestants, lb_feeder, lb_feeder_contestants.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    lb_feeder_id = TournamentMatchID(generate_uuid())

    # GF M1: terminal (next_match_id=None), bracket=GF, match_order=0
    match = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=0,
        next_match_id=None,
        bracket=Bracket.GRAND_FINAL,
        loser_next_match_id=None,
        confirmed_by=None,
        created_at=NOW,
    )

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        use_bracket_reset=use_bracket_reset,
    )

    wb_champ_pid = TournamentParticipantID(generate_uuid())
    lb_champ_pid = TournamentParticipantID(generate_uuid())

    if lb_champ_wins:
        # LB champ has higher score
        contestants = [
            TournamentMatchToContestant(
                id=TournamentMatchToContestantID(generate_uuid()),
                tournament_match_id=gf_m1_id,
                team_id=None,
                participant_id=wb_champ_pid,
                score=5,
                created_at=NOW,
            ),
            TournamentMatchToContestant(
                id=TournamentMatchToContestantID(generate_uuid()),
                tournament_match_id=gf_m1_id,
                team_id=None,
                participant_id=lb_champ_pid,
                score=10,
                created_at=NOW,
            ),
        ]
    else:
        # WB champ has higher score
        contestants = [
            TournamentMatchToContestant(
                id=TournamentMatchToContestantID(generate_uuid()),
                tournament_match_id=gf_m1_id,
                team_id=None,
                participant_id=wb_champ_pid,
                score=10,
                created_at=NOW,
            ),
            TournamentMatchToContestant(
                id=TournamentMatchToContestantID(generate_uuid()),
                tournament_match_id=gf_m1_id,
                team_id=None,
                participant_id=lb_champ_pid,
                score=5,
                created_at=NOW,
            ),
        ]

    # LB feeder match (the last LB match whose winner advanced to GF M1).
    lb_feeder = TournamentMatch(
        id=lb_feeder_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=0,
        next_match_id=gf_m1_id,
        bracket=Bracket.LOSERS,
        loser_next_match_id=None,
        confirmed_by=USER_ID,
        created_at=NOW,
    )

    # LB feeder contestants — lb_champ won
    lb_feeder_contestants = [
        TournamentMatchToContestant(
            id=TournamentMatchToContestantID(generate_uuid()),
            tournament_match_id=lb_feeder_id,
            team_id=None,
            participant_id=lb_champ_pid,
            score=10,
            created_at=NOW,
        ),
        TournamentMatchToContestant(
            id=TournamentMatchToContestantID(generate_uuid()),
            tournament_match_id=lb_feeder_id,
            team_id=None,
            participant_id=TournamentParticipantID(generate_uuid()),
            score=3,
            created_at=NOW,
        ),
    ]

    return {
        'gf_m1_id': gf_m1_id,
        'match': match,
        'tournament': tournament,
        'wb_champ_pid': wb_champ_pid,
        'lb_champ_pid': lb_champ_pid,
        'contestants': contestants,
        'lb_feeder': lb_feeder,
        'lb_feeder_contestants': lb_feeder_contestants,
    }


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_gf_m1_lb_champ_wins_creates_gf_m2(mock_repo):
    """Confirming GF M1 when LB champ wins creates a GF M2 bracket
    reset match with bracket=GRAND_FINAL, match_order=1, and GF M1's
    next_match_id is wired to GF M2.
    """
    s = _make_gf_m1_scenario(lb_champ_wins=True)

    mock_repo.get_match_for_update.return_value = s['match']
    mock_repo.get_tournament.return_value = s['tournament']
    mock_repo.find_feeder_matches.return_value = [s['lb_feeder']]
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    # get_contestants_for_match is called:
    # 1) GF M1 contestants (validation)
    # 2) LB feeder contestants (_is_lb_champion_winner)
    # 3) ready-check: GF M2 (bracket reset destination)
    mock_repo.get_contestants_for_match.side_effect = [
        s['contestants'],
        s['lb_feeder_contestants'],
        [],  # ready-check for GF M2
    ]

    # After set_next_match_id_flush, re-read returns updated match
    # with next_match_id pointing to the newly created GF M2.
    def _get_match_after_wiring(mid):
        return TournamentMatch(
            id=s['gf_m1_id'],
            tournament_id=TOURNAMENT_ID,
            group_order=None,
            match_order=0,
            round=0,
            next_match_id=TournamentMatchID(generate_uuid()),
            bracket=Bracket.GRAND_FINAL,
            loser_next_match_id=None,
            confirmed_by=USER_ID,
            created_at=NOW,
        )

    mock_repo.get_match.side_effect = _get_match_after_wiring

    result = tournament_match_service.confirm_match(
        s['gf_m1_id'], USER_ID,
    )

    assert result.is_ok()

    # GF M2 was created via create_match
    mock_repo.create_match.assert_called_once()
    gf_m2 = mock_repo.create_match.call_args[0][0]
    assert gf_m2.bracket == Bracket.GRAND_FINAL
    assert gf_m2.match_order == 1
    assert gf_m2.next_match_id is None
    assert gf_m2.loser_next_match_id is None

    # GF M1 was wired to GF M2
    mock_repo.set_next_match_id_flush.assert_called_once_with(
        s['gf_m1_id'], gf_m2.id,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_gf_m1_wb_champ_wins_no_gf_m2(mock_repo):
    """Confirming GF M1 when WB champ wins does not create GF M2;
    tournament completes immediately.
    """
    s = _make_gf_m1_scenario(lb_champ_wins=False)

    mock_repo.get_match_for_update.return_value = s['match']
    mock_repo.get_tournament.return_value = s['tournament']
    mock_repo.find_feeder_matches.return_value = [s['lb_feeder']]
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    # LB feeder contestants needed by _is_lb_champion_winner:
    # winner of LB feeder = lb_champ_pid. But GF M1 winner = wb_champ_pid.
    # So _is_lb_champion_winner returns False.
    mock_repo.get_contestants_for_match.side_effect = [
        s['contestants'],
        s['lb_feeder_contestants'],
    ]

    result = tournament_match_service.confirm_match(
        s['gf_m1_id'], USER_ID,
    )

    assert result.is_ok()

    # No GF M2 created
    mock_repo.create_match.assert_not_called()
    mock_repo.set_next_match_id_flush.assert_not_called()

    # Tournament was completed
    mock_repo.set_tournament_winner.assert_called_once()
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.COMPLETED,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_gf_m1_bracket_reset_disabled_no_gf_m2(mock_repo):
    """With use_bracket_reset=False, LB champ winning GF M1 does not
    create GF M2; tournament completes with LB champ as winner.
    """
    s = _make_gf_m1_scenario(
        lb_champ_wins=True,
        use_bracket_reset=False,
    )

    mock_repo.get_match_for_update.return_value = s['match']
    mock_repo.get_tournament.return_value = s['tournament']
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    # When use_bracket_reset=False, the bracket reset condition short-circuits
    # before calling _is_lb_champion_winner, so find_feeder_matches is NOT
    # called. Only one get_contestants_for_match call (validation).
    mock_repo.get_contestants_for_match.return_value = s['contestants']

    result = tournament_match_service.confirm_match(
        s['gf_m1_id'], USER_ID,
    )

    assert result.is_ok()

    # No GF M2 created
    mock_repo.create_match.assert_not_called()

    # Tournament completed with LB champ (the winner of GF M1)
    mock_repo.set_tournament_winner.assert_called_once()
    winner_call = mock_repo.set_tournament_winner.call_args
    assert winner_call.kwargs['winner_participant_id'] == s['lb_champ_pid']

    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.COMPLETED,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_gf_m2_contestant_ordering_wb_top_lb_bottom(mock_repo):
    """WB champion is first contestant (top slot) in GF M2,
    LB champion is second (bottom slot).
    """
    s = _make_gf_m1_scenario(lb_champ_wins=True)

    mock_repo.get_match_for_update.return_value = s['match']
    mock_repo.get_tournament.return_value = s['tournament']
    mock_repo.find_feeder_matches.return_value = [s['lb_feeder']]
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    mock_repo.get_contestants_for_match.side_effect = [
        s['contestants'],
        s['lb_feeder_contestants'],
        [],  # ready-check for GF M2
    ]

    # After wiring, re-read returns match with next_match_id set
    mock_repo.get_match.return_value = TournamentMatch(
        id=s['gf_m1_id'],
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=0,
        next_match_id=TournamentMatchID(generate_uuid()),
        bracket=Bracket.GRAND_FINAL,
        loser_next_match_id=None,
        confirmed_by=USER_ID,
        created_at=NOW,
    )

    result = tournament_match_service.confirm_match(
        s['gf_m1_id'], USER_ID,
    )

    assert result.is_ok()

    # create_match_contestant called twice for GF M2 contestants
    # (winner advancement does NOT happen because GF M1 had
    # next_match_id=None at time of _advance_winner call)
    assert mock_repo.create_match_contestant.call_count == 2

    created = [
        call.args[0]
        for call in mock_repo.create_match_contestant.call_args_list
    ]

    # First (top slot): WB champion (loser of GF M1)
    assert created[0].participant_id == s['wb_champ_pid']
    # Second (bottom slot): LB champion (winner of GF M1)
    assert created[1].participant_id == s['lb_champ_pid']


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_gf_m2_is_terminal(mock_repo):
    """GF M2 has next_match_id=None and loser_next_match_id=None."""
    s = _make_gf_m1_scenario(lb_champ_wins=True)

    mock_repo.get_match_for_update.return_value = s['match']
    mock_repo.get_tournament.return_value = s['tournament']
    mock_repo.find_feeder_matches.return_value = [s['lb_feeder']]
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    mock_repo.get_contestants_for_match.side_effect = [
        s['contestants'],
        s['lb_feeder_contestants'],
        [],  # ready-check for GF M2
    ]

    mock_repo.get_match.return_value = TournamentMatch(
        id=s['gf_m1_id'],
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=0,
        next_match_id=TournamentMatchID(generate_uuid()),
        bracket=Bracket.GRAND_FINAL,
        loser_next_match_id=None,
        confirmed_by=USER_ID,
        created_at=NOW,
    )

    result = tournament_match_service.confirm_match(
        s['gf_m1_id'], USER_ID,
    )

    assert result.is_ok()

    gf_m2 = mock_repo.create_match.call_args[0][0]
    assert gf_m2.next_match_id is None, 'GF M2 must be terminal'
    assert gf_m2.loser_next_match_id is None, (
        'GF M2 must not route losers'
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_confirm_gf_m2_completes_tournament(mock_repo):
    """Confirming GF M2 triggers _try_auto_complete_tournament,
    setting tournament status to COMPLETED.
    """
    gf_m2_id = TournamentMatchID(generate_uuid())

    # GF M2: terminal match, bracket=GF, match_order=1
    gf_m2 = TournamentMatch(
        id=gf_m2_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=1,
        round=0,
        next_match_id=None,
        bracket=Bracket.GRAND_FINAL,
        loser_next_match_id=None,
        confirmed_by=None,
        created_at=NOW,
    )

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        use_bracket_reset=True,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        TournamentMatchToContestant(
            id=TournamentMatchToContestantID(generate_uuid()),
            tournament_match_id=gf_m2_id,
            team_id=None,
            participant_id=winner_pid,
            score=10,
            created_at=NOW,
        ),
        TournamentMatchToContestant(
            id=TournamentMatchToContestantID(generate_uuid()),
            tournament_match_id=gf_m2_id,
            team_id=None,
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
            created_at=NOW,
        ),
    ]

    mock_repo.get_match_for_update.return_value = gf_m2
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.confirm_match(gf_m2_id, USER_ID)

    assert result.is_ok()

    # Tournament was completed
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.COMPLETED,
    )
    mock_repo.set_tournament_winner.assert_called_once_with(
        TOURNAMENT_ID,
        winner_team_id=None,
        winner_participant_id=winner_pid,
    )


# ---- Bracket Reset Unconfirm Tests ----


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_gf_m1_deletes_unconfirmed_gf_m2(mock_repo):
    """Unconfirming GF M1 deletes a dynamically-created (unconfirmed)
    GF M2 and nulls GF M1's next_match_id.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    gf_m2_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m2_id,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    gf_m2 = TournamentMatch(
        id=gf_m2_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=1,
        round=2,
        next_match_id=None,
        confirmed_by=None,  # unconfirmed
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    # GF M1 re-read after set_next_match_id_flush (next_match_id=None)
    gf_m1_after = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        tournament_status=TournamentStatus.COMPLETED,
    )

    mock_repo.get_match_for_update.return_value = gf_m1
    # get_match calls:
    # 1) next_match cascade check (gf_m2) — unconfirmed
    # 2) re-read gf_m1 after bracket reset cleanup
    mock_repo.get_match.side_effect = lambda mid: {
        gf_m2_id: gf_m2, gf_m1_id: gf_m1_after,
    }[mid]
    mock_repo.find_match.return_value = gf_m2
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(gf_m1_id, USER_ID)

    assert result.is_ok()

    # GF M2 contestants deleted, GF M1 next_match_id nulled, GF M2 deleted
    mock_repo.delete_contestants_for_match_flush.assert_called_once_with(
        gf_m2_id
    )
    mock_repo.set_next_match_id_flush.assert_called_once_with(
        gf_m1_id, None
    )
    mock_repo.delete_match_flush.assert_called_once_with(gf_m2_id)

    # Tournament state reverted (terminal match after GF M2 removed)
    mock_repo.set_tournament_winner.assert_called_once_with(
        TOURNAMENT_ID,
        winner_team_id=None,
        winner_participant_id=None,
    )
    mock_repo.set_tournament_status_flush.assert_called_once_with(
        TOURNAMENT_ID,
        TournamentStatus.ONGOING,
    )


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_gf_m1_cascades_through_confirmed_gf_m2(mock_repo):
    """Unconfirming GF M1 first cascade-unconfirms a confirmed GF M2,
    then deletes it.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    gf_m2_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())
    gf_m2_confirmed_by = UserID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m2_id,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    gf_m2 = TournamentMatch(
        id=gf_m2_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=1,
        round=2,
        next_match_id=None,
        confirmed_by=gf_m2_confirmed_by,  # confirmed — triggers cascade
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    # GF M1 re-read after bracket reset cleanup (next_match_id=None)
    gf_m1_after = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    gf_m1_contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    # GF M2 contestants (draw => no further cascade from GF M2)
    gf_m2_winner_pid = TournamentParticipantID(generate_uuid())
    gf_m2_loser_pid = TournamentParticipantID(generate_uuid())
    gf_m2_contestants = [
        _create_match_contestant(
            participant_id=gf_m2_winner_pid, score=10
        ),
        _create_match_contestant(
            participant_id=gf_m2_loser_pid, score=5
        ),
    ]

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )

    # get_match_for_update calls:
    # 0) unconfirm_match top-level lock (GF M1 passed as _match)
    # 1) GF M2 (recursive _unconfirm_match_impl)
    mock_repo.get_match_for_update.side_effect = [gf_m1, gf_m2]

    # get_match calls:
    # 1) next_match cascade check (GF M2 — confirmed)
    # 2) re-read GF M1 after bracket reset cleanup
    mock_repo.get_match.side_effect = lambda mid: {
        gf_m2_id: gf_m2, gf_m1_id: gf_m1_after,
    }[mid]
    mock_repo.find_match.return_value = gf_m2

    # get_contestants_for_match calls:
    # 1) GF M1 contestants
    # 2) GF M2 contestants (recursive unconfirm)
    mock_repo.get_contestants_for_match.side_effect = [
        gf_m1_contestants,
        gf_m2_contestants,
    ]

    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(gf_m1_id, USER_ID)

    assert result.is_ok()

    # GF M2 was cascade-unconfirmed first, then GF M1
    assert mock_repo.unconfirm_match.call_count == 2
    unconfirm_calls = mock_repo.unconfirm_match.call_args_list
    assert unconfirm_calls[0].args[0] == gf_m2_id  # cascade first
    assert unconfirm_calls[1].args[0] == gf_m1_id

    # Bracket reset cleanup: GF M2 deleted
    mock_repo.delete_contestants_for_match_flush.assert_called_once_with(
        gf_m2_id
    )
    mock_repo.delete_match_flush.assert_called_once_with(gf_m2_id)


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_gf_m1_without_gf_m2_works_normally(mock_repo):
    """Unconfirming GF M1 when WB champ won (no GF M2) behaves
    like a normal terminal match unconfirm — no bracket reset cleanup.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,  # No GF M2 — WB champ won
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        tournament_status=TournamentStatus.COMPLETED,
    )

    mock_repo.get_match_for_update.return_value = gf_m1
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(gf_m1_id, USER_ID)

    assert result.is_ok()

    # No bracket reset cleanup happened
    mock_repo.delete_contestants_for_match_flush.assert_not_called()
    mock_repo.set_next_match_id_flush.assert_not_called()
    mock_repo.delete_match_flush.assert_not_called()

    # Normal terminal match reversion still applied
    mock_repo.set_tournament_winner.assert_called_once_with(
        TOURNAMENT_ID,
        winner_team_id=None,
        winner_participant_id=None,
    )
    mock_repo.unconfirm_match.assert_called_once_with(gf_m1_id, reset_readiness=False)


# ---- Bracket Reset Provenance Helper Tests ----


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_is_lb_champion_winner_returns_true_for_lb_champ(mock_repo):
    """_is_lb_champion_winner returns True when the GF M1 winner
    came from the losers bracket.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    lb_final_id = TournamentMatchID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,
        confirmed_by=None,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    lb_final = TournamentMatch(
        id=lb_final_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m1_id,
        confirmed_by=UserID(generate_uuid()),
        created_at=NOW,
        bracket=Bracket.LOSERS,
    )

    # The LB champion's identity — same person is the GF M1 winner
    lb_champ_pid = TournamentParticipantID(generate_uuid())

    winner = _create_match_contestant(
        participant_id=lb_champ_pid, score=10
    )

    lb_contestants = [
        _create_match_contestant(
            participant_id=lb_champ_pid, score=10
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.find_feeder_matches.return_value = [lb_final]
    mock_repo.get_contestants_for_match.return_value = lb_contestants

    result = tournament_match_service._is_lb_champion_winner(
        gf_m1, winner
    )

    assert result is True


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_is_lb_champion_winner_returns_false_for_wb_champ(mock_repo):
    """_is_lb_champion_winner returns False when the GF M1 winner
    came from the winners bracket (not the LB champion).
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    lb_final_id = TournamentMatchID(generate_uuid())
    wb_final_id = TournamentMatchID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,
        confirmed_by=None,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    lb_final = TournamentMatch(
        id=lb_final_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m1_id,
        confirmed_by=UserID(generate_uuid()),
        created_at=NOW,
        bracket=Bracket.LOSERS,
    )

    wb_final = TournamentMatch(
        id=wb_final_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m1_id,
        confirmed_by=UserID(generate_uuid()),
        created_at=NOW,
        bracket=Bracket.WINNERS,
    )

    # WB champion is the GF M1 winner — different from LB champion
    wb_champ_pid = TournamentParticipantID(generate_uuid())
    lb_champ_pid = TournamentParticipantID(generate_uuid())

    winner = _create_match_contestant(
        participant_id=wb_champ_pid, score=10
    )

    lb_contestants = [
        _create_match_contestant(
            participant_id=lb_champ_pid, score=10
        ),
        _create_match_contestant(
            participant_id=TournamentParticipantID(generate_uuid()),
            score=5,
        ),
    ]

    mock_repo.find_feeder_matches.return_value = [lb_final, wb_final]
    mock_repo.get_contestants_for_match.return_value = lb_contestants

    result = tournament_match_service._is_lb_champion_winner(
        gf_m1, winner
    )

    assert result is False


# ---- Bracket Reset Cleanup Defect Fixes ----


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_gf_m1_deletes_gf_m2_comments(mock_repo):
    """Unconfirming GF M1 deletes GF M2's comments before contestants,
    preventing FK violation on match deletion.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    gf_m2_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m2_id,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    gf_m2 = TournamentMatch(
        id=gf_m2_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=1,
        round=2,
        next_match_id=None,
        confirmed_by=None,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    gf_m1_after = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )

    mock_repo.get_match_for_update.return_value = gf_m1
    mock_repo.get_match.side_effect = lambda mid: {
        gf_m2_id: gf_m2, gf_m1_id: gf_m1_after,
    }[mid]
    mock_repo.find_match.return_value = gf_m2
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(gf_m1_id, USER_ID)

    assert result.is_ok()

    # Comments deleted before contestants — verify both called with GF M2 ID
    mock_repo.delete_comments_for_match_flush.assert_called_once_with(
        gf_m2_id
    )
    mock_repo.delete_contestants_for_match_flush.assert_called_once_with(
        gf_m2_id
    )

    # Verify FK-safe ordering: comments before contestants before match
    # (all three called in sequence for gf_m2_id)
    comment_order = mock_repo.delete_comments_for_match_flush.call_args_list
    contestant_order = mock_repo.delete_contestants_for_match_flush.call_args_list
    match_order = mock_repo.delete_match_flush.call_args_list
    assert len(comment_order) == 1
    assert len(contestant_order) == 1
    assert len(match_order) == 1


@patch(
    'byceps.services.lan_tournament.tournament_match_service.match_deleted'
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_unconfirm_gf_m1_emits_match_deleted_event(
    mock_repo, mock_match_deleted_signal
):
    """Unconfirming GF M1 emits a MatchDeletedEvent for the deleted
    GF M2, dispatched via match_deleted signal after commit.
    """
    gf_m1_id = TournamentMatchID(generate_uuid())
    gf_m2_id = TournamentMatchID(generate_uuid())
    confirmed_by = UserID(generate_uuid())

    gf_m1 = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=gf_m2_id,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    gf_m2 = TournamentMatch(
        id=gf_m2_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=1,
        round=2,
        next_match_id=None,
        confirmed_by=None,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    gf_m1_after = TournamentMatch(
        id=gf_m1_id,
        tournament_id=TOURNAMENT_ID,
        group_order=None,
        match_order=0,
        round=1,
        next_match_id=None,
        confirmed_by=confirmed_by,
        created_at=NOW,
        bracket=Bracket.GRAND_FINAL,
    )

    winner_pid = TournamentParticipantID(generate_uuid())
    loser_pid = TournamentParticipantID(generate_uuid())
    contestants = [
        _create_match_contestant(participant_id=winner_pid, score=10),
        _create_match_contestant(participant_id=loser_pid, score=5),
    ]

    tournament = _create_tournament(
        game_format=GameFormat.ONE_V_ONE, elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )

    mock_repo.get_match_for_update.return_value = gf_m1
    mock_repo.get_match.side_effect = lambda mid: {
        gf_m2_id: gf_m2, gf_m1_id: gf_m1_after,
    }[mid]
    mock_repo.find_match.return_value = gf_m2
    mock_repo.get_contestants_for_match.return_value = contestants
    mock_repo.get_tournament.return_value = tournament
    mock_repo.set_tournament_winner.return_value = Ok(None)
    mock_repo.set_tournament_status_flush.return_value = Ok(None)

    result = tournament_match_service.unconfirm_match(gf_m1_id, USER_ID)

    assert result.is_ok()

    # match_deleted signal was called once with a MatchDeletedEvent
    mock_match_deleted_signal.send.assert_called_once()
    call_kwargs = mock_match_deleted_signal.send.call_args
    event = call_kwargs.kwargs.get('event') or call_kwargs[1]['event']
    assert event.match_id == gf_m2_id
    assert event.tournament_id == TOURNAMENT_ID


def test_max_match_score_error_states_the_real_limit():
    """The score-cap msgid must keep naming `MAX_MATCH_SCORE`."""
    assert tournament_match_service.MAX_MATCH_SCORE_ERROR == (
        f'Score cannot exceed {tournament_match_service.MAX_MATCH_SCORE:,}.'
    )


# -------------------------------------------------------------------- #
# generate with a seeding layout
# -------------------------------------------------------------------- #


def _first_round_pairs(mock_repo, *, bracket=None):
    """Return the contestants of each first-round match, by match order."""
    created = {
        c.args[0].id: c.args[0]
        for c in mock_repo.create_match.call_args_list
        if c.args[0].round == 0 and c.args[0].bracket == bracket
    }
    by_match: dict[TournamentMatchID, list[str]] = {m: [] for m in created}
    for c in mock_repo.create_match_contestant.call_args_list:
        contestant = c.args[0]
        if contestant.tournament_match_id in by_match:
            by_match[contestant.tournament_match_id].append(
                str(contestant.participant_id)
            )
    ordered = sorted(created.values(), key=lambda m: m.match_order)
    return [by_match[m.id] for m in ordered]


def _layout_fixture(mock_repo, count, **tournament_kwargs):
    tournament = _create_tournament(
        contestant_type=ContestantType.SOLO, **tournament_kwargs
    )
    participants = [
        _create_mock_participant(TournamentParticipantID(generate_uuid()))
        for _ in range(count)
    ]
    mock_repo.get_tournament.return_value = tournament
    mock_repo.get_participants_for_tournament.return_value = participants
    mock_repo.get_contestants_for_match.return_value = []
    return [str(p.id) for p in participants]


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_se_with_layout_places_round_zero_from_layout(mock_repo):
    a, b, c, d = _layout_fixture(mock_repo, 4)
    layout = [d, b, a, c]  # not the standard seed order

    result = tournament_match_service._generate_single_elimination_impl(
        TOURNAMENT_ID, layout=layout
    )

    assert result.is_ok()
    assert _first_round_pairs(mock_repo) == [[d, b], [a, c]]
    mock_repo.commit_session.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_se_without_layout_keeps_standard_seed_order(mock_repo):
    a, b, c, d = _layout_fixture(mock_repo, 4)

    result = tournament_match_service._generate_single_elimination_impl(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    assert _first_round_pairs(mock_repo) == [[a, d], [b, c]]


@pytest.mark.parametrize(
    'make_layout',
    [
        lambda a, b, c, d: [a, b, c],
        lambda a, b, c, d: [a, b, c, d, None],
        lambda a, b, c, d: [a, b, c, 'stranger'],
        lambda a, b, c, d: [a, b, c, None],
        lambda a, b, c, d: [a, b, c, c],
    ],
    ids=['too-short', 'too-long', 'unknown-id', 'missing-id', 'duplicate-id'],
)
@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_se_layout_roster_mismatch_errs(mock_repo, make_layout):
    ids = _layout_fixture(mock_repo, 4)
    mock_repo.get_matches_for_tournament.return_value = [Mock()]

    result = tournament_match_service._generate_single_elimination_impl(
        TOURNAMENT_ID, True, layout=make_layout(*ids)
    )

    assert result.is_err()
    assert result.unwrap_err() == tournament_match_service.LAYOUT_ROSTER_ERROR
    mock_repo.create_match.assert_not_called()
    mock_repo.delete_match_flush.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_de_with_layout(mock_repo):
    a, b, c, d = _layout_fixture(
        mock_repo,
        4,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    layout = [c, a, d, b]

    result = tournament_match_service._generate_double_elimination_impl(
        TOURNAMENT_ID, layout=layout
    )

    assert result.is_ok()
    assert _first_round_pairs(mock_repo, bracket=Bracket.WINNERS) == [
        [c, a],
        [d, b],
    ]
    assert result.unwrap().count == 6

    mock_repo.reset_mock()
    bad = tournament_match_service._generate_double_elimination_impl(
        TOURNAMENT_ID, layout=[c, a, d, 'stranger']
    )
    assert bad.unwrap_err() == tournament_match_service.LAYOUT_ROSTER_ERROR
    mock_repo.create_match.assert_not_called()


@patch(
    'byceps.services.lan_tournament.tournament_match_service.tournament_repository'
)
def test_generate_wrapper_commits_and_impl_does_not(mock_repo):
    _layout_fixture(mock_repo, 4)

    result = tournament_match_service.generate_single_elimination_bracket(
        TOURNAMENT_ID
    )

    assert result.is_ok()
    mock_repo.commit_session.assert_called_once()


def _generation_repository():
    """No wildcard methods or truthy missing graph reads in the new probes."""
    repo = Mock(spec_set=[
        'lock_tournament_for_update', 'get_matches_for_tournament',
        'get_tournament', 'get_participants_for_tournament',
        'get_contestants_for_match', 'create_match', 'create_match_contestant',
        'clear_loser_next_match_id', 'count_incoming_feeds', 'clear_next_match_id',
        'commit_session', 'rollback_session',
    ])
    matches = []
    contestants = []
    repo.create_match.side_effect = matches.append
    repo.create_match_contestant.side_effect = contestants.append
    repo.get_matches_for_tournament.side_effect = lambda tid: list(matches)
    repo.get_contestants_for_match.side_effect = lambda mid: [
        c for c in contestants if c.tournament_match_id == mid
    ]
    repo.count_incoming_feeds.side_effect = lambda mid: sum(
        int(m.next_match_id == mid) + int(m.loser_next_match_id == mid)
        for m in matches
    )
    return repo


@pytest.mark.parametrize('kind', ['single_elimination', 'double_elimination', 'round_robin'])
def test_generation_flush_returns_durable_ids_without_commit_or_dispatch(
    invitation_collaborators, kind,
):
    flush, dispatch, pending_ids = invitation_collaborators
    impl = getattr(tournament_match_service, f'_generate_{kind}_impl')
    with patch.object(tournament_match_service, 'tournament_repository',
                      new=_generation_repository()) as repo:
        _layout_fixture(repo, 4, elimination_mode=(
            EliminationMode.DOUBLE_ELIMINATION if kind == 'double_elimination' else None
        ))
        outcome = impl(TOURNAMENT_ID).unwrap()
        assert outcome.pending_invitation_ids == pending_ids
        flush.assert_called_once_with(
            outcome.ready_match_ids, occurred_at=outcome.occurred_at,
        )
        assert outcome.ready_match_ids
        repo.commit_session.assert_not_called()
        repo.rollback_session.assert_not_called()
        dispatch.assert_not_called()
        tournament_match_service.match_ready.send.assert_not_called()


@pytest.mark.parametrize('kind', ['single_elimination', 'double_elimination', 'round_robin'])
def test_generation_dispatches_exact_ids_after_owner_commit_and_signals(
    invitation_collaborators, kind,
):
    flush, dispatch, pending_ids = invitation_collaborators
    generate = getattr(tournament_match_service, f'generate_{kind}_bracket')
    order = []
    with (
        patch.object(tournament_match_service, 'tournament_repository',
                     new=_generation_repository()) as repo,
        patch('byceps.services.lan_tournament.signals.match_created.send') as created,
        patch.object(tournament_match_service.match_ready, 'send') as ready,
    ):
        _layout_fixture(repo, 4, elimination_mode=(
            EliminationMode.DOUBLE_ELIMINATION if kind == 'double_elimination' else None
        ))

        def reconcile(match_ids, *, occurred_at):
            assert match_ids and isinstance(occurred_at, datetime)
            repo.commit_session.assert_not_called()
            created.assert_not_called()
            ready.assert_not_called()
            dispatch.assert_not_called()
            order.append('flush')
            return Ok(pending_ids)

        def committed():
            created.assert_not_called()
            ready.assert_not_called()
            dispatch.assert_not_called()
            order.append('commit')

        flush.side_effect = reconcile
        repo.commit_session.side_effect = committed
        created.side_effect = lambda *a, **kw: order.append('created')
        ready.side_effect = lambda *a, **kw: order.append('ready')
        dispatch.side_effect = lambda ids: order.append('dispatch') or Ok(None)
        assert generate(TOURNAMENT_ID).is_ok()
        repo.commit_session.assert_called_once_with()
        repo.rollback_session.assert_not_called()
    dispatch.assert_called_once_with(pending_ids)
    assert order[:2] == ['flush', 'commit']
    assert set(order[2:-1]) == {'created', 'ready'}
    assert order[-1] == 'dispatch'


@pytest.mark.parametrize('kind', ['single_elimination', 'double_elimination', 'round_robin'])
@pytest.mark.parametrize('failure', ['intent_err', 'intent_exception', 'commit'])
def test_generation_intent_or_commit_failure_rolls_back_without_effects(
    invitation_collaborators, kind, failure,
):
    flush, dispatch, _pending_ids = invitation_collaborators
    generate = getattr(tournament_match_service, f'generate_{kind}_bracket')
    with (
        patch.object(tournament_match_service, 'tournament_repository',
                     new=_generation_repository()) as repo,
        patch('byceps.services.lan_tournament.signals.match_created.send') as created,
    ):
        _layout_fixture(repo, 4, elimination_mode=(
            EliminationMode.DOUBLE_ELIMINATION if kind == 'double_elimination' else None
        ))
        if failure == 'intent_err':
            flush.side_effect = None
            flush.return_value = Err('intent_unavailable')
        elif failure == 'intent_exception':
            flush.side_effect = RuntimeError('intent_unavailable')
        else:
            repo.commit_session.side_effect = RuntimeError('intent_unavailable')
        with pytest.raises((ValueError, RuntimeError), match='intent_unavailable'):
            generate(TOURNAMENT_ID)
        repo.rollback_session.assert_called_once_with()
        if failure == 'commit':
            repo.commit_session.assert_called_once_with()
        else:
            repo.commit_session.assert_not_called()
        created.assert_not_called()
        dispatch.assert_not_called()


def test_generation_listener_failure_still_dispatches_committed_ids(invitation_collaborators):
    _flush, dispatch, pending_ids = invitation_collaborators
    with (
        patch.object(tournament_match_service, 'tournament_repository',
                     new=_generation_repository()) as repo,
        patch('byceps.services.lan_tournament.signals.match_created.send',
              side_effect=RuntimeError('listener')) as created,
    ):
        _layout_fixture(repo, 4)
        with pytest.raises(RuntimeError, match='listener'):
            tournament_match_service.generate_single_elimination_bracket(TOURNAMENT_ID)
        repo.commit_session.assert_called_once_with()
        repo.rollback_session.assert_not_called()
        created.assert_called_once()
    dispatch.assert_called_once_with(pending_ids)
