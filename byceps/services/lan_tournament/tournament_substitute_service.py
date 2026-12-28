"""
byceps.services.lan_tournament.tournament_substitute_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

from blinker import NamedSignal

from byceps.services.ticketing import ticket_service
from byceps.services.user import user_service
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import (
    signals,
    tournament_coin_service,
    tournament_domain_service,
    tournament_elimination_service,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_substitute_repository,
)
from .events import (
    SubstitutionActivatedEvent,
    SubstitutionRequestedEvent,
    SubstitutionReturnedEvent,
)
from .models.contestant_type import ContestantType
from .models.substitution import (
    Substitution,
    SubstitutionID,
    SubstitutionSource,
    SubstitutionStatus,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import MatchInvitationID
from .models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeam, TournamentTeamID
from .tournament_elimination_domain_service import OutReason


SUBSTITUTE_CHAIN_ERROR = 'Return the original player first.'
SUBSTITUTE_AWAITING_CANDIDATE_ERROR = 'The candidate has not answered yet.'
SUBSTITUTE_TEAM_ONLY_ERROR = 'Substitutes exist in team tournaments only.'
# The one refusal of every eligibility rule: it must not tell who plays where.
SUBSTITUTE_NOT_ELIGIBLE_ERROR = 'This player cannot be a substitute.'
SUBSTITUTE_NOT_ALLOWED_ERROR = 'You are not allowed to do this.'
SUBSTITUTE_NOT_RUNNING_ERROR = (
    'Substitutions are possible only while the tournament is running.'
)
SUBSTITUTE_STALE_ERROR = 'The team changed since this substitution was made.'
SUBSTITUTE_ORIGINAL_INACTIVE_ERROR = (
    'The account of the original player is not active.'
)
SUBSTITUTE_ORIGINAL_NO_TICKET_ERROR = (
    'The original player has no ticket for this party.'
)
SUBSTITUTE_ORIGINAL_COINS_ERROR = (
    'The original player does not have enough free coins.'
)
# The system reason of a substitution closed with its team, shown translated.
SUBSTITUTE_TEAM_REMOVED_REASON = 'The team was removed.'
SUBSTITUTE_RESTARTED_REASON = 'The tournament was restarted.'
SUBSTITUTE_DISQUALIFIED_REASON = (
    'The candidate was disqualified from this tournament.'
)
SUBSTITUTE_TEAM_FULL_ERROR = (
    'The team is full. Remove a member before the original player returns.'
)
SUBSTITUTE_REASON_REQUIRED_ERROR = 'A reason is required.'
# Same texts as the participant and team services, so German exists.
SUBSTITUTE_PARTICIPANT_ERROR = 'Participant not found.'
SUBSTITUTE_TEAM_ERROR = 'Team not found.'
SUBSTITUTION_OPEN_ERROR = 'This player already has an open substitution.'
SUBSTITUTION_NOT_FOUND_ERROR = 'Substitution not found.'
SUBSTITUTION_STATUS_ERROR = (
    'The substitution cannot be changed in its current state.'
)
SUBSTITUTE_REQUEST_DECLINED_ERROR = (
    'This player has declined a substitute request of this team.'
)
SUBSTITUTE_REQUEST_REPEATED_ERROR = 'This team cannot ask this player again.'
SUBSTITUTE_REQUEST_LIMIT_ERROR = (
    'This team cannot send any more substitute requests.'
)

# Each request is a mail, so a team cannot send them without end.
MAX_REQUESTS_PER_CANDIDATE = 2
MAX_REQUESTS_PER_TEAM = 10

_RUNNING_STATUSES = frozenset(
    {TournamentStatus.ONGOING, TournamentStatus.PAUSED}
)


@dataclass(frozen=True, kw_only=True)
class _Swap:
    """What a roster swap leaves to announce after the commit."""

    pending_invitations: tuple[MatchInvitationID, ...]
    handovers: tuple[tournament_participant_service._CaptaincyHandover, ...]


def is_eligible_candidate(
    tournament: Tournament,
    user_id: UserID,
    *,
    outgoing_team_id: TournamentTeamID | None = None,
) -> Result[None, str]:
    """Check whether a user may take a place in a team.

    The user needs an active account and a party ticket. They are not
    registered, or registered without a team, or on a team that is out.
    The outgoing member's own team (`outgoing_team_id`) and the active
    substitute of another substitution never qualify. Every refusal is
    the same msgid.
    """
    if user_service.find_active_user(user_id) is None:
        return Err(SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    if not ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    ):
        return Err(SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    held = tournament_participant_service._refuse_if_substituted_out(
        tournament.id, user_id
    )
    if held.is_err():
        return Err(SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    registered = tournament_repository.find_participant_by_user(
        tournament.id, user_id
    )
    if registered is None or registered.team_id is None:
        return Ok(None)

    if str(registered.team_id) == str(outgoing_team_id):
        return Err(SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    substitutes = (
        tournament_substitute_repository.get_active_substitute_participant_ids(
            tournament.id
        )
    )
    if registered.id in substitutes:
        return Err(SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    out_states = tournament_elimination_service.get_out_states(tournament.id)
    if out_states.get(str(registered.team_id), OutReason.NOT_OUT) in (
        OutReason.NOT_OUT,
        OutReason.WAITING,
    ):
        return Err(SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    return Ok(None)


@tournament_participant_service._rollback_roster_on_failure
def request_substitute(
    tournament_id: TournamentID,
    *,
    outgoing_participant_id: TournamentParticipantID,
    candidate_user_id: UserID,
    note: str | None,
    requester: User,
) -> Result[Substitution, str]:
    """Ask a candidate to take the place of a team member.

    The team captain may ask for any member, a member for themselves.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=True)
    if gate.is_err():
        return Err(gate.unwrap_err())

    loaded = _load_outgoing(tournament_id, outgoing_participant_id)
    if loaded.is_err():
        return Err(loaded.unwrap_err())
    outgoing, team = loaded.unwrap()

    if requester.id not in (outgoing.user_id, team.captain_user_id):
        return Err(SUBSTITUTE_NOT_ALLOWED_ERROR)

    limited = _check_request_limits(team.id, candidate_user_id)
    if limited.is_err():
        return Err(limited.unwrap_err())

    now = datetime.now(UTC)
    offered = _offer_flush(
        tournament,
        outgoing,
        team,
        candidate_user_id,
        source=SubstitutionSource.REQUEST,
        note=_clean(note),
        initiator=requester,
        now=now,
    )
    if offered.is_err():
        return Err(offered.unwrap_err())
    substitution = offered.unwrap()

    tournament_repository.commit_session()

    _announce_requested(substitution, initiator=requester, occurred_at=now)
    return Ok(substitution)


