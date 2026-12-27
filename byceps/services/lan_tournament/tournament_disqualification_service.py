"""
byceps.services.lan_tournament.tournament_disqualification_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Exclude a player or a team from a tournament, and lift that again.
"""

from dataclasses import dataclass
from datetime import datetime, UTC
from typing import cast

from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_ruling_service,
    tournament_substitute_repository,
    tournament_substitute_service,
    tournament_team_search_service,
)
from .models.match_ruling import RulingKind, TournamentDisqualificationID
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import MatchInvitationID, TournamentMatchID
from .models.tournament_participant import TournamentParticipantID
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeamID


# Keep these static msgids; the views translate them.
TOURNAMENT_ENDED_ERROR = (
    'Nobody can be disqualified after the tournament has ended.'
)
NOT_FOUND_ERROR = 'Disqualification not found.'
ALREADY_LIFTED_ERROR = 'The disqualification has already been lifted.'

_ENDED_STATUSES = frozenset(
    {TournamentStatus.COMPLETED, TournamentStatus.CANCELLED}
)


@dataclass(frozen=True, kw_only=True)
class _Side:
    """Who is disqualified: one player, or a team with its members."""

    user_ids: tuple[UserID, ...]
    team_name: str | None
    participant_id: TournamentParticipantID | None = None
    team_id: TournamentTeamID | None = None
    substituted_out: bool = False


