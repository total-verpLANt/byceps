"""
byceps.services.lan_tournament.tournament_dispute_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Dispute a reported result, and decide the dispute.

While a dispute is open, the matches that wait for the result are locked.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from byceps.services.party.models import PartyID
from byceps.services.user import user_service
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_config_domain_service,
    tournament_match_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_ruling_service,
    tournament_tmt2_reconcile_service,
    tournament_tmt2_repository,
)
from .models.match_ruling import (
    DisputeResolution,
    MatchRuling,
    NewRuling,
    RulingKind,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeamID
from .tournament_log_service import create_log_entry


SideID = TournamentParticipantID | TournamentTeamID

# A result without a following match can be disputed this long.
DISPUTE_TIME_LIMIT = timedelta(minutes=30)

_DISPUTE_STATUSES = frozenset(
    {
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
    }
)

# Keep these static msgids; the views translate them.
STATUS_ERROR = (
    'A result can only be disputed while the tournament is ongoing, '
    'paused or completed.'
)
NOT_DISPUTABLE_ERROR = 'This result cannot be disputed.'
NOT_OTHER_SIDE_ERROR = 'Only the other side can dispute this result.'
ALREADY_DISPUTED_ERROR = 'This result has already been disputed.'
TOO_LATE_ERROR = 'The time to dispute this result is over.'
REASON_REQUIRED_ERROR = 'Please say what is wrong with the result.'
REASON_TOO_LONG_ERROR = 'The reason cannot exceed 500 characters.'
NOT_DISPUTING_SIDE_ERROR = 'Only the disputing side can withdraw the dispute.'
SCORES_REQUIRED_ERROR = 'Please enter the corrected score.'
RELEASED_ERROR = 'Please take back the playoff release first.'


@dataclass(frozen=True, kw_only=True)
class DisputeSide:
    """The side that may dispute a result, and until when."""

    participant_id: TournamentParticipantID | None
    team_id: TournamentTeamID | None
    name: str
    # `None`: the server entered the result, so no side reported it.
    reporter_name: str | None
    # Naive UTC; `None`: until a following match has a result.
    until: datetime | None


@dataclass(frozen=True, kw_only=True)
class DisputedSide:
    side_id: SideID
    name: str
    score: int | None


@dataclass(frozen=True, kw_only=True)
class OpenDispute:
    """An open dispute, as the orga dashboard lists it."""

    match: TournamentMatch
    tournament_id: TournamentID
    tournament: Tournament
    sides: tuple[DisputedSide, ...]
    reason: str
    disputed_by: str
    # Naive UTC.
    created_at: datetime
    locked_match_count: int
    holds_release: bool


# -------------------------------------------------------------------- #
# reads


def following_matches(
    match: TournamentMatch,
    matches: Collection[TournamentMatch],
    contestants_by_match: Mapping[
        TournamentMatchID, Sequence[TournamentMatchToContestant]
    ],
) -> list[TournamentMatch]:
    """Return the matches that wait for the result of the match.

    Walkovers, confirmed with fewer than two sides, are looked through.
    A group match with released playoffs is followed by all of them.
    """

    def is_walkover(candidate: TournamentMatch) -> bool:
        return (
            candidate.confirmed_by is not None
            and len(_real_sides(contestants_by_match.get(candidate.id, ()))) < 2
        )

    # Playoff matches exist only once the playoffs are released.
    if match.phase == 1:
        playoffs = [m for m in matches if m.phase == 2]
        if playoffs:
            return [m for m in playoffs if not is_walkover(m)]

    by_id = {m.id: m for m in matches}
    found = []
    seen = {match.id}
    pending = [match.next_match_id, match.loser_next_match_id]
    while pending:
        target_id = pending.pop(0)
        if target_id is None or target_id in seen:
            continue
        seen.add(target_id)
        target = by_id.get(target_id)
        if target is None:
            continue
        if is_walkover(target):
            # A walkover sends a winner on, but no loser.
            pending.append(target.next_match_id)
        else:
            found.append(target)

    return found


def get_locks_for_tournament(
    tournament_id: TournamentID,
) -> dict[TournamentMatchID, TournamentMatchID]:
    """Return the locked matches, each with the disputed match behind it."""
    disputes = tournament_ruling_repository.get_open_disputes_for_tournament(
        tournament_id
    )
    if not disputes:
        return {}

    matches = tournament_repository.get_matches_for_tournament_ordered_fresh(
        tournament_id
    )
    contestants = tournament_repository.get_contestants_for_tournament(
        tournament_id
    )
    by_id = {m.id: m for m in matches}

    locks: dict[TournamentMatchID, TournamentMatchID] = {}
    # Oldest first, so the oldest dispute names a match that two lock.
    for dispute in disputes:
        source = by_id.get(dispute.match_id)
        if source is None:
            continue
        for match in following_matches(source, matches, contestants):
            if match.confirmed_by is None:
                locks.setdefault(match.id, source.id)

    return locks


def get_open_disputes_for_dashboard(
    party_id: PartyID, tournament_ids: Collection[TournamentID] | None
) -> list[OpenDispute]:
    """Return the open disputes of the party, oldest first.

    `None` stands for all tournaments of the party. The number of queries
    does not grow with the number of disputes.
    """
    disputes = tournament_ruling_repository.get_open_disputes_for_scope(
        party_id, tournament_ids
    )
    if not disputes:
        return []

    wanted = {dispute.tournament_id for dispute in disputes}
    tournaments = {
        tournament.id: tournament
        for tournament in tournament_repository.get_tournaments_for_party(
            party_id
        )
        if tournament.id in wanted
    }
    matches = tournament_repository.get_matches_for_tournaments(wanted)
    by_id = {m.id: m for m in matches}
    contestants = tournament_repository.get_contestants_for_matches(
        [m.id for m in matches]
    )
    names = _side_names(
        contestant
        for dispute in disputes
        for contestant in contestants.get(dispute.match_id, ())
    )

    found = []
    for dispute in disputes:
        tournament = tournaments[dispute.tournament_id]
        match = by_id[dispute.match_id]
        following = following_matches(
            match,
            [m for m in matches if m.tournament_id == tournament.id],
            contestants,
        )
        sides = _real_sides(contestants.get(match.id, ()))
        found.append(
            OpenDispute(
                match=match,
                tournament_id=tournament.id,
                tournament=tournament,
                sides=tuple(
                    DisputedSide(
                        side_id=side_id,
                        name=names[side_id],
                        score=contestant.score,
                    )
                    for side_id, contestant in sides.items()
                ),
                reason=dispute.public_text or '',
                disputed_by=dispute.subject_name,
                created_at=dispute.created_at,
                locked_match_count=sum(
                    1 for m in following if m.confirmed_by is None
                ),
                holds_release=(
                    tournament_match_service._has_playoffs(tournament)
                    and tournament.playoff_released_at is None
                    and match.phase == 1
                ),
            )
        )

    return found


def dispute_gate(
    match: TournamentMatch, user_id: UserID
) -> Result[DisputeSide, str]:
    """Tell if the user may dispute the result of the match; read only."""
    tournament = tournament_repository.get_tournament(
        match.tournament_id, fresh=True
    )
    if tournament.tournament_status not in _DISPUTE_STATUSES:
        return Err(STATUS_ERROR)

    sides = _real_sides(
        tournament_repository.get_contestants_for_match(match.id)
    )
    if (
        match.confirmed_by is None
        or match.confirmed_at is None
        or len(sides) != 2
        or tournament_match_service._decided_by_placements(tournament, match)
        or _has_active_decision(match.id)
    ):
        return Err(NOT_DISPUTABLE_ERROR)

    reporter_side = match.reported_by_side_id
    if reporter_side is None:
        # Results from before the side was stored; the reporter may have
        # left the tournament meanwhile.
        participant = tournament_repository.find_participant_by_user(
            tournament.id, match.confirmed_by
        ) or tournament_repository.find_soft_deleted_participant_by_user(
            tournament.id, match.confirmed_by
        )
        reporter_side = _side_of(participant, sides)
    reporter = next(
        (c for side_id, c in sides.items() if side_id == reporter_side), None
    )
    if reporter is None and not is_automatic_result(tournament, match):
        # The result of an orga who does not play in the match.
        return Err(NOT_DISPUTABLE_ERROR)

    user_side = _side_of(
        tournament_repository.find_participant_by_user(tournament.id, user_id),
        sides,
    )
    if user_side is None or (
        reporter is not None and user_side == reporter_side
    ):
        return Err(NOT_OTHER_SIDE_ERROR)

    if tournament_ruling_repository.has_dispute_since(
        match.id, match.confirmed_at
    ):
        return Err(ALREADY_DISPUTED_ERROR)

    matches = tournament_repository.get_matches_for_tournament_ordered_fresh(
        tournament.id
    )
    following = following_matches(
        match,
        matches,
        tournament_repository.get_contestants_for_tournament(tournament.id),
    )
    if any(m.confirmed_by is not None for m in following):
        return Err(TOO_LATE_ERROR)

    until = None
    is_group_match = (
        tournament_match_service._has_playoffs(tournament) and match.phase == 1
    )
    if not following or is_group_match:
        until = match.confirmed_at + DISPUTE_TIME_LIMIT
        if tournament_repository.get_operation_time() > until:
            return Err(TOO_LATE_ERROR)

    mine = sides[user_side]
    return Ok(
        DisputeSide(
            participant_id=mine.participant_id,
            team_id=mine.team_id,
            name=tournament_ruling_service._side_name(mine),
            reporter_name=(
                None
                if reporter is None
                else tournament_ruling_service._side_name(reporter)
            ),
            until=until,
        )
    )


def is_automatic_result(tournament: Tournament, match: TournamentMatch) -> bool:
    """Tell if the server connector entered the result; read only."""
    settings = tournament_tmt2_repository.find_settings(tournament.party_id)
    if settings is None or match.confirmed_by != settings.bot_user_id:
        return False

    revisions = tournament_tmt2_repository.get_session_revisions([match.id])
    if match.id not in revisions:
        return False

    session = tournament_tmt2_repository.find_session(revisions[match.id][0])
    return (
        session is not None
        and session.pairing_generation == match.pairing_generation
        and session.closed_reason
        == tournament_tmt2_reconcile_service.CLOSED_RESULT_ENTERED
    )


# -------------------------------------------------------------------- #
# writes


def send_dispute(
    match_id: TournamentMatchID, user_id: UserID, reason: str
) -> Result[None, str]:
    """Dispute a result, which locks the matches that wait for it."""
    checked = _check_text(reason, REASON_REQUIRED_ERROR, REASON_TOO_LONG_ERROR)
    if checked.is_err():
        return Err(checked.unwrap_err())
    reason = checked.unwrap()

    try:
        match = _lock_match(match_id)
        if match is None:
            tournament_repository.rollback_session()
            return Err('Match not found.')

        allowed = dispute_gate(match, user_id)
        if allowed.is_err():
            tournament_repository.rollback_session()
            return Err(allowed.unwrap_err())
        side = allowed.unwrap()

        tournament_ruling_repository.create_ruling_flush(
            NewRuling(
                tournament_id=match.tournament_id,
                match_id=match.id,
                kind=RulingKind.DISPUTE,
                subject_name=side.name,
                created_by=user_id,
                public_text=reason,
                subject_participant_id=side.participant_id,
                subject_team_id=side.team_id,
            )
        )
        create_log_entry(
            'match-dispute-sent',
            match.tournament_id,
            user_id,
            data={'match_id': str(match.id), 'reason': reason},
            commit=False,
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    return Ok(None)


def withdraw_dispute(
    match_id: TournamentMatchID, user_id: UserID
) -> Result[None, str]:
    """Withdraw the open dispute; only the disputing side may."""
    try:
        opened = _lock_open_dispute(match_id)
        if opened.is_err():
            tournament_repository.rollback_session()
            return Err(opened.unwrap_err())
        match, dispute = opened.unwrap()

        participant = tournament_repository.find_participant_by_user(
            match.tournament_id, user_id
        )
        if participant is None or not _is_member(participant, dispute):
            tournament_repository.rollback_session()
            return Err(NOT_DISPUTING_SIDE_ERROR)

        _close_dispute_flush(match.id, DisputeResolution.WITHDRAWN, user_id)
        create_log_entry(
            'match-dispute-withdrawn',
            match.tournament_id,
            user_id,
            data={'match_id': str(match.id)},
            commit=False,
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    _resume(match.tournament_id, user_id)

    return Ok(None)


def uphold_result(
    match_id: TournamentMatchID, initiator_id: UserID, public_text: str
) -> Result[None, str]:
    """Close the dispute and keep the result."""
    checked = _check_public_text(public_text)
    if checked.is_err():
        return Err(checked.unwrap_err())
    public_text = checked.unwrap()

    try:
        opened = _lock_open_dispute(match_id)
        if opened.is_err():
            tournament_repository.rollback_session()
            return Err(opened.unwrap_err())
        match, _ = opened.unwrap()

        _close_dispute_flush(
            match.id,
            DisputeResolution.UPHELD,
            initiator_id,
            resolution_text=public_text,
        )
        scores = tournament_match_service._snapshot_contestant_scores(match.id)
        create_log_entry(
            'match-dispute-resolved',
            match.tournament_id,
            initiator_id,
            data={
                'match_id': str(match.id),
                'resolution': DisputeResolution.UPHELD.value,
                'public_text': public_text,
                'previous_scores': scores,
                'new_scores': scores,
            },
            commit=False,
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    _resume(match.tournament_id, initiator_id)

    return Ok(None)


def correct_disputed_result(
    match_id: TournamentMatchID,
    initiator_id: UserID,
    scores: dict[SideID, int],
    public_text: str,
    *,
    acknowledged: bool,
    acknowledged_match_ids: Collection[TournamentMatchID] | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[None, str]:
    """Correct a disputed result, which closes the dispute.

    The acknowledgements are those of `correct_match_result`.
    """
    checked = _check_public_text(public_text)
    if checked.is_err():
        return Err(checked.unwrap_err())
    public_text = checked.unwrap()
    if not scores:
        return Err(SCORES_REQUIRED_ERROR)

    try:
        opened = _lock_open_dispute(match_id)
        if opened.is_err():
            tournament_repository.rollback_session()
            return Err(opened.unwrap_err())
        match, _ = opened.unwrap()

        tournament = tournament_repository.get_tournament(
            match.tournament_id, fresh=True
        )
        released = tournament_match_service._refuse_phase1_change_after_release(
            tournament, match
        )
        if released.is_err():
            tournament_repository.rollback_session()
            return Err(RELEASED_ERROR)

        corrected = tournament_match_service.correct_match_result(
            match.id,
            initiator_id,
            reason=public_text,
            corrected_scores=scores,
            ack_critical=acknowledged,
            acknowledged_match_ids=acknowledged_match_ids,
            ack_coin_overbook=ack_coin_overbook,
            coin_overbook_reason=coin_overbook_reason,
            dispute_resolution=tournament_match_service.NewResolution(
                public_text=public_text
            ),
        )
        if corrected.is_err():
            # Not every refusal there releases the locks taken here.
            tournament_repository.rollback_session()
            return Err(corrected.unwrap_err())
    except Exception:
        tournament_repository.rollback_session()
        raise

    # A correction in place confirms nothing, so completion is tried here.
    _resume(match.tournament_id, initiator_id)

    return Ok(None)


# -------------------------------------------------------------------- #
# helpers


def _lock_match(match_id: TournamentMatchID) -> TournamentMatch | None:
    """Lock the tournament and the reachable matches; re-read the match."""
    match_id = tournament_match_service._as_match_id(match_id)
    if tournament_match_service._lock_reachable_matches(match_id) is None:
        return None
    return tournament_repository.find_match_fresh(match_id)


def _lock_open_dispute(
    match_id: TournamentMatchID,
) -> Result[tuple[TournamentMatch, MatchRuling], str]:
    match = _lock_match(match_id)
    if match is None:
        return Err('Match not found.')

    dispute = tournament_ruling_repository.find_open_dispute(match.id)
    if dispute is None:
        return Err(tournament_match_service.NO_OPEN_DISPUTE_ERROR)

    return Ok((match, dispute))


def _close_dispute_flush(
    match_id: TournamentMatchID,
    resolution: DisputeResolution,
    closed_by: UserID,
    *,
    resolution_text: str | None = None,
) -> None:
    tournament_ruling_repository.close_active_rulings_flush(
        match_id,
        resolution,
        closed_by,
        kinds=(RulingKind.DISPUTE,),
        resolution_text=resolution_text,
    )


def _resume(tournament_id: TournamentID, user_id: UserID) -> None:
    """Run what waited for the dispute, as after a confirmation."""
    tournament_match_service.complete_settled_tournament(tournament_id)
    tournament_match_service._try_auto_release(tournament_id, user_id)


def _check_public_text(text: str | None) -> Result[str, str]:
    return _check_text(
        text,
        tournament_ruling_service.PUBLIC_TEXT_REQUIRED_ERROR,
        tournament_ruling_service.PUBLIC_TEXT_TOO_LONG_ERROR,
    )


def _check_text(
    text: str | None, required_error: str, too_long_error: str
) -> Result[str, str]:
    """Return the normalized text of a form field."""
    text = tournament_ruling_service._normalize_text(text)
    if text is None:
        return Err(required_error)
    if len(text) > tournament_ruling_service.MAX_PUBLIC_TEXT_LENGTH:
        return Err(too_long_error)
    if tournament_config_domain_service.has_unstorable_character(text):
        return Err(tournament_config_domain_service.UNSTORABLE_CHARACTER_ERROR)
    return Ok(text)


def _real_sides(
    contestants: Iterable[TournamentMatchToContestant],
) -> dict[SideID, TournamentMatchToContestant]:
    return {
        side_id: contestant
        for contestant in contestants
        if (side_id := contestant.team_id or contestant.participant_id)
    }


def _side_of(
    participant: TournamentParticipant | None,
    sides: Mapping[SideID, TournamentMatchToContestant],
) -> SideID | None:
    """Return the side that the participant plays for, or `None`."""
    if participant is None:
        return None

    for side_id, contestant in sides.items():
        if contestant.team_id is not None:
            if contestant.team_id == participant.team_id:
                return side_id
        elif contestant.participant_id == participant.id:
            return side_id

    return None


def _is_member(
    participant: TournamentParticipant, dispute: MatchRuling
) -> bool:
    if dispute.subject_team_id is not None:
        return participant.team_id == dispute.subject_team_id
    return participant.id == dispute.subject_participant_id


def _has_active_decision(match_id: TournamentMatchID) -> bool:
    rulings = tournament_ruling_repository.get_public_rulings_for_matches(
        [match_id]
    ).get(match_id)
    return rulings is not None and rulings.decision is not None


def _side_names(
    contestants: Iterable[TournamentMatchToContestant],
) -> dict[SideID, str]:
    """Return the names of the sides, with one query per kind of name."""
    sides = _real_sides(contestants)
    teams = tournament_repository.get_teams_by_ids(
        {c.team_id for c in sides.values() if c.team_id}
    )
    participants = tournament_repository.get_participants_by_ids(
        {
            c.participant_id
            for c in sides.values()
            if c.team_id is None and c.participant_id
        }
    )
    users = user_service.get_users_indexed_by_id(
        {p.user_id for p in participants}
    )

    names: dict[SideID, str] = {team.id: team.name for team in teams}
    for participant in participants:
        user = users[participant.user_id]
        names[participant.id] = user.screen_name or str(user.id)

    return names