@tournament_participant_service._rollback_roster_on_failure
def accept_substitution(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    candidate: User,
) -> Result[Substitution, str]:
    """Take an offered place.

    A request then waits for review. An admin offer takes effect at once,
    because the admin already decided.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=True)
    if gate.is_err():
        return Err(gate.unwrap_err())

    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id, for_update=True
    )
    if substitution is None:
        return Err(SUBSTITUTION_NOT_FOUND_ERROR)

    if candidate.id != substitution.candidate_user_id:
        return Err(SUBSTITUTE_NOT_ALLOWED_ERROR)

    if substitution.status != SubstitutionStatus.REQUESTED:
        return Err(SUBSTITUTION_STATUS_ERROR)

    allowed = tournament_participant_service.refuse_disqualified_flush(
        tournament_id, substitution.candidate_user_id
    )
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    now = datetime.now(UTC)
    swapped = None
    if substitution.source == SubstitutionSource.ADMIN_DIRECT:
        activated = _activate_flush(
            tournament, substitution, now=now, candidate_responded_at=now
        )
        if activated.is_err():
            return Err(activated.unwrap_err())
        swapped = activated.unwrap()
        event_type = 'participant-substitute-inserted'
    else:
        eligible = is_eligible_candidate(
            tournament,
            substitution.candidate_user_id,
            outgoing_team_id=substitution.team_id,
        )
        if eligible.is_err():
            return Err(eligible.unwrap_err())

        if not tournament_substitute_repository.transition_status_flush(
            substitution.id,
            expected=SubstitutionStatus.REQUESTED,
            new=SubstitutionStatus.ACCEPTED,
            candidate_responded_at=now,
        ):
            return Err(SUBSTITUTION_STATUS_ERROR)
        event_type = 'participant-substitute-accepted'

    _stage_log_entry(event_type, tournament_id, candidate.id, substitution)
    updated = _reload(tournament_id, substitution.id)
    tournament_repository.commit_session()

    if swapped is not None:
        _announce_activated(updated, swapped, initiator=candidate)
    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def decline_substitution(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    candidate: User,
    reason: str | None,
) -> Result[Substitution, str]:
    """Turn an offered place down."""
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=False)
    if gate.is_err():
        return Err(gate.unwrap_err())

    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id, for_update=True
    )
    if substitution is None:
        return Err(SUBSTITUTION_NOT_FOUND_ERROR)

    if candidate.id != substitution.candidate_user_id:
        return Err(SUBSTITUTE_NOT_ALLOWED_ERROR)

    reason = _clean(reason)
    if not tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=SubstitutionStatus.REQUESTED,
        new=SubstitutionStatus.DECLINED,
        candidate_responded_at=datetime.now(UTC),
        decline_reason=reason,
    ):
        return Err(SUBSTITUTION_STATUS_ERROR)

    _stage_log_entry(
        'participant-substitute-declined',
        tournament_id,
        candidate.id,
        substitution,
        reason=reason,
    )
    updated = _reload(tournament_id, substitution.id)
    tournament_repository.commit_session()

    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def cancel_substitution_request(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    requester: User,
) -> Result[Substitution, str]:
    """Withdraw an open request or offer, as the one who made it.

    Admins and orgas close it through `reject_substitution`.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=False)
    if gate.is_err():
        return Err(gate.unwrap_err())

    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id, for_update=True
    )
    if substitution is None:
        return Err(SUBSTITUTION_NOT_FOUND_ERROR)

    if requester.id != substitution.requested_by:
        return Err(SUBSTITUTE_NOT_ALLOWED_ERROR)

    if not _close_open_flush(substitution, new=SubstitutionStatus.CANCELLED):
        return Err(SUBSTITUTION_STATUS_ERROR)

    _stage_log_entry(
        'participant-substitute-cancelled',
        tournament_id,
        requester.id,
        substitution,
    )
    updated = _reload(tournament_id, substitution.id)
    tournament_repository.commit_session()

    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def approve_substitution(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    reviewer: User,
    reason: str | None,
) -> Result[Substitution, str]:
    """Let an accepted request take effect.

    The caller decides whether the reviewer may do this.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=True)
    if gate.is_err():
        return Err(gate.unwrap_err())

    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id, for_update=True
    )
    if substitution is None:
        return Err(SUBSTITUTION_NOT_FOUND_ERROR)

    if substitution.status == SubstitutionStatus.REQUESTED:
        return Err(SUBSTITUTE_AWAITING_CANDIDATE_ERROR)

    if substitution.status != SubstitutionStatus.ACCEPTED:
        return Err(SUBSTITUTION_STATUS_ERROR)

    allowed = tournament_participant_service.refuse_disqualified_flush(
        tournament_id, substitution.candidate_user_id
    )
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    now = datetime.now(UTC)
    reason = _clean(reason)
    swapped = _activate_flush(
        tournament,
        substitution,
        now=now,
        reviewed_by=reviewer.id,
        reviewed_at=now,
        review_reason=reason,
    )
    if swapped.is_err():
        return Err(swapped.unwrap_err())

    _stage_log_entry(
        'participant-substitute-approved',
        tournament_id,
        reviewer.id,
        substitution,
        reason=reason,
    )
    updated = _reload(tournament_id, substitution.id)
    tournament_repository.commit_session()

    _announce_activated(updated, swapped.unwrap(), initiator=reviewer)
    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def reject_substitution(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    reviewer: User,
    reason: str,
) -> Result[Substitution, str]:
    """Close an open request or offer on review."""
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=False)
    if gate.is_err():
        return Err(gate.unwrap_err())

    cleaned = _clean(reason)
    if cleaned is None:
        return Err(SUBSTITUTE_REASON_REQUIRED_ERROR)

    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id, for_update=True
    )
    if substitution is None:
        return Err(SUBSTITUTION_NOT_FOUND_ERROR)

    if not _close_open_flush(
        substitution,
        new=SubstitutionStatus.REJECTED,
        reviewed_by=reviewer.id,
        reviewed_at=datetime.now(UTC),
        review_reason=cleaned,
    ):
        return Err(SUBSTITUTION_STATUS_ERROR)

    _stage_log_entry(
        'participant-substitute-rejected',
        tournament_id,
        reviewer.id,
        substitution,
        reason=cleaned,
    )
    updated = _reload(tournament_id, substitution.id)
    tournament_repository.commit_session()

    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def admin_insert_substitute(
    tournament_id: TournamentID,
    *,
    outgoing_participant_id: TournamentParticipantID,
    candidate_user_id: UserID,
    initiator: User,
    reason: str,
) -> Result[Substitution, str]:
    """Offer a candidate the place of a team member, on an admin's say.

    The offer takes effect when the candidate accepts it.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=True)
    if gate.is_err():
        return Err(gate.unwrap_err())

    cleaned = _clean(reason)
    if cleaned is None:
        return Err(SUBSTITUTE_REASON_REQUIRED_ERROR)

    loaded = _load_outgoing(tournament_id, outgoing_participant_id)
    if loaded.is_err():
        return Err(loaded.unwrap_err())
    outgoing, team = loaded.unwrap()

    now = datetime.now(UTC)
    offered = _offer_flush(
        tournament,
        outgoing,
        team,
        candidate_user_id,
        source=SubstitutionSource.ADMIN_DIRECT,
        note=cleaned,
        initiator=initiator,
        now=now,
    )
    if offered.is_err():
        return Err(offered.unwrap_err())
    substitution = offered.unwrap()

    tournament_repository.commit_session()

    _announce_requested(substitution, initiator=initiator, occurred_at=now)
    return Ok(substitution)


