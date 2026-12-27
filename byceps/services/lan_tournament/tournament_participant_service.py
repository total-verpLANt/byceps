from collections.abc import Collection, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, UTC
from functools import wraps
import logging
from typing import Any, TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_service
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    signals,
    tournament_coin_service,
    tournament_domain_service,
    tournament_log_service,
    tournament_match_service,
    tournament_operational_service,
    tournament_repository,
    tournament_request_domain_service,
    tournament_ruling_repository,
    tournament_schedule_domain_service as schedule_domain,
    tournament_substitute_repository,
    tournament_team_search_repository,
    tournament_waitlist_repository,
)
from .events import (
    CaptainTransferredEvent,
    ParticipantJoinedEvent,
    ParticipantLeftEvent,
    TeamDeletedEvent,
    TeamMemberLeftEvent,
)
from .models.contestant_type import ContestantType
from .models.tournament_match import MatchInvitationID, TournamentMatchID
from .models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from .models.tournament_status import TournamentStatus
from .models.team_search import TeamInvitationStatus
from .models.tournament import Tournament, TournamentID
from .models.tournament_team import TournamentTeam, TournamentTeamID
from .models.waitlist_entry import WaitlistCloseReason

if TYPE_CHECKING:
    from .tournament_personal_repository import ContactSeat
    from .tournament_waitlist_service import PromotionOutcome


log = logging.getLogger(__name__)


SUBSTITUTED_OUT_ERROR = (
    'This player was substituted out. Return them through the substitution'
    ' first.'
)
DISQUALIFIED_ERROR = 'This user is disqualified from this tournament.'


def _rollback_roster_on_failure(operation):
    """Release roster locks and discard staged facts on Err or exception."""

    @wraps(operation)
    def wrapped(*args, **kwargs):
        try:
            result = operation(*args, **kwargs)
        except BaseException:
            tournament_repository.rollback_session()
            raise
        if result.is_err():
            tournament_repository.rollback_session()
        return result

    return wrapped


def _as_uuids(ids: Collection) -> set[UUID]:
    """Normalise IDs that may be plain `str` when they come from a URL."""
    return {i if isinstance(i, UUID) else UUID(str(i)) for i in ids}


def _lock_roster_matches_flush(
    tournament_id: TournamentID,
    *,
    participant_ids: Collection[TournamentParticipantID] = (),
    team_ids: Collection[TournamentTeamID] = (),
    members_locked: bool = False,
) -> list[TournamentMatchID]:
    """Lock teams, membership, then ordered matches under the tournament lock.

    Lock the existing graph before a removal can advance an opponent into a
    downstream match. Refresh only the affected contestants' existing matches.
    The caller sets `members_locked` after it locked every participant of
    the tournament in one statement. No commit, signals or queue operations
    occur here.
    """
    named_participants = {
        TournamentParticipantID(i) for i in _as_uuids(participant_ids)
    }
    named_teams = {TournamentTeamID(i) for i in _as_uuids(team_ids)}
    members = set(named_participants)
    for team_id in sorted(named_teams):
        tournament_repository.get_team_for_update(team_id)
        members.update(
            p.id for p in tournament_repository.get_participants_for_team(team_id)
        )
    if not members_locked:
        tournament_repository.get_participants_for_update(sorted(members))
    # Include confirmed assignments too: explicit team deletion historically
    # removes those rows as well, while ordinary roster changes preserve them.
    assignments = tournament_repository.get_contestants_for_tournament(
        tournament_id
    )
    affected = {
        match_id
        for match_id, contestants in assignments.items()
        for c in contestants
        if c.participant_id in named_participants or c.team_id in named_teams
    }
    matches = tournament_repository.get_matches_for_tournament(
        tournament_id
    )
    tournament_repository.lock_matches_for_update(
        sorted(match.id for match in matches)
    )
    return sorted(affected)


def _refresh_roster_matches_flush(
    match_ids: Collection[TournamentMatchID], *, occurred_at: datetime,
) -> Result[tuple[MatchInvitationID, ...], str]:
    """Refresh pairing/audience and collect durable IDs, without effects."""
    from . import tournament_readiness_service

    pending: set[MatchInvitationID] = set()
    for match_id in sorted(set(match_ids)):
        refreshed = tournament_readiness_service.refresh_pairing_and_invitations_flush(
            match_id, occurred_at=occurred_at
        )
        if refreshed.is_err():
            return Err(refreshed.unwrap_err())
        pending.update(refreshed.unwrap().pending_invitation_ids)
    return Ok(tuple(sorted(pending, key=str)))


def _operation_time_of(tournament: Tournament) -> datetime | None:
    """Return the shared time of a roster change, or `None` without a clock.

    Pass the tournament the owner read under its lock, and call it before
    the first change of a match entry. A tournament without known clock
    history has no timing facts to keep, so its writers sample their own
    time as they always did.
    """
    if not isinstance(tournament.operational_clock_activated_at, datetime):
        return None

    return tournament_repository.get_operation_time()


def _changed(changed_at: datetime | None) -> dict[str, Any]:
    """Return the `changed_at` keyword of a stamping writer, if any."""
    return {} if changed_at is None else {'changed_at': changed_at}


def _reconcile_roster_timing_flush(
    tournament_id: TournamentID, changed_at: datetime | None
) -> Result[None, str]:
    """Bring the due episodes in line with a removal, before the commit.

    Call it after the last match entry changed. The owner rolls back on
    `Err` or an exception, so the removal, its stamps and the episodes
    stay or go together.
    """
    if changed_at is None:
        return Ok(None)

    return tournament_operational_service.reconcile_due_matches_flush(
        tournament_id, occurred_at=changed_at
    )


@contextmanager
def _dispatch_roster_invitations_after_signals(
    invitation_ids: tuple[MatchInvitationID, ...],
):
    """Post-commit boundary: dispatch even when an existing listener fails."""
    from . import tournament_readiness_service

    try:
        yield
    finally:
        tournament_readiness_service.dispatch_pending_invitations(invitation_ids)


def _lock_optional_team_flush(
    tournament_id: TournamentID, team_id: TournamentTeamID | None,
) -> Result[list[TournamentMatchID], str]:
    if team_id is None:
        return Ok([])
    team = tournament_repository.find_team(team_id)
    if team is None or team.tournament_id != tournament_id:
        return Err('Team does not belong to this tournament.')
    team = tournament_repository.get_team_for_update(team_id)
    if team.removed_at is not None:
        return Err('Team does not belong to this tournament.')
    return Ok(_lock_roster_matches_flush(tournament_id, team_ids=[team_id]))


def _close_team_search_flush(
    tournament_id: TournamentID, user_id: UserID
) -> None:
    """Drop the post and close the invitations of a player who got a team.

    Flush only: the caller holds the tournament lock.
    """
    tournament_team_search_repository.delete_player_post_flush(
        tournament_id, user_id
    )
    tournament_team_search_repository.close_open_invitations_for_user_flush(
        tournament_id,
        user_id,
        status=TeamInvitationStatus.EXPIRED,
        closed_at=datetime.now(UTC),
    )


def _refuse_if_substituted_out(
    tournament_id: TournamentID, user_id: UserID
) -> Result[None, str]:
    """Refuse a user whose soft-deleted row an active substitution holds.

    `find_participant_by_user` sees active rows only, so a held original
    counts as unregistered. Call this before every create path, or the
    row is reactivated into another team and the original cannot return.
    """
    soft_deleted = tournament_repository.find_soft_deleted_participant_by_user(
        tournament_id, user_id
    )
    if soft_deleted is None:
        return Ok(None)

    held_ids = (
        tournament_substitute_repository.get_active_outgoing_participant_ids(
            [tournament_id]
        )
    )
    if soft_deleted.id in held_ids:
        return Err(SUBSTITUTED_OUT_ERROR)
    return Ok(None)