@tournament_participant_service._rollback_roster_on_failure
def disqualify(
    tournament_id: TournamentID,
    *,
    participant_id: TournamentParticipantID | None = None,
    team_id: TournamentTeamID | None = None,
    public_text: str,
    internal_note: str | None = None,
    initiator: User,
    match_id: TournamentMatchID | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[None, str]:
    """Disqualify a player or a team and remove them, atomically.

    A team means every active member. With `match_id`, that match is
    decided against them first. A substituted-out player is only banned:
    nobody is removed, and they take no match decision.
    """
    if (participant_id is None) == (team_id is None):
        raise ValueError('Give either a participant or a team.')

    normalized = tournament_ruling_service._normalize_text(public_text)
    internal_note = tournament_ruling_service._normalize_text(internal_note)
    checked = tournament_ruling_service._check_texts(
        RulingKind.DISQUALIFICATION, None, normalized, internal_note
    )
    if checked.is_err():
        return Err(checked.unwrap_err())
    public_text = cast(str, normalized)  # The check requires it.

    # Read before the decision: a final completes the tournament, but
    # the removal still has to treat its bracket as running.
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    if tournament.tournament_status in _ENDED_STATUSES:
        return Err(TOURNAMENT_ENDED_ERROR)

    found = _find_side(tournament, participant_id, team_id)
    if found.is_err():
        return Err(found.unwrap_err())
    side = found.unwrap()
    if side.substituted_out:
        if match_id is not None:
            return Err('Participant not found.')
        # Nothing is removed, so only the row tells a second submit apart.
        allowed = tournament_participant_service.refuse_disqualified_flush(
            tournament.id, side.user_ids[0]
        )
        if allowed.is_err():
            return Err(allowed.unwrap_err())

    decision = None
    if match_id is not None:
        match_id = tournament_match_service._as_match_id(match_id)
        match = tournament_repository.find_match(match_id)
        if match is None or match.tournament_id != tournament.id:
            return Err('Match not found.')
        decided = tournament_ruling_service.decide_match_flush(
            match_id,
            initiator.id,
            kind=RulingKind.DISQUALIFICATION,
            subject_id=cast(
                tournament_ruling_service.SideID,
                side.team_id or side.participant_id,
            ),
            public_text=public_text,
            internal_note=internal_note,
        )
        if decided.is_err():
            return Err(decided.unwrap_err())
        decision = decided.unwrap()
    changed_at = decision.changed_at if decision else None

    # Stored before the removal, so that a waitlist promotion sees them.
    _create_disqualifications_flush(
        tournament.id,
        side,
        public_text,
        internal_note,
        initiator.id,
        match_id=match_id,
        created_at=changed_at,
    )
    for user_id in side.user_ids:
        tournament_team_search_service.close_for_disqualified_flush(
            tournament.id, user_id, initiator_id=initiator.id
        )
    tournament_substitute_service.close_candidate_offers_flush(
        tournament.id,
        side.user_ids,
        now=datetime.now(UTC),
        initiator_id=initiator.id,
    )

    removal = None
    if side.team_id is not None:
        removed = tournament_participant_service._remove_team_flush(
            tournament,
            side.team_id,
            initiator=initiator,
            ack_coin_overbook=ack_coin_overbook,
            coin_overbook_reason=coin_overbook_reason,
            changed_at=changed_at,
            trigger='disqualify',
        )
        if removed.is_err():
            return Err(removed.unwrap_err())
        removal = removed.unwrap()
    elif not side.substituted_out:
        removed = tournament_participant_service._remove_participant_flush(
            tournament.id,
            cast(TournamentParticipantID, side.participant_id),
            initiator=initiator,
            ack_coin_overbook=ack_coin_overbook,
            coin_overbook_reason=coin_overbook_reason,
            tournament=tournament,
            changed_at=changed_at,
            trigger='disqualify',
        )
        if removed.is_err():
            return Err(removed.unwrap_err())
        removal = removed.unwrap()

    data = _log_data(side, public_text, match_id)
    if internal_note is not None:
        data['internal_note'] = 'present'
    tournament_log_service.create_log_entry(
        'participant-disqualified',
        tournament.id,
        initiator.id,
        data=data,
        commit=False,
    )

    pending: tuple[MatchInvitationID, ...] = ()
    if decision is not None:
        # After the removal, so that nobody is invited to a gone pairing.
        pending = tournament_match_service._pending_invitations_flush(
            {event.match_id for event in decision.confirmation[4]},
            decision.confirmation[0].occurred_at,
        )
    tournament_repository.commit_session()

    if removal is None:
        return Ok(None)

    with tournament_participant_service._dispatch_roster_invitations_after_signals(
        removal.pending_invitation_ids
    ):
        if decision is not None:
            tournament_match_service._dispatch_confirmation_effects(
                *decision.confirmation, pending
            )
        tournament_participant_service._send_removal_signals(
            removal, initiator=initiator
        )

    return Ok(None)


@tournament_participant_service._rollback_roster_on_failure
def lift(
    disqualification_id: TournamentDisqualificationID, initiator_id: UserID
) -> Result[None, str]:
    """Lift a disqualification; results stay and nobody is added again."""
    found = tournament_ruling_repository.find_disqualification(
        disqualification_id
    )
    if found is None:
        return Err(NOT_FOUND_ERROR)

    tournament_repository.lock_tournament_for_update(found.tournament_id)
    lifted = tournament_ruling_repository.lift_disqualification_flush(
        disqualification_id, initiator_id
    )
    if lifted is None:
        return Err(ALREADY_LIFTED_ERROR)

    side = _Side(user_ids=(lifted.user_id,), team_name=lifted.team_name)
    tournament_log_service.create_log_entry(
        'disqualification-lifted',
        lifted.tournament_id,
        initiator_id,
        data=_log_data(side, lifted.public_text, lifted.match_id),
        commit=False,
    )
    tournament_repository.commit_session()

    return Ok(None)


def _find_side(
    tournament: Tournament,
    participant_id: TournamentParticipantID | None,
    team_id: TournamentTeamID | None,
) -> Result[_Side, str]:
    """Return who is to be disqualified; the caller holds the lock."""
    if team_id is not None:
        team = tournament_repository.find_team(team_id)
        if (
            team is None
            or team.tournament_id != tournament.id
            or team.removed_at is not None
        ):
            return Err('Team not found.')
        members = sorted(
            tournament_repository.get_participants_for_team(team.id),
            key=lambda m: (m.created_at, str(m.id)),
        )
        if not members:
            return Err('Participant not found.')
        return Ok(
            _Side(
                user_ids=tuple(m.user_id for m in members),
                team_name=team.name,
                team_id=team.id,
            )
        )

    participant = tournament_repository.find_participant_fresh(
        cast(TournamentParticipantID, participant_id)
    )
    if participant is None or participant.tournament_id != tournament.id:
        return Err('Participant not found.')
    substituted_out = participant.removed_at is not None
    if substituted_out and participant.id not in (
        tournament_substitute_repository.get_active_outgoing_participant_ids(
            [tournament.id]
        )
    ):
        return Err('Participant not found.')
    team_name = None
    if participant.team_id is not None:
        team_name = tournament_repository.get_team(participant.team_id).name
    return Ok(
        _Side(
            user_ids=(participant.user_id,),
            team_name=team_name,
            participant_id=participant.id,
            substituted_out=substituted_out,
        )
    )


def _create_disqualifications_flush(
    tournament_id: TournamentID,
    side: _Side,
    public_text: str,
    internal_note: str | None,
    initiator_id: UserID,
    *,
    match_id: TournamentMatchID | None,
    created_at: datetime | None,
) -> None:
    """Store one row for each user; an active one stays as it is."""
    disqualified = tournament_ruling_repository.get_disqualified_user_ids(
        tournament_id
    )
    for user_id in side.user_ids:
        if user_id in disqualified:
            continue
        tournament_ruling_repository.create_disqualification_flush(
            tournament_id,
            user_id,
            public_text,
            initiator_id,
            team_name=side.team_name,
            match_id=match_id,
            internal_note=internal_note,
            created_at=created_at,
        )


def _log_data(
    side: _Side, public_text: str, match_id: TournamentMatchID | None
) -> dict[str, object]:
    """Return the audit data, in the keys the audit page reads."""
    data: dict[str, object] = {}
    if side.team_id is not None:
        data['user_ids'] = [str(user_id) for user_id in side.user_ids]
    else:
        data['user_id'] = str(side.user_ids[0])
    if side.team_name is not None:
        data['team_name'] = side.team_name
    if match_id is not None:
        data['match_id'] = str(match_id)
    data['public_text'] = public_text
    return data