@tournament_participant_service._rollback_roster_on_failure
def return_original(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    initiator: User,
    reason: str,
) -> Result[Substitution, str]:
    """Bring the original player back and take the substitute out.

    The original gets the captaincy back if they held it. Their coins were
    free meanwhile, so they need enough free coins again.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    gate = _require_team_tournament(tournament, running=True)
    if gate.is_err():
        return Err(gate.unwrap_err())

    cleaned = _clean(reason)
    if cleaned is None:
        return Err(SUBSTITUTE_REASON_REQUIRED_ERROR)

    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id, for_update=True
    )
    if substitution is None:
        return Err(SUBSTITUTION_NOT_FOUND_ERROR)

    if substitution.status is not SubstitutionStatus.ACTIVE:
        return Err(SUBSTITUTION_STATUS_ERROR)

    original = tournament_repository.find_participant_fresh(
        substitution.outgoing_participant_id
    )
    team = tournament_repository.find_team(substitution.team_id)
    if original is None or original.removed_at is None:
        return Err(SUBSTITUTE_STALE_ERROR)
    if team is None or team.removed_at is not None:
        return Err(SUBSTITUTE_TEAM_ERROR)
    allowed = tournament_participant_service.refuse_disqualified_flush(
        tournament_id, original.user_id
    )
    if allowed.is_err():
        return Err(allowed.unwrap_err())
    if user_service.find_active_user(original.user_id) is None:
        return Err(SUBSTITUTE_ORIGINAL_INACTIVE_ERROR)
    if not ticket_service.uses_any_ticket_for_party(
        original.user_id, tournament.party_id
    ):
        return Err(SUBSTITUTE_ORIGINAL_NO_TICKET_ERROR)

    now = datetime.now(UTC)
    if not tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=SubstitutionStatus.ACTIVE,
        new=SubstitutionStatus.RETURNED,
        returned_by=initiator.id,
        returned_at=now,
        return_reason=cleaned,
    ):
        return Err(SUBSTITUTION_STATUS_ERROR)

    substitute = _find_substitute(substitution)
    leaving_substitute = None
    substitute_stays = False
    if (
        substitute is not None
        and substitute.removed_at is None
        and str(substitute.team_id) == str(team.id)
    ):
        substitute_stays = _holds_newer_place(substitution)
        if not substitute_stays:
            leaving_substitute = substitute
    affected = tournament_participant_service._lock_roster_matches_flush(
        tournament_id,
        participant_ids=[
            original.id,
            *([leaving_substitute.id] if leaving_substitute else []),
        ],
        team_ids=[team.id],
    )

    if tournament.max_team_roster is not None:
        member_ids = {
            m.id
            for m in tournament_repository.get_participants_for_team(team.id)
        }
        leaving = {original.id}
        if leaving_substitute is not None:
            leaving.add(leaving_substitute.id)
        size = len(member_ids - leaving) + 1
        if size > tournament.max_team_roster:
            return Err(SUBSTITUTE_TEAM_FULL_ERROR)

    free_before = tournament_coin_service.snapshot_free_flush(
        tournament.party_id, [original.user_id]
    )
    tournament_participant_service._reactivate_member_flush(
        original, team.id, now=now, coin_cost_bound=tournament.coin_cost
    )
    # Compares the balances, so a return to a team that is out costs nothing.
    if tournament_coin_service.require_overbook_ack_flush(
        tournament,
        free_before,
        acknowledged=False,
        initiator_id=None,
        reason=None,
    ).is_err():
        return Err(SUBSTITUTE_ORIGINAL_COINS_ERROR)

    if leaving_substitute is not None:
        tournament_participant_service._soft_remove_member_flush(
            leaving_substitute, now=now
        )

    handovers = _restore_captaincy_flush(
        substitution, original, leaving_substitute
    )
    tournament_participant_service._settle_substitutes_flush(
        tournament, team.id, bench_first_id=original.id
    )

    refreshed = tournament_participant_service._refresh_roster_matches_flush(
        affected, occurred_at=now
    )
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())

    _stage_log_entry(
        'participant-substitute-returned',
        tournament_id,
        initiator.id,
        substitution,
        reason=cleaned,
    )
    updated = _reload(tournament_id, substitution.id)
    tournament_repository.commit_session()

    event = SubstitutionReturnedEvent(
        occurred_at=now,
        initiator=initiator,
        tournament_id=tournament_id,
        substitution_id=updated.id,
        team_id=updated.team_id,
        outgoing_user_id=updated.outgoing_user_id,
        candidate_user_id=updated.candidate_user_id,
        substitute_stays=substitute_stays,
    )
    swap = _Swap(
        pending_invitations=refreshed.unwrap(), handovers=tuple(handovers)
    )
    _announce(signals.substitution_returned, event, swap, initiator=initiator)

    return Ok(updated)


def close_team_substitutions_flush(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    *,
    now: datetime,
    initiator_id: UserID | None,
) -> int:
    """Close the open and active substitutions of a removed team (flush only).

    An active one counts as returned and an open one as rejected. Nobody
    is reactivated, because the team is gone. Return how many rows were
    closed. The caller holds the tournament lock and commits.
    """
    substitutions = tournament_substitute_repository.get_substitutions_for_team(
        team_id, for_update=True
    )
    return _close_substitutions_flush(
        tournament_id,
        substitutions,
        reason=SUBSTITUTE_TEAM_REMOVED_REASON,
        now=now,
        initiator_id=initiator_id,
    )


def close_tournament_substitutions_flush(
    tournament_id: TournamentID,
    *,
    now: datetime,
    initiator_id: UserID | None,
) -> int:
    """Close the open and active substitutions of a restart (flush only).

    Nobody is reactivated: the substitute stays in the team, and the
    original can sign up again. The caller holds the tournament lock and
    commits.
    """
    substitutions = (
        tournament_substitute_repository.get_substitutions_for_tournament(
            tournament_id, for_update=True
        )
    )
    return _close_substitutions_flush(
        tournament_id,
        substitutions,
        reason=SUBSTITUTE_RESTARTED_REASON,
        now=now,
        initiator_id=initiator_id,
    )


def close_candidate_offers_flush(
    tournament_id: TournamentID,
    user_ids: Collection[UserID],
    *,
    now: datetime,
    initiator_id: UserID | None,
) -> int:
    """Reject the waiting offers to disqualified candidates (flush only).

    The caller holds the tournament lock and commits.
    """
    substitutions = (
        tournament_substitute_repository.get_substitutions_for_tournament(
            tournament_id, for_update=True
        )
    )
    return _close_substitutions_flush(
        tournament_id,
        [
            s
            for s in substitutions
            if s.candidate_user_id in user_ids
            and s.status is not SubstitutionStatus.ACTIVE
        ],
        reason=SUBSTITUTE_DISQUALIFIED_REASON,
        now=now,
        initiator_id=initiator_id,
    )


def _close_substitutions_flush(
    tournament_id: TournamentID,
    substitutions: list[Substitution],
    *,
    reason: str,
    now: datetime,
    initiator_id: UserID | None,
) -> int:
    """Close those that are open or active, with a system reason."""
    closed = 0
    for substitution in substitutions:
        if substitution.status is SubstitutionStatus.ACTIVE:
            event_type = 'participant-substitute-returned'
            moved = tournament_substitute_repository.transition_status_flush(
                substitution.id,
                expected=SubstitutionStatus.ACTIVE,
                new=SubstitutionStatus.RETURNED,
                returned_by=initiator_id,
                returned_at=now,
                return_reason=reason,
            )
        elif substitution.status in (
            SubstitutionStatus.REQUESTED,
            SubstitutionStatus.ACCEPTED,
        ):
            event_type = 'participant-substitute-rejected'
            moved = _close_open_flush(
                substitution,
                new=SubstitutionStatus.REJECTED,
                reviewed_by=initiator_id,
                reviewed_at=now,
                review_reason=reason,
            )
        else:
            continue

        if not moved:
            continue

        _stage_log_entry(
            event_type,
            tournament_id,
            initiator_id,
            substitution,
            reason=reason,
        )
        closed += 1

    return closed


def _require_team_tournament(
    tournament: Tournament, *, running: bool
) -> Result[None, str]:
    """Allow team tournaments only, and with `running` only while they run."""
    contestant_type = tournament_domain_service.derive_contestant_type(
        tournament.contestant_type,
        tournament.max_players_in_team,
        tournament.min_players_in_team,
    )
    if contestant_type != ContestantType.TEAM:
        return Err(SUBSTITUTE_TEAM_ONLY_ERROR)

    if running and tournament.tournament_status not in _RUNNING_STATUSES:
        return Err(SUBSTITUTE_NOT_RUNNING_ERROR)

    return Ok(None)


def _clean(text: str | None) -> str | None:
    """Return the stripped text, or `None` if nothing is left."""
    return (text or '').strip() or None


def _load_outgoing(
    tournament_id: TournamentID,
    outgoing_participant_id: TournamentParticipantID,
) -> Result[tuple[TournamentParticipant, TournamentTeam], str]:
    """Return the active member of this tournament and their team."""
    outgoing = tournament_repository.find_participant_fresh(
        outgoing_participant_id
    )
    if (
        outgoing is None
        or str(outgoing.tournament_id) != str(tournament_id)
        or outgoing.removed_at is not None
    ):
        return Err(SUBSTITUTE_PARTICIPANT_ERROR)

    team = (
        tournament_repository.find_team(outgoing.team_id)
        if outgoing.team_id is not None
        else None
    )
    if (
        team is None
        or str(team.tournament_id) != str(tournament_id)
        or team.removed_at is not None
    ):
        return Err(SUBSTITUTE_TEAM_ERROR)

    return Ok((outgoing, team))


def _offer_flush(
    tournament: Tournament,
    outgoing: TournamentParticipant,
    team: TournamentTeam,
    candidate_user_id: UserID,
    *,
    source: SubstitutionSource,
    note: str | None,
    initiator: User,
    now: datetime,
) -> Result[Substitution, str]:
    """Record an open offer to a candidate (flush only).

    The caller holds the tournament lock, commits and announces the offer.
    """
    substitutes = (
        tournament_substitute_repository.get_active_substitute_participant_ids(
            tournament.id
        )
    )
    if outgoing.id in substitutes:
        return Err(SUBSTITUTE_CHAIN_ERROR)

    allowed = tournament_participant_service.refuse_disqualified_flush(
        tournament.id, candidate_user_id
    )
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    eligible = is_eligible_candidate(
        tournament, candidate_user_id, outgoing_team_id=team.id
    )
    if eligible.is_err():
        return Err(eligible.unwrap_err())

    candidate_row = tournament_repository.find_participant_by_user(
        tournament.id, candidate_user_id
    )
    substitution = tournament_substitute_repository.create_substitution_flush(
        tournament_id=tournament.id,
        team_id=team.id,
        outgoing_participant_id=outgoing.id,
        outgoing_user_id=outgoing.user_id,
        outgoing_was_captain=team.captain_user_id == outgoing.user_id,
        candidate_user_id=candidate_user_id,
        candidate_previous_team_id=(
            candidate_row.team_id if candidate_row is not None else None
        ),
        source=source,
        note=note,
        requested_by=initiator.id,
        requested_at=now,
    )
    if substitution is None:
        return Err(SUBSTITUTION_OPEN_ERROR)

    _stage_log_entry(
        'participant-substitute-requested',
        tournament.id,
        initiator.id,
        substitution,
        source=source.value,
        note=note,
    )
    return Ok(substitution)


def _check_request_limits(
    team_id: TournamentTeamID, candidate_user_id: UserID
) -> Result[None, str]:
    """Limit the requests of a team, the closed ones included.

    Offers of an admin or orga neither count nor are limited.
    """
    requests = [
        s
        for s in tournament_substitute_repository.get_substitutions_for_team(
            team_id
        )
        if s.source is SubstitutionSource.REQUEST
    ]
    to_candidate = [
        s for s in requests if s.candidate_user_id == candidate_user_id
    ]
    if any(s.status is SubstitutionStatus.DECLINED for s in to_candidate):
        return Err(SUBSTITUTE_REQUEST_DECLINED_ERROR)
    if len(to_candidate) >= MAX_REQUESTS_PER_CANDIDATE:
        return Err(SUBSTITUTE_REQUEST_REPEATED_ERROR)
    if len(requests) >= MAX_REQUESTS_PER_TEAM:
        return Err(SUBSTITUTE_REQUEST_LIMIT_ERROR)

    return Ok(None)


def _close_open_flush(
    substitution: Substitution,
    *,
    new: SubstitutionStatus,
    **fields: Any,
) -> bool:
    """Close a request or offer that still waits (flush only)."""
    if substitution.status not in (
        SubstitutionStatus.REQUESTED,
        SubstitutionStatus.ACCEPTED,
    ):
        return False

    return tournament_substitute_repository.transition_status_flush(
        substitution.id, expected=substitution.status, new=new, **fields
    )


def _activate_flush(
    tournament: Tournament,
    substitution: Substitution,
    *,
    now: datetime,
    **fields: Any,
) -> Result[_Swap, str]:
    """Give the outgoing member's place to the candidate (flush only).

    The caller holds the tournament lock and the substitution row. It
    stages the audit entry, commits and announces the swap. The outgoing
    row is soft-removed and keeps its team, so it can come back. Too few
    free coins on the candidate's side is an `Err`: a swap never overbooks.
    """
    if not tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=substitution.status,
        new=SubstitutionStatus.ACTIVE,
        **fields,
    ):
        return Err(SUBSTITUTION_STATUS_ERROR)

    outgoing = tournament_repository.find_participant_fresh(
        substitution.outgoing_participant_id
    )
    team = tournament_repository.find_team(substitution.team_id)
    if (
        outgoing is None
        or outgoing.removed_at is not None
        or str(outgoing.team_id) != str(substitution.team_id)
        or team is None
        or team.removed_at is not None
        or (team.captain_user_id == outgoing.user_id)
        != substitution.outgoing_was_captain
    ):
        return Err(SUBSTITUTE_STALE_ERROR)

    substitutes = (
        tournament_substitute_repository.get_active_substitute_participant_ids(
            tournament.id
        )
    )
    if outgoing.id in substitutes:
        return Err(SUBSTITUTE_CHAIN_ERROR)

    eligible = is_eligible_candidate(
        tournament,
        substitution.candidate_user_id,
        outgoing_team_id=team.id,
    )
    if eligible.is_err():
        return Err(eligible.unwrap_err())

    candidate_row = tournament_repository.find_participant_by_user(
        tournament.id, substitution.candidate_user_id
    )
    previous_team = None
    if (
        candidate_row is not None
        and candidate_row.team_id is not None
        and str(candidate_row.team_id) != str(team.id)
    ):
        previous_team = tournament_repository.find_team(candidate_row.team_id)

    affected = tournament_participant_service._lock_roster_matches_flush(
        tournament.id,
        participant_ids=[
            outgoing.id,
            *([candidate_row.id] if candidate_row is not None else []),
        ],
        team_ids=[
            team.id,
            *([previous_team.id] if previous_team is not None else []),
        ],
    )

    # The candidate binds their own coins; the original gets theirs back.
    coins = tournament_coin_service.require_free_coins_flush(
        tournament, substitution.candidate_user_id
    )
    if coins.is_err():
        return Err(coins.unwrap_err())

    handovers = []
    substitute = tournament_participant_service._attach_member_flush(
        tournament,
        tournament_repository.get_team(team.id),
        substitution.candidate_user_id,
        now=now,
    )
    if previous_team is not None:
        captain_after = tournament_repository.get_team(
            previous_team.id
        ).captain_user_id
        if captain_after != previous_team.captain_user_id:
            handovers.append(
                tournament_participant_service._CaptaincyHandover(
                    previous_team.id,
                    previous_team.captain_user_id,
                    captain_after,
                )
            )

    tournament_participant_service._soft_remove_member_flush(outgoing, now=now)
    if substitution.outgoing_was_captain:
        _, handover = tournament_participant_service._hand_over_captaincy_flush(
            tournament_repository.get_team(team.id),
            [outgoing],
            tournament_repository.get_participants_for_team(team.id),
        )
        if handover is not None:
            handovers.append(handover)
    tournament_participant_service._settle_substitutes_flush(
        tournament, team.id, bench_first_id=substitute.id
    )
    if previous_team is not None:
        tournament_participant_service._settle_substitutes_flush(
            tournament, previous_team.id
        )

    # The status stays `ACTIVE`; this only records the substitute's row.
    tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=SubstitutionStatus.ACTIVE,
        new=SubstitutionStatus.ACTIVE,
        substitute_participant_id=substitute.id,
        candidate_previous_team_id=(
            previous_team.id if previous_team is not None else None
        ),
    )

    refreshed = tournament_participant_service._refresh_roster_matches_flush(
        affected, occurred_at=now
    )
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())

    return Ok(
        _Swap(
            pending_invitations=refreshed.unwrap(), handovers=tuple(handovers)
        )
    )


def _find_substitute(
    substitution: Substitution,
) -> TournamentParticipant | None:
    """Return the substitute's row, if it still exists."""
    if substitution.substitute_participant_id is None:
        return None

    return tournament_repository.find_participant_fresh(
        substitution.substitute_participant_id
    )