def _create_or_reactivate_participant(
    tournament_id: TournamentID,
    user_id: UserID,
    *,
    substitute_player: bool,
    team_id: TournamentTeamID | None,
    now: datetime | None = None,
    coin_cost_bound: int = 0,
) -> TournamentParticipant:
    """Create a new participant or reactivate a soft-deleted one.

    Snapshot `coin_cost_bound` on the row (the caller gates the coins with
    `require_free_coins_flush` or `require_overbook_ack_flush`) and close a
    still-open waitlist entry of the user as joined.

    Flushes only — caller is responsible for committing.
    """
    if now is None:
        now = datetime.now(UTC)

    soft_deleted = tournament_repository.find_soft_deleted_participant_by_user(
        tournament_id, user_id
    )
    if soft_deleted is not None:
        tournament_repository.reactivate_participant(
            soft_deleted.id,
            substitute_player=substitute_player,
            team_id=team_id,
            created_at=now,
            coin_cost_bound=coin_cost_bound,
        )
        participant = TournamentParticipant(
            id=soft_deleted.id,
            user_id=user_id,
            tournament_id=tournament_id,
            substitute_player=substitute_player,
            team_id=team_id,
            created_at=now,
            coin_cost_bound=coin_cost_bound,
        )
    else:
        participant_id = TournamentParticipantID(generate_uuid7())
        participant = TournamentParticipant(
            id=participant_id,
            user_id=user_id,
            tournament_id=tournament_id,
            substitute_player=substitute_player,
            team_id=team_id,
            created_at=now,
            coin_cost_bound=coin_cost_bound,
        )
        tournament_repository.create_participant(participant)

    stale_entry = tournament_waitlist_repository.find_open_entry_by_user(
        tournament_id, user_id
    )
    if stale_entry is not None:
        tournament_waitlist_repository.close_entry_flush(
            stale_entry.id,
            reason=WaitlistCloseReason.JOINED,
            closed_at=now,
            closed_by=None,
        )

    return participant


def run_due_actions(tournament_id: TournamentID) -> None:
    """Run overdue planned actions before a sign-up; never raise.

    It commits, so call it before any lock or pending change.
    """
    # Function-local: the schedule service imports this module indirectly.
    from . import tournament_schedule_service

    try:
        now = datetime.now(UTC)
        actions = tournament_schedule_service.get_open_actions(tournament_id)
        if any(action.due_at <= now for action in actions):
            tournament_schedule_service.run_due(tournament_id)
    except Exception as e:
        # `run_due` rolls back its own failed actions. Only a failed query
        # leaves the session unusable.
        if isinstance(e, SQLAlchemyError):
            tournament_repository.rollback_session()
        log.exception(
            'Could not run the due actions of tournament %s', tournament_id
        )


def is_registration_open(tournament: Tournament) -> bool:
    """Tell if players may sign up, late sign-up included.

    A writer calls it under the tournament lock.
    """
    has_matches = (
        tournament.tournament_status == TournamentStatus.REGISTRATION_CLOSED
        and tournament.details.late_signup
        and bool(
            tournament_repository.get_matches_for_tournament(tournament.id)
        )
    )
    return schedule_domain.accepts_registration(
        tournament, has_matches=has_matches
    )


def must_be_on_site_now(tournament: Tournament) -> bool:
    """Tell if a new player has to be on site already.

    While the players can still check in, the check-in enforces the rule
    instead.
    """
    if not tournament.details.onsite_only:
        return False

    closes_at = tournament.details.checkin_closes_at
    return not schedule_domain.has_checkin(tournament) or (
        closes_at is not None
        and tournament_request_domain_service.normalize_datetime_to_utc(
            closes_at
        )
        <= datetime.now(UTC)
    )


def check_onsite_signup(
    tournament: Tournament, user_id: UserID
) -> Result[None, str]:
    """Refuse a user who is not on site, if sign-up is for those only."""
    # Function-local: the check-in service imports this module.
    from . import tournament_checkin_service

    if must_be_on_site_now(
        tournament
    ) and tournament_checkin_service.get_missing_on_site(
        tournament.party_id, [user_id]
    ):
        return Err(tournament_checkin_service.NOT_ON_SITE_ERROR)

    return Ok(None)


def needs_team_to_sign_up(tournament: Tournament) -> bool:
    """Tell if players sign up only by creating or joining a team."""
    return (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )


def check_player_place(tournament: Tournament) -> Result[None, str]:
    """Check that there is a free place for one more participant."""
    # A team tournament limits teams; a stored `max_players` does not count.
    if needs_team_to_sign_up(tournament):
        return Ok(None)

    count_result = tournament_domain_service.validate_participant_count(
        tournament,
        tournament_repository.get_participant_count(tournament.id),
    )
    if count_result.is_err():
        return Err(count_result.unwrap_err())

    # With the automatic off, a free place stays reserved for the queue.
    if (
        not tournament.details.waitlist_auto_promote
        and any(
            entry.team_id is None
            for entry in tournament_waitlist_repository.get_open_entries(
                tournament.id
            )
        )
    ):
        return Err('Tournament is full.')

    return Ok(None)


def refuse_disqualified_flush(
    tournament_id: TournamentID, user_id: UserID
) -> Result[None, str]:
    """Refuse a disqualified user; call it after the tournament lock."""
    if tournament_ruling_repository.is_disqualified(tournament_id, user_id):
        return Err(DISQUALIFIED_ERROR)
    return Ok(None)


def check_new_signup_flush(
    tournament: Tournament, user_id: UserID
) -> Result[None, str]:
    """Check that the user may sign up now, under the tournament lock."""
    allowed = refuse_disqualified_flush(tournament.id, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    if not is_registration_open(tournament):
        return Err('Registration is not open for this tournament.')

    has_ticket = ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    )
    if not has_ticket:
        return Err('You must have a valid ticket for this party to join.')

    on_site = check_onsite_signup(tournament, user_id)
    if on_site.is_err():
        return Err(on_site.unwrap_err())

    existing = tournament_repository.find_participant_by_user(
        tournament.id, user_id
    )
    if existing is not None:
        return Err('User is already registered for this tournament.')

    return _refuse_if_substituted_out(tournament.id, user_id)