def _holds_newer_place(substitution: Substitution) -> bool:
    """Return whether the substitute has taken a later place, still held."""
    return any(
        other.id != substitution.id
        and other.substitute_participant_id
        == substitution.substitute_participant_id
        and _activated_at(other) > _activated_at(substitution)
        for other in (
            tournament_substitute_repository.get_active_substitutions_for_tournament(
                substitution.tournament_id
            )
        )
    )


def _activated_at(substitution: Substitution) -> datetime:
    """Return when the substitute took the place.

    A request takes effect on review, an admin offer on acceptance.
    """
    activated_at = (
        substitution.reviewed_at or substitution.candidate_responded_at
    )
    if activated_at is None:
        raise ValueError(f'Substitution "{substitution.id}" never took effect')

    return activated_at


def _restore_captaincy_flush(
    substitution: Substitution,
    original: TournamentParticipant,
    removed_substitute: TournamentParticipant | None,
) -> list[tournament_participant_service._CaptaincyHandover]:
    """Give the captaincy back to the original, or pass it on (flush only).

    A captain at the time of the swap gets the role back, whoever holds
    it now. Otherwise a captain who just left with the substitute hands
    it to the longest-standing member.
    """
    team = tournament_repository.get_team(substitution.team_id)
    if substitution.outgoing_was_captain:
        if team.captain_user_id == original.user_id:
            return []

        tournament_repository.update_team_captain_flush(
            team.id, original.user_id
        )
        return [
            tournament_participant_service._CaptaincyHandover(
                team.id, team.captain_user_id, original.user_id
            )
        ]

    if (
        removed_substitute is not None
        and team.captain_user_id == removed_substitute.user_id
    ):
        _, handover = tournament_participant_service._hand_over_captaincy_flush(
            team,
            [removed_substitute],
            tournament_repository.get_participants_for_team(team.id),
        )
        if handover is not None:
            return [handover]

    return []