@_rollback_roster_on_failure
def join_tournament(
    tournament_id: TournamentID,
    user_id: UserID,
    *,
    substitute_player: bool = False,
    team_id: TournamentTeamID | None = None,
) -> Result[tuple[TournamentParticipant, ParticipantJoinedEvent], str]:
    """Register a user as participant in a tournament."""
    run_due_actions(tournament_id)

    # Waiting users take a free slot first. The pre-read is unlocked, the
    # promotion re-checks under the lock and commits before the join's own
    # transaction, which would roll the promotions back on an `Err`.
    if tournament_waitlist_repository.count_open_entries(tournament_id) > 0:
        from . import tournament_waitlist_service

        outcome = tournament_waitlist_service.promote_pending(
            tournament_id, initiator_id=user_id
        )
        if any(entry.user_id == user_id for entry, _ in outcome.promoted):
            # The promotion registered the caller and sent the signals and
            # the mail already: only report the registration.
            promoted = tournament_repository.find_participant_by_user(
                tournament_id, user_id
            )
            if promoted is not None:
                return Ok(
                    (
                        promoted,
                        ParticipantJoinedEvent(
                            occurred_at=promoted.created_at,
                            initiator=None,
                            tournament_id=tournament_id,
                            participant_id=promoted.id,
                        ),
                    )
                )

    # Use SELECT FOR UPDATE to prevent race conditions
    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if needs_team_to_sign_up(tournament):
        return Err('Sign up with a team: create one or join one.')

    allowed = check_new_signup_flush(tournament, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    place = check_player_place(tournament)
    if place.is_err():
        return Err(place.unwrap_err())

    locked = _lock_optional_team_flush(tournament_id, team_id)
    if locked.is_err():
        return Err(locked.unwrap_err())
    # Coins are free while a team waits.
    coin_cost_bound = 0
    if (
        team_id is None
        or tournament_waitlist_repository.find_open_entry_by_team(team_id)
        is None
    ):
        coin_cost = tournament_coin_service.require_free_coins_flush(
            tournament, user_id
        )
        if coin_cost.is_err():
            return Err(coin_cost.unwrap_err())
        coin_cost_bound = coin_cost.unwrap()
    participant = _create_or_reactivate_participant(
        tournament_id,
        user_id,
        substitute_player=substitute_player,
        team_id=team_id,
        coin_cost_bound=coin_cost_bound,
    )
    if team_id is not None:
        _close_team_search_flush(tournament_id, user_id)
        bench = _settle_substitutes_flush(
            tournament, team_id, bench_first_id=participant.id
        )
        if bench is not None:
            participant = replace(
                participant, substitute_player=participant.id in bench
            )
    refreshed = _refresh_roster_matches_flush(
        locked.unwrap(), occurred_at=participant.created_at
    )
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    tournament_repository.commit_session()

    event = ParticipantJoinedEvent(
        occurred_at=participant.created_at,
        initiator=None,
        tournament_id=tournament_id,
        participant_id=participant.id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        signals.participant_joined.send(None, event=event)

    return Ok((participant, event))


@_rollback_roster_on_failure
def admin_add_participant(
    tournament_id: TournamentID,
    user_id: UserID,
    *,
    substitute_player: bool = False,
    team_id: TournamentTeamID | None = None,
    initiator: User | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[tuple[TournamentParticipant, ParticipantJoinedEvent], str]:
    """Add a participant by admin (no ticket check).

    A running team tournament takes a new participant only as a
    replacement on a team. The team size limit applies, the tournament
    limit does not, because the replaced player stays registered.

    Binding the tournament's coins may overbook the user. That needs
    `ack_coin_overbook` and a reason, and marks the participant.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    allowed = refuse_disqualified_flush(tournament_id, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    is_team_tournament = (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )
    is_replacement = (
        is_team_tournament
        and team_id is not None
        and tournament.tournament_status
        in (TournamentStatus.ONGOING, TournamentStatus.PAUSED)
    )
    if not is_replacement and tournament.tournament_status not in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ):
        return Err('Participants can only be added during registration.')

    existing = tournament_repository.find_participant_by_user(
        tournament_id, user_id
    )
    if existing is not None:
        return Err('User is already registered for this tournament.')

    held = _refuse_if_substituted_out(tournament_id, user_id)
    if held.is_err():
        return Err(held.unwrap_err())

    if not is_team_tournament:
        current_count = tournament_repository.get_participant_count(
            tournament_id
        )
        count_result = tournament_domain_service.validate_participant_count(
            tournament, current_count
        )
        if count_result.is_err():
            return Err(count_result.unwrap_err())

    locked = _lock_optional_team_flush(tournament_id, team_id)
    if locked.is_err():
        return Err(locked.unwrap_err())
    if team_id is not None and tournament.max_team_roster is not None:
        members = tournament_repository.get_participants_for_team(team_id)
        if len(members) >= tournament.max_team_roster:
            return Err('Team is full.')
    roster_before = tournament_repository.get_participant_count(tournament_id)
    free_before = tournament_coin_service.snapshot_free_flush(
        tournament.party_id, [user_id]
    )
    # Coins are free while a team waits.
    waits = (
        team_id is not None
        and tournament_waitlist_repository.find_open_entry_by_team(team_id)
        is not None
    )
    participant = _create_or_reactivate_participant(
        tournament_id,
        user_id,
        substitute_player=substitute_player,
        team_id=team_id,
        coin_cost_bound=0 if waits else tournament.coin_cost,
    )
    if team_id is not None:
        _close_team_search_flush(tournament_id, user_id)
        bench = _settle_substitutes_flush(
            tournament, team_id, bench_first_id=participant.id
        )
        if bench is not None:
            participant = replace(
                participant, substitute_player=participant.id in bench
            )
    overbooked = tournament_coin_service.require_overbook_ack_flush(
        tournament,
        free_before,
        acknowledged=ack_coin_overbook,
        initiator_id=initiator.id if initiator is not None else None,
        reason=coin_overbook_reason,
        trigger='admin_add_participant',
    )
    if overbooked.is_err():
        return Err(overbooked.unwrap_err())
    refreshed = _refresh_roster_matches_flush(
        locked.unwrap(), occurred_at=participant.created_at
    )
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    if is_replacement:
        _stage_participant_log_entry(
            'participant-replacement-added',
            tournament_id,
            participant,
            initiator.id if initiator is not None else None,
            roster_before=roster_before,
            roster_after=tournament_repository.get_participant_count(
                tournament_id
            ),
        )
    tournament_repository.commit_session()

    event = ParticipantJoinedEvent(
        occurred_at=participant.created_at,
        initiator=initiator,
        tournament_id=tournament_id,
        participant_id=participant.id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        signals.participant_joined.send(None, event=event)

    return Ok((participant, event))


def _settle_substitutes_flush(
    tournament: Tournament,
    team_id: TournamentTeamID,
    *,
    bench_first_id: TournamentParticipantID | None = None,
) -> set[TournamentParticipantID] | None:
    from . import tournament_team_service

    return tournament_team_service.settle_substitutes_flush(
        tournament, team_id, bench_first_id=bench_first_id
    )


def _attach_member_flush(
    tournament: Tournament,
    team: TournamentTeam,
    user_id: UserID,
    *,
    now: datetime,
) -> TournamentParticipant:
    """Move the user's row to *team*, or create/reactivate it there.

    A captain of the previous team hands the role over to its
    longest-standing member. The previous team stays, even when it ends up
    empty. The caller holds the tournament lock, has refused a held
    original and has gated the candidate's coins with
    `require_free_coins_flush`: the row, new or moved, snapshots the
    tournament's current cost, the number the gate checked.
    """
    _close_team_search_flush(tournament.id, user_id)
    existing = tournament_repository.find_participant_by_user(
        tournament.id, user_id
    )
    if existing is None:
        return _create_or_reactivate_participant(
            tournament.id,
            user_id,
            substitute_player=False,
            team_id=team.id,
            now=now,
            coin_cost_bound=tournament.coin_cost,
        )

    previous_team = None
    if existing.team_id is not None and existing.team_id != team.id:
        previous_team = tournament_repository.find_team(existing.team_id)
    if previous_team is not None and previous_team.captain_user_id == user_id:
        # The emptied flag is ignored: no defwin, the team is not deleted.
        _hand_over_captaincy_flush(
            previous_team,
            [existing],
            tournament_repository.get_participants_for_team(previous_team.id),
        )

    moved = replace(
        existing,
        substitute_player=False,
        team_id=team.id,
        coin_cost_bound=tournament.coin_cost,
    )
    tournament_repository.reactivate_participant(
        moved.id,
        substitute_player=moved.substitute_player,
        team_id=moved.team_id,
        created_at=moved.created_at,
        coin_cost_bound=moved.coin_cost_bound,
        clear_coin_overbook=False,
    )
    return moved


def _soft_remove_member_flush(
    participant: TournamentParticipant, *, now: datetime
) -> None:
    """Set `removed_at` without defwin or forfeit (the team keeps members)."""
    tournament_repository.soft_delete_participants_by_ids({participant.id}, now)


def _reactivate_member_flush(
    participant: TournamentParticipant,
    team_id: TournamentTeamID,
    *,
    now: datetime,
    coin_cost_bound: int,
) -> TournamentParticipant:
    """Reactivate a soft-removed row in the team at the given coin cost.

    An old overbook marker goes: the caller checks the coins again.
    """
    _close_team_search_flush(participant.tournament_id, participant.user_id)
    tournament_repository.reactivate_participant(
        participant.id,
        substitute_player=False,
        team_id=team_id,
        created_at=now,
        coin_cost_bound=coin_cost_bound,
    )
    return replace(
        participant,
        substitute_player=False,
        team_id=team_id,
        created_at=now,
        removed_at=None,
        coin_cost_bound=coin_cost_bound,
    )


def _stage_participant_log_entry(
    event_type: str,
    tournament_id: TournamentID,
    participant: TournamentParticipant,
    initiator_id: UserID | None,
    *,
    roster_before: int,
    roster_after: int,
) -> None:
    """Stage an audit entry for a roster change (no commit).

    The roster is the number of active participants.
    """
    tournament_log_service.create_log_entry(
        event_type,
        tournament_id,
        initiator_id,
        data={
            'participant_id': str(participant.id),
            'user_id': str(participant.user_id),
            'team_id': (
                str(participant.team_id)
                if participant.team_id is not None
                else None
            ),
            'roster_before': roster_before,
            'roster_after': roster_after,
        },
        commit=False,
    )


@_rollback_roster_on_failure
def leave_tournament(
    tournament_id: TournamentID,
    participant_id: TournamentParticipantID,
) -> Result[ParticipantLeftEvent, str]:
    """Remove a participant from a tournament."""
    from . import tournament_waitlist_service

    tournament_repository.lock_tournament_for_update(tournament_id)

    participant = tournament_repository.find_participant_fresh(participant_id)
    if participant is None:
        tournament_repository.rollback_session()
        return Err('Participant not found.')

    if participant.tournament_id != tournament_id:
        tournament_repository.rollback_session()
        return Err('Participant does not belong to this tournament.')

    tournament = tournament_repository.get_tournament(tournament_id, fresh=True)
    if tournament.tournament_status not in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ):
        tournament_repository.rollback_session()
        return Err(
            'You can only leave before the tournament starts. '
            'Contact an admin to be removed.'
        )

    try:
        affected = _lock_roster_matches_flush(
            tournament_id, participant_ids=[participant_id],
            team_ids=[participant.team_id] if participant.team_id else [],
        )
        if participant.team_id is not None:
            team = tournament_repository.get_team(participant.team_id)
            others = [
                m
                for m in tournament_repository.get_participants_for_team(
                    team.id
                )
                if m.id != participant_id
            ]
            if team.captain_user_id == participant.user_id and others:
                return Err(
                    'Team captain cannot leave while team has other members. '
                    'Transfer captain role first or have other members leave.'
                )
        roster_before = tournament_repository.get_participant_count(
            tournament_id
        )
        _delete_participant_entries(
            tournament_id, [participant_id], confirmed_too=True
        )
        tournament_repository.clear_winner_participant_reference_flush(participant_id)
        tournament_repository.delete_participants_by_ids({participant_id})
        emptied_team_id = None
        if participant.team_id is not None:
            if others:
                _settle_substitutes_flush(tournament, participant.team_id)
            else:
                emptied_team_id = participant.team_id
                _delete_emptied_team_flush(
                    tournament_id,
                    emptied_team_id,
                    initiator_id=participant.user_id,
                )
        refreshed = _refresh_roster_matches_flush(affected, occurred_at=datetime.now(UTC))
        if refreshed.is_err():
            return Err(refreshed.unwrap_err())
        pending = refreshed.unwrap()
        roster_after = tournament_repository.get_participant_count(
            tournament_id
        )
        _stage_participant_log_entry(
            'participant-left',
            tournament_id,
            participant,
            participant.user_id,
            roster_before=roster_before,
            roster_after=roster_after,
        )
        promotion = tournament_waitlist_service.promote_after_free_slot_flush(
            tournament,
            now=datetime.now(UTC),
            initiator_id=participant.user_id,
        )
        tournament_repository.commit_session()
    except BaseException:
        tournament_repository.rollback_session()
        raise

    now = datetime.now(UTC)
    event = ParticipantLeftEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=tournament_id,
        participant_id=participant_id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        if emptied_team_id is not None:
            signals.team_deleted.send(
                None,
                event=TeamDeletedEvent(
                    occurred_at=now,
                    initiator=None,
                    tournament_id=tournament_id,
                    team_id=emptied_team_id,
                ),
            )
        signals.participant_left.send(None, event=event)
        tournament_waitlist_service.dispatch_promotion_signals(
            tournament_id, promotion, initiator=None
        )

    return Ok(event)


def _delete_emptied_team_flush(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    *,
    initiator_id: UserID | None,
) -> None:
    """Delete a team that lost its last member before the start.

    Flush only: the caller holds the tournament lock.
    """
    from . import tournament_team_service

    assignments = tournament_repository.get_contestants_for_tournament(
        tournament_id
    )
    tournament_team_service._remove_team_contestants_flush(
        team_id,
        [
            match_id
            for match_id, contestants in assignments.items()
            if any(c.team_id == team_id for c in contestants)
        ],
    )
    tournament_repository.remove_team_from_participants_flush(team_id)
    _close_team_substitutions_flush(
        tournament_id,
        team_id,
        now=datetime.now(UTC),
        initiator_id=initiator_id,
    )
    tournament_repository.delete_submissions_for_team_flush(team_id)
    tournament_repository.delete_team_flush(team_id)


def _delete_participant_entries(
    tournament_id: TournamentID,
    participant_ids: Collection[TournamentParticipantID],
    *,
    confirmed_too: bool,
) -> None:
    """Delete these participants' entries from the matches.

    A generated layout that was not started holds entries that reference
    the participants; the rows cannot go while they exist. Before the
    start, `confirmed_too` includes matches confirmed by then. The
    tournament row must be locked by the caller, the matches are locked
    here in ID order. Nothing is decided: the roster then differs from the
    layout.
    """
    entries: list[tuple[TournamentMatchID, TournamentParticipantID]] = []
    if confirmed_too:
        assignments = tournament_repository.get_contestants_for_tournament(
            tournament_id
        )
        entries = [
            (match_id, c.participant_id)
            for match_id, contestants in assignments.items()
            for c in contestants
            if c.participant_id in participant_ids
        ]
    else:
        for participant_id in participant_ids:
            found = tournament_repository.find_contestant_entries_for_participant_in_tournament(
                tournament_id, participant_id
            )
            entries.extend(
                (match.id, participant_id) for _contestant, match in found
            )

    tournament_repository.lock_matches_for_update(
        sorted({match_id for match_id, _ in entries})
    )

    for match_id, participant_id in entries:
        tournament_match_service._delete_contestant_from_match_flush(
            match_id, participant_id=participant_id
        )


def _remove_single_participant_bracket_aware(
    tournament: Tournament,
    participant: TournamentParticipant,
    now: datetime,
    *,
    initiator_id: UserID | None = None,
    soft_deleted: bool = False,
    changed_at: datetime | None = None,
    delete_emptied_team: bool = True,
) -> tuple[tournament_match_service.DefwinResult, TournamentTeamID | None]:
    """Remove one participant, handling bracket defwins if needed.

    Flushes but does NOT commit — caller owns the transaction.
    Returns (defwin_result, deleted_team_id).
    deleted_team_id is non-None only when removing this participant
    caused their team to become empty and the team was deleted: softly
    while the bracket is active, entirely before the start.
    `delete_emptied_team=False` leaves that last case to the caller.

    A solo player of an ended tournament goes like one of a running one:
    played results stay, the other side takes the open matches.
    """
    is_team_tournament = tournament.contestant_type == ContestantType.TEAM
    has_ended = tournament.tournament_status in (
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    )
    bracket_is_active = tournament.tournament_status in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    ) or (has_ended and not is_team_tournament)

    defwin = tournament_match_service.DefwinResult([], [], [])
    deleted_team_id: TournamentTeamID | None = None

    # Step 1: remove the participant row (soft or hard).
    if bracket_is_active:
        if not soft_deleted:
            tournament_repository.soft_delete_participants_by_ids(
                {participant.id}, now
            )
    else:
        _delete_participant_entries(
            tournament.id,
            [participant.id],
            confirmed_too=not has_ended,
        )
        tournament_repository.clear_winner_participant_reference_flush(participant.id)
        tournament_repository.delete_participants_by_ids({participant.id})

    # Step 2: handle bracket consequences.
    if bracket_is_active and not is_team_tournament:
        result = tournament_match_service.handle_defwin_for_removed_participant(
            tournament.id, participant.id,
            initiator_id=initiator_id,
            **_changed(changed_at),
        )
        defwin.advanced.extend(result.advanced)
        defwin.confirmed.extend(result.confirmed)
        defwin.completed.extend(result.completed)
    elif (
        bracket_is_active
        and is_team_tournament
        and participant.team_id is not None
    ):
        # Only forfeit/delete the team if it is now empty.
        remaining = tournament_repository.get_participants_for_team(
            participant.team_id
        )
        if not remaining:
            result = tournament_match_service.handle_defwin_for_removed_team(
                tournament.id, participant.team_id,
                initiator_id=initiator_id,
                **_changed(changed_at),
            )
            defwin.advanced.extend(result.advanced)
            defwin.confirmed.extend(result.confirmed)
            defwin.completed.extend(result.completed)
            tournament_repository.remove_team_from_participants_flush(
                participant.team_id
            )
            tournament_repository.soft_delete_team_flush(
                participant.team_id, now
            )
            _close_team_substitutions_flush(
                tournament.id,
                participant.team_id,
                now=now,
                initiator_id=initiator_id,
            )
            deleted_team_id = participant.team_id
    elif (
        delete_emptied_team
        and is_team_tournament
        and participant.team_id is not None
        and not has_ended
        and not tournament_repository.get_participants_for_team(
            participant.team_id
        )
    ):
        _delete_emptied_team_flush(
            tournament.id, participant.team_id, initiator_id=initiator_id
        )
        deleted_team_id = participant.team_id

    return defwin, deleted_team_id


def _close_team_substitutions_flush(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    *,
    now: datetime,
    initiator_id: UserID | None,
) -> None:
    """Close the substitutions of a removed team (flush only)."""
    from . import tournament_substitute_service

    tournament_substitute_service.close_team_substitutions_flush(
        tournament_id, team_id, now=now, initiator_id=initiator_id
    )


def _try_auto_release_after_defwin(
    tournament_id: TournamentID,
    defwin: tournament_match_service.DefwinResult,
    initiator_id: UserID | None,
) -> None:
    """Release the playoffs if the committed removal made that due.

    Call it after the commit. A defwin that confirmed a match can settle
    the last group match, and a removal alone can dissolve a blocking
    tie; nothing else would stage the draft or release then. Without an
    initiator there is nobody to confirm the byes, so nothing happens.
    """
    if initiator_id is None:
        return

    tournament = tournament_repository.get_tournament(tournament_id)
    if not tournament.has_playoffs:
        return

    from . import tournament_qualification_service

    tournament_qualification_service.auto_release_after_commit(
        tournament_id, triggered_by=initiator_id
    )


def _coin_snapshot_flush(tournament: Tournament) -> dict[UserID, int]:
    """Lock the coin accounts of the tournament's users, return free coins.

    Take it under the roster locks, before a removal that can put a
    contestant back in. Only a running tournament has contestants who
    are out. Return `{}` and lock nothing for any other tournament, and
    while the party runs no coins.
    """
    if tournament.tournament_status not in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    ):
        return {}

    if not tournament_coin_service.is_enabled(tournament.party_id):
        return {}

    user_ids = {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id, include_removed=True
        )
    }
    return tournament_coin_service.snapshot_free_flush(
        tournament.party_id, user_ids
    )


def _coin_gate_flush(
    tournament: Tournament,
    before: Mapping[UserID, int],
    *,
    ack_coin_overbook: bool,
    coin_overbook_reason: str | None,
    initiator_id: UserID | None,
    trigger: str,
) -> Result[None, str]:
    """Refuse the flushed removal if it overbooks coins and is not acknowledged.

    The caller rolls back on `Err`.
    """
    if not before:
        return Ok(None)

    gate = tournament_coin_service.require_overbook_ack_flush(
        tournament,
        before,
        acknowledged=ack_coin_overbook,
        initiator_id=initiator_id,
        reason=coin_overbook_reason,
        trigger=trigger,
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    return Ok(None)


@dataclass(frozen=True, kw_only=True)
class _Removal:
    """A flushed removal and what its commit owner announces."""

    tournament_id: TournamentID
    occurred_at: datetime
    team_id: TournamentTeamID | None
    deleted_team_id: TournamentTeamID | None
    left_events: tuple[ParticipantLeftEvent, ...]
    handovers: tuple['_CaptaincyHandover', ...]
    defwin: tournament_match_service.DefwinResult
    promotion: 'PromotionOutcome'
    pending_invitation_ids: tuple[MatchInvitationID, ...]


def _remove_participant_flush(
    tournament_id: TournamentID,
    participant_id: TournamentParticipantID,
    *,
    initiator: User | None,
    ack_coin_overbook: bool,
    coin_overbook_reason: str | None,
    delete_emptied_team: bool = True,
    tournament: Tournament | None = None,
    changed_at: datetime | None = None,
    trigger: str = 'admin_remove_participant',
) -> Result[_Removal, str]:
    """Do every step of a removal before the commit.

    The owner rolls back on `Err`. An owner that changed a result first
    passes the `tournament` it read before that change and the
    `changed_at` of the change.
    """
    from . import tournament_waitlist_service

    if tournament is None:
        tournament = tournament_repository.get_tournament_for_update(
            tournament_id
        )
    participant = tournament_repository.find_participant_fresh(participant_id)
    if participant is None:
        return Err('Participant not found.')

    if participant.tournament_id != tournament_id:
        return Err('Participant does not belong to this tournament.')

    participant_id = participant.id
    team_id = participant.team_id  # capture before removal

    affected = _lock_roster_matches_flush(
        tournament_id,
        participant_ids=[participant_id],
        team_ids=[team_id] if team_id else [],
    )
    handovers: list[_CaptaincyHandover] = []
    emptied = False
    if team_id is not None:
        # The members were locked above. A removed captain must not keep the
        # role: the team could not claim Ready and the ex-captain would keep
        # their kick rights.
        emptied, handover = _hand_over_captaincy_flush(
            tournament_repository.get_team(team_id),
            [participant],
            tournament_repository.get_participants_for_team(team_id),
        )
        if handover is not None:
            handovers.append(handover)

    # A team that keeps a member stays the same contestant.
    if changed_at is None and (
        tournament.contestant_type != ContestantType.TEAM or emptied
    ):
        changed_at = _operation_time_of(tournament)
    now = datetime.now(UTC)
    initiator_id = initiator.id if initiator is not None else None
    roster_before = tournament_repository.get_participant_count(tournament_id)
    before = _coin_snapshot_flush(tournament)
    defwin, deleted_team_id = _remove_single_participant_bracket_aware(
        tournament,
        participant,
        now,
        initiator_id=initiator_id,
        changed_at=changed_at,
        delete_emptied_team=delete_emptied_team,
    )
    if team_id is not None and deleted_team_id is None:
        _settle_substitutes_flush(tournament, team_id)
    gate = _coin_gate_flush(
        tournament,
        before,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
        initiator_id=initiator_id,
        trigger=trigger,
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    timed = _reconcile_roster_timing_flush(tournament_id, changed_at)
    if timed.is_err():
        return Err(timed.unwrap_err())
    affected.extend(event.match_id for event in defwin.advanced)
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=now)
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    _stage_participant_log_entry(
        'participant-removed',
        tournament_id,
        participant,
        initiator_id,
        roster_before=roster_before,
        roster_after=tournament_repository.get_participant_count(tournament_id),
    )
    promotion = tournament_waitlist_service.promote_after_free_slot_flush(
        tournament, now=now, initiator_id=initiator_id
    )

    return Ok(
        _Removal(
            tournament_id=tournament_id,
            occurred_at=now,
            team_id=team_id,
            deleted_team_id=deleted_team_id,
            left_events=(
                ParticipantLeftEvent(
                    occurred_at=now,
                    initiator=initiator,
                    tournament_id=tournament_id,
                    participant_id=participant_id,
                ),
            ),
            handovers=tuple(handovers),
            defwin=defwin,
            promotion=promotion,
            pending_invitation_ids=pending,
        )
    )


def _remove_team_flush(
    tournament: Tournament,
    team_id: TournamentTeamID,
    *,
    initiator: User,
    ack_coin_overbook: bool,
    coin_overbook_reason: str | None,
    changed_at: datetime | None = None,
    trigger: str,
) -> Result[_Removal, str]:
    """Remove a team with all its active members before the commit.

    All members go in one pass, so no walkover can crown one of them.
    Once the tournament runs, the team row stays. The caller holds the
    tournament lock, passes a tournament that has not ended and rolls
    back on `Err`.
    """
    from . import tournament_waitlist_service

    members = sorted(
        tournament_repository.get_participants_for_team(team_id),
        key=lambda m: (m.created_at, str(m.id)),
    )
    member_ids = {m.id for m in members}
    affected = _lock_roster_matches_flush(
        tournament.id, participant_ids=member_ids, team_ids=[team_id]
    )

    if changed_at is None:
        changed_at = _operation_time_of(tournament)
    now = datetime.now(UTC)
    roster = tournament_repository.get_participant_count(tournament.id)
    before = _coin_snapshot_flush(tournament)
    defwin = tournament_match_service.DefwinResult([], [], [])
    if tournament.tournament_status in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    ):
        tournament_repository.soft_delete_participants_by_ids(member_ids, now)
        tournament_repository.soft_delete_team_flush(team_id, now)
        _close_team_substitutions_flush(
            tournament.id, team_id, now=now, initiator_id=initiator.id
        )
        defwin = tournament_match_service.handle_defwin_for_removed_team(
            tournament.id,
            team_id,
            initiator_id=initiator.id,
            **_changed(changed_at),
        )
        tournament_repository.remove_team_from_participants_flush(team_id)
    else:
        tournament_repository.delete_participants_by_ids(member_ids)
        _delete_emptied_team_flush(
            tournament.id, team_id, initiator_id=initiator.id
        )

    gate = _coin_gate_flush(
        tournament,
        before,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
        initiator_id=initiator.id,
        trigger=trigger,
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    timed = _reconcile_roster_timing_flush(tournament.id, changed_at)
    if timed.is_err():
        return Err(timed.unwrap_err())
    affected.extend(event.match_id for event in defwin.advanced)
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=now)
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    for member in members:
        _stage_participant_log_entry(
            'participant-removed',
            tournament.id,
            member,
            initiator.id,
            roster_before=roster,
            roster_after=roster - 1,
        )
        roster -= 1
    promotion = tournament_waitlist_service.promote_after_free_slot_flush(
        tournament, now=now, initiator_id=initiator.id
    )

    return Ok(
        _Removal(
            tournament_id=tournament.id,
            occurred_at=now,
            team_id=team_id,
            deleted_team_id=team_id,
            left_events=tuple(
                ParticipantLeftEvent(
                    occurred_at=now,
                    initiator=initiator,
                    tournament_id=tournament.id,
                    participant_id=member.id,
                )
                for member in members
            ),
            handovers=(),
            defwin=defwin,
            promotion=promotion,
            pending_invitation_ids=pending,
        )
    )


def _send_removal_signals(removal: _Removal, *, initiator: User | None) -> None:
    """Announce a removal; call it after the commit only."""
    from . import tournament_waitlist_service

    tournament_id = removal.tournament_id
    for advanced in removal.defwin.advanced:
        signals.contestant_advanced.send(None, event=advanced)
    for confirmed in removal.defwin.confirmed:
        signals.match_confirmed.send(None, event=confirmed)
    for completed in removal.defwin.completed:
        signals.tournament_completed.send(None, event=completed)

    if removal.team_id is not None:
        for left_event in removal.left_events:
            signals.team_member_left.send(
                None,
                event=TeamMemberLeftEvent(
                    occurred_at=removal.occurred_at,
                    initiator=initiator,
                    tournament_id=tournament_id,
                    team_id=removal.team_id,
                    participant_id=left_event.participant_id,
                ),
            )

    _send_captain_transferred(
        removal.handovers,
        tournament_id,
        occurred_at=removal.occurred_at,
        initiator=initiator,
    )

    if removal.deleted_team_id is not None:
        signals.team_deleted.send(
            None,
            event=TeamDeletedEvent(
                occurred_at=removal.occurred_at,
                initiator=initiator,
                tournament_id=tournament_id,
                team_id=removal.deleted_team_id,
            ),
        )

    for left_event in removal.left_events:
        signals.participant_left.send(None, event=left_event)
    tournament_waitlist_service.dispatch_promotion_signals(
        tournament_id, removal.promotion, initiator=initiator
    )
    _try_auto_release_after_defwin(
        tournament_id,
        removal.defwin,
        initiator.id if initiator is not None else None,
    )


@_rollback_roster_on_failure
def admin_remove_participant(
    tournament_id: TournamentID,
    participant_id: TournamentParticipantID,
    *,
    initiator: User | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
    delete_emptied_team: bool = True,
) -> Result[ParticipantLeftEvent, str]:
    """Remove a participant from a tournament (admin action).

    Bracket-aware: handles defwins when bracket is active.
    Emits TeamMemberLeftEvent and TeamDeletedEvent when applicable.

    In a running tournament the removal can put contestants back in who
    were out, and their coins bind again. That needs `ack_coin_overbook`,
    a `coin_overbook_reason` and the `initiator` when it overbooks someone.

    A team that the removal empties before the start is deleted, unless
    `delete_emptied_team` is false.
    """
    removed = _remove_participant_flush(
        tournament_id,
        participant_id,
        initiator=initiator,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
        delete_emptied_team=delete_emptied_team,
    )
    if removed.is_err():
        return Err(removed.unwrap_err())
    removal = removed.unwrap()
    tournament_repository.commit_session()

    with _dispatch_roster_invitations_after_signals(
        removal.pending_invitation_ids
    ):
        _send_removal_signals(removal, initiator=initiator)

    return Ok(removal.left_events[0])


@_rollback_roster_on_failure
def remove_participants_without_tickets(
    tournament_id: TournamentID,
    party_id: PartyID,
    *,
    initiator_id: UserID | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[int, str]:
    """Remove all participants who don't have valid tickets.

    For team tournaments: transfers captain roles away from
    ticketless captains and cleans up teams left empty.

    In a running tournament the removals can put contestants back in who
    were out, and their coins bind again. That needs `ack_coin_overbook`,
    a `coin_overbook_reason` and the `initiator_id` when it overbooks
    someone.
    """
    from . import tournament_waitlist_service

    # Row-level lock to prevent concurrent modifications
    tournament_repository.lock_tournament_for_update(tournament_id)

    tournament = tournament_repository.get_tournament(tournament_id, fresh=True)
    if tournament.party_id != party_id:
        return Err('Party does not belong to this tournament.')
    if tournament.tournament_status not in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    ):
        return Err('Cannot remove participants in this tournament status.')

    now = datetime.now(UTC)

    participants = tournament_repository.get_participants_for_tournament(
        tournament_id
    )
    if not participants:
        tournament_repository.rollback_session()
        return Ok(0)

    # Reload cached membership under team/member locks before deciding who is
    # removed or who inherits captain authority.
    for team_id in sorted({p.team_id for p in participants if p.team_id is not None}):
        tournament_repository.get_team_for_update(team_id)
    participants = tournament_repository.get_participants_for_update(
        [p.id for p in participants]
    )

    participant_user_ids = {p.user_id for p in participants}
    users_with_tickets = ticket_service.select_ticket_users_for_party(
        participant_user_ids, party_id
    )
    ticketless = [
        p for p in participants if p.user_id not in users_with_tickets
    ]
    if not ticketless:
        tournament_repository.rollback_session()
        return Ok(0)

    is_team_tournament = tournament.contestant_type == ContestantType.TEAM

    affected = _lock_roster_matches_flush(
        tournament_id, participant_ids=[p.id for p in ticketless],
        team_ids={p.team_id for p in ticketless if p.team_id is not None},
        members_locked=True,
    )

    # Team tournaments: transfer captains + identify empty teams
    teams_to_delete: list[TournamentTeamID] = []
    handovers: list[_CaptaincyHandover] = []
    if is_team_tournament:
        teams_to_delete, handovers = _handle_team_captains(
            tournament_id, ticketless, participants
        )

    # A team that keeps a member stays the same contestant.
    changed_at = (
        _operation_time_of(tournament)
        if not is_team_tournament or teams_to_delete
        else None
    )

    defwin = tournament_match_service.DefwinResult([], [], [])
    before = _coin_snapshot_flush(tournament)

    bracket_is_active = tournament.tournament_status in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    )
    if not is_team_tournament:
        if bracket_is_active:
            # Remove the whole pass before any defwin: a completion one
            # triggers must not crown a contestant this pass removes.
            tournament_repository.soft_delete_participants_by_ids(
                {p.id for p in ticketless}, now
            )
        # Solo: delegate per-participant bracket logic to helper
        for p in ticketless:
            p_defwin, _ = _remove_single_participant_bracket_aware(
                tournament, p, now,
                initiator_id=initiator_id,
                soft_deleted=bracket_is_active,
                changed_at=changed_at,
            )
            defwin.advanced.extend(p_defwin.advanced)
            defwin.confirmed.extend(p_defwin.confirmed)
            defwin.completed.extend(p_defwin.completed)
    else:
        # Team: bulk-remove participant rows, then clean up empty teams
        ids_to_remove = {p.id for p in ticketless}
        if bracket_is_active:
            # Soft-delete: preserve match contestant FKs
            tournament_repository.soft_delete_participants_by_ids(
                ids_to_remove, now
            )
            for team_id in teams_to_delete:
                tournament_repository.soft_delete_team_flush(team_id, now)
                _close_team_substitutions_flush(
                    tournament_id,
                    team_id,
                    now=now,
                    initiator_id=initiator_id,
                )
        else:
            tournament_repository.delete_participants_by_ids(ids_to_remove)

        # Clean up empty teams (defwin + soft/hard delete)
        for team_id in teams_to_delete:
            if not bracket_is_active:
                _delete_emptied_team_flush(
                    tournament_id, team_id, initiator_id=initiator_id
                )
                continue
            result = tournament_match_service.handle_defwin_for_removed_team(
                tournament_id, team_id,
                initiator_id=initiator_id,
                **_changed(changed_at),
            )
            defwin.advanced.extend(result.advanced)
            defwin.confirmed.extend(result.confirmed)
            defwin.completed.extend(result.completed)
            tournament_repository.remove_team_from_participants_flush(team_id)

    if is_team_tournament:
        for team_id in {p.team_id for p in ticketless if p.team_id}:
            if team_id not in teams_to_delete:
                _settle_substitutes_flush(tournament, team_id)
    gate = _coin_gate_flush(
        tournament,
        before,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
        initiator_id=initiator_id,
        trigger='remove_participants_without_tickets',
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    timed = _reconcile_roster_timing_flush(tournament_id, changed_at)
    if timed.is_err():
        return Err(timed.unwrap_err())
    affected.extend(event.match_id for event in defwin.advanced)
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=now)
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()

    # One entry per removal, counted as if removed one by one.
    roster = len(participants)
    for p in ticketless:
        _stage_participant_log_entry(
            'participant-removed',
            tournament_id,
            p,
            initiator_id,
            roster_before=roster,
            roster_after=roster - 1,
        )
        roster -= 1

    promotion = tournament_waitlist_service.promote_after_free_slot_flush(
        tournament, now=now, initiator_id=initiator_id
    )

    # Single atomic commit
    tournament_repository.commit_session()

    # Dispatch all events after commit.
    # `ticketless` holds frozen domain model instances whose
    # attributes remain valid after DB deletion, so iterating
    # them here is safe.

    with _dispatch_roster_invitations_after_signals(pending):
        for event in defwin.advanced:
            signals.contestant_advanced.send(None, event=event)
        for event in defwin.confirmed:
            signals.match_confirmed.send(None, event=event)
        for event in defwin.completed:
            signals.tournament_completed.send(None, event=event)

        for p in ticketless:
            if is_team_tournament and p.team_id is not None:
                signals.team_member_left.send(
                    None,
                    event=TeamMemberLeftEvent(
                        occurred_at=now,
                        initiator=None,
                        tournament_id=tournament_id,
                        team_id=p.team_id,
                        participant_id=p.id,
                    ),
                )
            signals.participant_left.send(
                None,
                event=ParticipantLeftEvent(
                    occurred_at=now,
                    initiator=None,
                    tournament_id=tournament_id,
                    participant_id=p.id,
                ),
            )

        _send_captain_transferred(
            handovers, tournament_id, occurred_at=now, initiator=None
        )

        for team_id in teams_to_delete:
            signals.team_deleted.send(
                None,
                event=TeamDeletedEvent(
                    occurred_at=now,
                    initiator=None,
                    tournament_id=tournament_id,
                    team_id=team_id,
                ),
            )

        tournament_waitlist_service.dispatch_promotion_signals(
            tournament_id, promotion, initiator=None
        )
        _try_auto_release_after_defwin(tournament_id, defwin, initiator_id)

    return Ok(len(ticketless))


@dataclass(frozen=True)
class _CaptaincyHandover:
    team_id: TournamentTeamID
    old_captain_user_id: UserID
    new_captain_user_id: UserID


def _hand_over_captaincy_flush(
    team: TournamentTeam,
    removed: Collection[TournamentParticipant],
    members: Collection[TournamentParticipant],
) -> tuple[bool, _CaptaincyHandover | None]:
    """Give a leaving captain's role to the longest-standing remaining member.

    `members` are the team's active members before the removal. Return
    whether nobody remains, so the caller can clean up the team, and the
    handover that happened, if any. Flushes only; the caller owns the commit
    and announces the handover after it.
    """
    removed_ids = {p.id for p in removed}
    remaining = sorted(
        (m for m in members if m.id not in removed_ids),
        key=lambda m: m.created_at,
    )
    if not remaining:
        return True, None

    if any(p.user_id == team.captain_user_id for p in removed):
        new_captain_user_id = remaining[0].user_id
        tournament_repository.update_team_captain_flush(
            team.id, new_captain_user_id
        )
        return False, _CaptaincyHandover(
            team.id, team.captain_user_id, new_captain_user_id
        )
    return False, None


def _send_captain_transferred(
    handovers: Collection[_CaptaincyHandover],
    tournament_id: TournamentID,
    *,
    occurred_at: datetime,
    initiator: User | None,
) -> None:
    """Announce the handovers; call it after the commit only."""
    for handover in handovers:
        signals.captain_transferred.send(
            None,
            event=CaptainTransferredEvent(
                occurred_at=occurred_at,
                initiator=initiator,
                tournament_id=tournament_id,
                team_id=handover.team_id,
                old_captain_user_id=handover.old_captain_user_id,
                new_captain_user_id=handover.new_captain_user_id,
            ),
        )


def _handle_team_captains(
    tournament_id: TournamentID,
    ticketless: list[TournamentParticipant],
    all_participants: list[TournamentParticipant],
) -> tuple[list[TournamentTeamID], list[_CaptaincyHandover]]:
    """Transfer captain role away from ticketless captains.

    Returns the team IDs that will be empty after participant deletion
    (for subsequent cleanup by caller) and the handovers to announce
    after the commit.
    Does NOT commit — caller handles the transaction.
    """
    teams_to_delete: list[TournamentTeamID] = []
    handovers: list[_CaptaincyHandover] = []

    # Group ticketless participants by team
    teams_affected: dict[TournamentTeamID, list[TournamentParticipant]] = {}
    for p in ticketless:
        if p.team_id is not None:
            teams_affected.setdefault(p.team_id, []).append(p)

    if not teams_affected:
        return teams_to_delete, handovers

    # Build members-by-team from already-fetched participants
    members_by_team: dict[TournamentTeamID, list[TournamentParticipant]] = {}
    for p in all_participants:
        if p.team_id is not None:
            members_by_team.setdefault(p.team_id, []).append(p)

    # Single batch query for all affected teams
    teams_by_id = {
        t.id: t
        for t in tournament_repository.get_teams_by_ids(
            set(teams_affected.keys())
        )
    }

    for team_id, removed_members in teams_affected.items():
        team = teams_by_id.get(team_id)
        if team is None:
            continue  # Skip teams not found (data integrity edge case)
        emptied, handover = _hand_over_captaincy_flush(
            team, removed_members, members_by_team.get(team_id, [])
        )
        if emptied:
            # All members ticketless — team will be empty
            teams_to_delete.append(team_id)
        if handover is not None:
            handovers.append(handover)

    return teams_to_delete, handovers


def get_ticket_status_for_participants(
    tournament_id: TournamentID,
    party_id: PartyID,
    *,
    participants: list[TournamentParticipant] | None = None,
) -> tuple[set[UserID], list[TournamentParticipant]]:
    """Return (users_with_tickets, participants_without_tickets)."""
    if participants is None:
        participants = tournament_repository.get_participants_for_tournament(
            tournament_id
        )
    participant_user_ids = {p.user_id for p in participants}
    users_with_tickets = ticket_service.select_ticket_users_for_party(
        participant_user_ids, party_id
    )
    participants_without_tickets = [
        p for p in participants if p.user_id not in users_with_tickets
    ]
    return users_with_tickets, participants_without_tickets


def find_participant(
    participant_id: TournamentParticipantID,
) -> TournamentParticipant | None:
    """Return the participant, or `None` if not found."""
    return tournament_repository.find_participant(participant_id)


def get_participant(
    participant_id: TournamentParticipantID,
) -> TournamentParticipant:
    """Return the participant."""
    return tournament_repository.get_participant(participant_id)


def get_participants_for_tournament(
    tournament_id: TournamentID,
) -> list[TournamentParticipant]:
    """Return all participants for that tournament."""
    return tournament_repository.get_participants_for_tournament(tournament_id)


def get_teams_below_minimum_size(
    tournament_id: TournamentID,
    *,
    tournament: Tournament | None = None,
) -> list[tuple[TournamentTeam, int]]:
    """Return teams whose member count is below
    min_players_in_team."""
    if tournament is None:
        tournament = tournament_repository.get_tournament(tournament_id)
    if tournament.min_players_in_team is None:
        return []

    teams = tournament_repository.get_teams_for_tournament(tournament_id)
    if not teams:
        return []

    counts = tournament_repository.get_team_member_counts(tournament_id)
    result: list[tuple[TournamentTeam, int]] = []
    for team in teams:
        member_count = counts.get(team.id, 0)
        if member_count < tournament.min_players_in_team:
            result.append((team, member_count))
    return result


def get_seats_for_users(
    user_ids: set[UserID],
    party_id: PartyID,
) -> dict[UserID, str]:
    """Return seat labels for users at the given party.

    Issues a single batch query. Users without seats are omitted.
    """
    if not user_ids:
        return {}

    # Local imports to avoid circular dependency with seating/ticketing modules.
    from byceps.services.seating.dbmodels.seat import DbSeat
    from byceps.services.ticketing.dbmodels.ticket import DbTicket

    stmt = (
        select(DbTicket)
        .filter(DbTicket.party_id == party_id)
        .filter(DbTicket.used_by_id.in_(user_ids))
        .filter(DbTicket.revoked.is_(False))
        .filter(DbTicket.occupied_seat_id.is_not(None))
        .options(
            db.joinedload(DbTicket.occupied_seat).joinedload(DbSeat.area),
        )
    )
    tickets = db.session.scalars(stmt).all()

    result: dict[UserID, str] = {}
    for ticket in tickets:
        if ticket.used_by_id is None:
            continue
        if ticket.used_by_id in result:
            continue  # take first seat per user
        seat = ticket.occupied_seat
        if seat is None:
            continue
        label = seat.label or (seat.area.title if seat.area else None)
        if label is None:
            continue
        result[ticket.used_by_id] = label
    return result


def get_seat_links_for_users(
    user_ids: set[UserID],
    party_id: PartyID,
) -> dict[UserID, list['ContactSeat']]:
    """Return the seats users occupy at the party.

    The seats are ready for `render_seat_link`. Users without seats are
    omitted.
    """
    if not user_ids:
        return {}

    # Local import to avoid circular dependency with seating/ticketing modules.
    from .tournament_personal_repository import get_contact_seats

    return get_contact_seats(party_id, user_ids)