def _reload(
    tournament_id: TournamentID, substitution_id: SubstitutionID
) -> Substitution:
    """Read the substitution back after a write of the same transaction."""
    substitution = tournament_substitute_repository.find_substitution(
        tournament_id, substitution_id
    )
    if substitution is None:
        raise ValueError(f'Unknown substitution ID "{substitution_id}"')

    return substitution


def _announce_requested(
    substitution: Substitution, *, initiator: User, occurred_at: datetime
) -> None:
    """Send `substitution_requested`; call it after the commit only."""
    signals.substitution_requested.send(
        None,
        event=SubstitutionRequestedEvent(
            occurred_at=occurred_at,
            initiator=initiator,
            tournament_id=substitution.tournament_id,
            substitution_id=substitution.id,
            team_id=substitution.team_id,
            outgoing_user_id=substitution.outgoing_user_id,
            candidate_user_id=substitution.candidate_user_id,
        ),
    )


def _announce_activated(
    substitution: Substitution, swap: _Swap, *, initiator: User
) -> None:
    """Send `substitution_activated`; call it after the commit only."""
    event = SubstitutionActivatedEvent(
        occurred_at=datetime.now(UTC),
        initiator=initiator,
        tournament_id=substitution.tournament_id,
        substitution_id=substitution.id,
        team_id=substitution.team_id,
        outgoing_user_id=substitution.outgoing_user_id,
        candidate_user_id=substitution.candidate_user_id,
    )
    _announce(signals.substitution_activated, event, swap, initiator=initiator)


def _announce(
    signal: NamedSignal,
    event: SubstitutionActivatedEvent | SubstitutionReturnedEvent,
    swap: _Swap,
    *,
    initiator: User,
) -> None:
    """Send the swap's signal, the captaincy handovers and the invitations."""
    with tournament_participant_service._dispatch_roster_invitations_after_signals(
        swap.pending_invitations
    ):
        signal.send(None, event=event)
        tournament_participant_service._send_captain_transferred(
            swap.handovers,
            event.tournament_id,
            occurred_at=event.occurred_at,
            initiator=initiator,
        )


def _stage_log_entry(
    event_type: str,
    tournament_id: TournamentID,
    initiator_id: UserID | None,
    substitution: Substitution,
    **details: Any,
) -> None:
    """Stage an audit entry for a substitution change (no commit)."""
    tournament_log_service.create_log_entry(
        event_type,
        tournament_id,
        initiator_id,
        data={
            'substitution_id': str(substitution.id),
            'team_id': str(substitution.team_id),
            'outgoing_participant_id': str(
                substitution.outgoing_participant_id
            ),
            'outgoing_user_id': str(substitution.outgoing_user_id),
            'candidate_user_id': str(substitution.candidate_user_id),
            **{k: v for k, v in details.items() if v is not None},
        },
        commit=False,
    )
