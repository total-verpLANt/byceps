"""
byceps.services.lan_tournament.tournament_waitlist_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
import dataclasses
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

from byceps.services.ticketing import ticket_service
from byceps.services.user import user_service
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import (
    signals,
    tournament_coin_service,
    tournament_domain_service,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_waitlist_repository,
)
from .events import (
    ParticipantJoinedEvent,
    ParticipantPromotedEvent,
    ParticipantWaitlistedEvent,
    WaitlistPromotionSkippedEvent,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_participant import TournamentParticipant
from .models.waitlist_entry import (
    WaitlistCloseReason,
    WaitlistEntry,
    WaitlistEntryID,
)


WAITLIST_NOT_FULL_ERROR = 'The tournament has free places. Join it directly.'
WAITLIST_ALREADY_ERROR = 'You are already on the waitlist.'
WAITLIST_NOT_OPEN_ERROR = 'The waitlist is not open.'
WAITLIST_NO_ENTRY_ERROR = 'Waitlist entry not found.'
WAITLIST_REASON_REQUIRED_ERROR = 'A reason is required.'
# Same texts as `join_tournament`, so the German catalogue already has them.
WAITLIST_TICKET_REQUIRED_ERROR = (
    'You must have a valid ticket for this party to join.'
)
WAITLIST_ALREADY_REGISTERED_ERROR = (
    'User is already registered for this tournament.'
)

SKIP_NO_TICKET = 'No valid ticket for this party.'
# Mailed in the recipient's language: the German msgid is the coin service's.
SKIP_NO_COINS = tournament_coin_service.COIN_INSUFFICIENT_ERROR
SKIP_ACCOUNT_INACTIVE = 'account_inactive'
SKIP_HELD_ORIGINAL = 'held_original'

# Skip reasons that are audited but never shown or mailed to the user.
_INTERNAL_SKIP_REASONS = frozenset(
    {SKIP_ACCOUNT_INACTIVE, SKIP_HELD_ORIGINAL}
)


@dataclass(frozen=True, kw_only=True)
class PromotionOutcome:
    promoted: tuple[tuple[WaitlistEntry, TournamentParticipant], ...] = ()
    skipped: tuple[tuple[WaitlistEntry, str], ...] = ()


@tournament_participant_service._rollback_roster_on_failure
def join_waitlist(
    tournament_id: TournamentID, user_id: UserID
) -> Result[tuple[WaitlistEntry, ParticipantWaitlistedEvent], str]:
    """Put a user on the waitlist of a full tournament."""
    tournament_participant_service.run_due_actions(tournament_id)

    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if not tournament_participant_service.is_registration_open(tournament):
        return Err(WAITLIST_NOT_OPEN_ERROR)

    if not ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    ):
        return Err(WAITLIST_TICKET_REQUIRED_ERROR)

    on_site = tournament_participant_service.check_onsite_signup(
        tournament, user_id
    )
    if on_site.is_err():
        return Err(on_site.unwrap_err())

    existing = tournament_repository.find_participant_by_user(
        tournament_id, user_id
    )
    if existing is not None:
        return Err(WAITLIST_ALREADY_REGISTERED_ERROR)

    held = tournament_participant_service._refuse_if_substituted_out(
        tournament_id, user_id
    )
    if held.is_err():
        return Err(held.unwrap_err())

    open_entry = tournament_waitlist_repository.find_open_entry_by_user(
        tournament_id, user_id
    )
    if open_entry is not None:
        return Err(WAITLIST_ALREADY_ERROR)

    active_count = tournament_repository.get_participant_count(tournament_id)
    if not tournament_domain_service.is_tournament_full(
        tournament, active_count
    ):
        return Err(WAITLIST_NOT_FULL_ERROR)

    now = datetime.now(UTC)
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament_id, user_id, now
    )
    _stage_log_entry('participant-waitlisted', tournament_id, user_id, entry)
    tournament_repository.commit_session()

    event = ParticipantWaitlistedEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=tournament_id,
        entry_id=entry.id,
        user_id=user_id,
    )
    signals.participant_waitlisted.send(None, event=event)

    return Ok((entry, event))


@tournament_participant_service._rollback_roster_on_failure
def leave_waitlist(
    tournament_id: TournamentID, user_id: UserID
) -> Result[None, str]:
    """Take a user off the waitlist."""
    tournament_repository.lock_tournament_for_update(tournament_id)

    entry = tournament_waitlist_repository.find_open_entry_by_user(
        tournament_id, user_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    closed = tournament_waitlist_repository.close_entry_flush(
        entry.id,
        reason=WaitlistCloseReason.LEFT,
        closed_at=datetime.now(UTC),
        closed_by=user_id,
    )
    if not closed:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    _stage_log_entry('participant-waitlist-left', tournament_id, user_id, entry)
    tournament_repository.commit_session()

    return Ok(None)


@tournament_participant_service._rollback_roster_on_failure
def admin_prioritize_entry(
    tournament_id: TournamentID,
    entry_id: WaitlistEntryID,
    *,
    reason: str,
    initiator: User,
) -> Result[WaitlistEntry, str]:
    """Move an open entry to the head of the queue.

    The entry still passes the engine, so no check is skipped and the
    capacity is never exceeded.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if tournament.tournament_status not in (
        tournament_domain_service.WAITLIST_PROMOTION_STATES
    ):
        return Err(WAITLIST_NOT_OPEN_ERROR)

    reason = reason.strip()
    if not reason:
        return Err(WAITLIST_REASON_REQUIRED_ERROR)

    entry = tournament_waitlist_repository.find_open_entry(
        tournament_id, entry_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    now = datetime.now(UTC)
    prioritized = tournament_waitlist_repository.prioritize_entry_flush(
        entry.id, at=now, by=initiator.id
    )
    if not prioritized:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    _stage_log_entry(
        'participant-waitlist-prioritized',
        tournament_id,
        initiator.id,
        entry,
        reason=reason,
    )
    outcome = promote_after_free_slot_flush(
        tournament, now=now, initiator_id=initiator.id
    )
    tournament_repository.commit_session()

    dispatch_promotion_signals(tournament_id, outcome, initiator=initiator)

    updated = dataclasses.replace(
        entry, prioritized_at=now, prioritized_by=initiator.id
    )
    if any(promoted.id == entry.id for promoted, _ in outcome.promoted):
        updated = dataclasses.replace(
            updated,
            closed_at=now,
            close_reason=WaitlistCloseReason.PROMOTED,
        )

    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def admin_remove_entry(
    tournament_id: TournamentID,
    entry_id: WaitlistEntryID,
    *,
    reason: str,
    initiator: User,
) -> Result[None, str]:
    """Take a user off the waitlist (admin action)."""
    tournament_repository.lock_tournament_for_update(tournament_id)

    reason = reason.strip()
    if not reason:
        return Err(WAITLIST_REASON_REQUIRED_ERROR)

    entry = tournament_waitlist_repository.find_open_entry(
        tournament_id, entry_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    closed = tournament_waitlist_repository.close_entry_flush(
        entry.id,
        reason=WaitlistCloseReason.REMOVED,
        closed_at=datetime.now(UTC),
        closed_by=initiator.id,
    )
    if not closed:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    _stage_log_entry(
        'participant-waitlist-removed',
        tournament_id,
        initiator.id,
        entry,
        reason=reason,
    )
    tournament_repository.commit_session()

    return Ok(None)


def promote_pending(
    tournament_id: TournamentID, *, initiator_id: UserID | None
) -> PromotionOutcome:
    """Promote waiting users into free slots, in a transaction of its own."""
    try:
        tournament = tournament_repository.get_tournament_for_update(
            tournament_id
        )
        outcome = promote_after_free_slot_flush(
            tournament, now=datetime.now(UTC), initiator_id=initiator_id
        )
        tournament_repository.commit_session()
    except BaseException:
        tournament_repository.rollback_session()
        raise

    dispatch_promotion_signals(tournament_id, outcome, initiator=None)

    return outcome


def promote_after_free_slot_flush(
    tournament: Tournament, *, now: datetime, initiator_id: UserID | None
) -> PromotionOutcome:
    """Fill the free slots from the queue, skipping ineligible entries.

    Without a `max_players` cap every eligible entry is promoted.

    Flush only: the caller holds the tournament lock and commits.
    """
    if (
        tournament.tournament_status
        not in tournament_domain_service.WAITLIST_PROMOTION_STATES
    ):
        return PromotionOutcome()

    active_count = tournament_repository.get_participant_count(tournament.id)
    slots = tournament_domain_service.free_slots(tournament, active_count)
    if slots == 0:
        return PromotionOutcome()

    promoted: list[tuple[WaitlistEntry, TournamentParticipant]] = []
    skipped: list[tuple[WaitlistEntry, str]] = []

    open_entries = tournament_waitlist_repository.get_open_entries(
        tournament.id, for_update=True
    )
    # Lock every waiting user's account once, in ascending order, before the
    # loop: a lock per entry would follow the queue order instead.
    free: dict[UserID, int] | None = None
    if tournament.coin_cost > 0 and tournament_coin_service.is_enabled(
        tournament.party_id
    ):
        free = tournament_coin_service.snapshot_free_flush(
            tournament.party_id, {entry.user_id for entry in open_entries}
        )

    for entry in open_entries:
        if slots == 0:
            break

        existing = tournament_repository.find_participant_by_user(
            tournament.id, entry.user_id
        )
        if existing is not None:
            tournament_waitlist_repository.close_entry_flush(
                entry.id,
                reason=WaitlistCloseReason.JOINED,
                closed_at=now,
                closed_by=None,
            )
            continue

        refusal = _promotion_refusal(tournament, entry.user_id, free)
        if refusal is not None:
            if entry.last_skip_reason != refusal:
                _stage_log_entry(
                    'participant-promotion-skipped',
                    tournament.id,
                    initiator_id,
                    entry,
                    reason=refusal,
                )
                tournament_waitlist_repository.set_entry_skip_flush(
                    entry.id, reason=refusal, at=now
                )
                skipped.append((entry, refusal))
            continue

        # Close `PROMOTED` first: the create helper would close it `JOINED`.
        closed = tournament_waitlist_repository.close_entry_flush(
            entry.id,
            reason=WaitlistCloseReason.PROMOTED,
            closed_at=now,
            closed_by=None,
        )
        if not closed:
            continue

        participant = (
            tournament_participant_service._create_or_reactivate_participant(
                tournament.id,
                entry.user_id,
                substitute_player=False,
                team_id=None,
                coin_cost_bound=tournament.coin_cost,
            )
        )
        if free is not None:
            free[entry.user_id] -= tournament.coin_cost
        _stage_log_entry(
            'participant-promoted',
            tournament.id,
            initiator_id,
            entry,
            participant_id=str(participant.id),
        )
        promoted.append((entry, participant))
        if slots is not None:
            slots -= 1

    return PromotionOutcome(promoted=tuple(promoted), skipped=tuple(skipped))


def dispatch_promotion_signals(
    tournament_id: TournamentID,
    outcome: PromotionOutcome,
    *,
    initiator: User | None,
) -> None:
    """Send `participant_promoted`, `participant_joined` and
    `waitlist_promotion_skipped` after the commit.
    """
    for entry, participant in outcome.promoted:
        signals.participant_promoted.send(
            None,
            event=ParticipantPromotedEvent(
                occurred_at=participant.created_at,
                initiator=initiator,
                tournament_id=tournament_id,
                entry_id=entry.id,
                user_id=entry.user_id,
                participant_id=participant.id,
            ),
        )
        signals.participant_joined.send(
            None,
            event=ParticipantJoinedEvent(
                occurred_at=participant.created_at,
                initiator=None,
                tournament_id=tournament_id,
                participant_id=participant.id,
            ),
        )

    for entry, reason in outcome.skipped:
        if reason in _INTERNAL_SKIP_REASONS:
            continue

        signals.waitlist_promotion_skipped.send(
            None,
            event=WaitlistPromotionSkippedEvent(
                occurred_at=datetime.now(UTC),
                initiator=initiator,
                tournament_id=tournament_id,
                entry_id=entry.id,
                user_id=entry.user_id,
                reason=reason,
            ),
        )


def expire_open_entries_flush(
    tournament: Tournament, *, now: datetime, initiator_id: UserID | None
) -> int:
    """Close every open entry `EXPIRED` and stage one audit entry.

    Flush only: the caller holds the tournament lock and commits. Nothing is
    staged when no entry was open.
    """
    count = (
        tournament_waitlist_repository.close_open_entries_for_tournament_flush(
            tournament.id,
            reason=WaitlistCloseReason.EXPIRED,
            closed_at=now,
            closed_by=None,
        )
    )
    if count:
        tournament_log_service.create_log_entry(
            'participant-waitlist-expired',
            tournament.id,
            initiator_id,
            data={'count': count},
            commit=False,
        )

    return count


def _promotion_refusal(
    tournament: Tournament,
    user_id: UserID,
    free: Mapping[UserID, int] | None,
) -> str | None:
    """Return why the user cannot be promoted now, or `None`.

    `free` holds the free coins of the waiting users, or is `None` when the
    tournament binds no coins.
    """
    if user_service.find_active_user(user_id) is None:
        return SKIP_ACCOUNT_INACTIVE

    if tournament_participant_service._refuse_if_substituted_out(
        tournament.id, user_id
    ).is_err():
        return SKIP_HELD_ORIGINAL

    if not ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    ):
        return SKIP_NO_TICKET

    if free is not None and free[user_id] < tournament.coin_cost:
        return SKIP_NO_COINS

    return None


def _stage_log_entry(
    event_type: str,
    tournament_id: TournamentID,
    initiator_id: UserID | None,
    entry: WaitlistEntry,
    **details: Any,
) -> None:
    """Stage an audit entry for a waitlist change (no commit)."""
    tournament_log_service.create_log_entry(
        event_type,
        tournament_id,
        initiator_id,
        data={
            'entry_id': str(entry.id),
            'user_id': str(entry.user_id),
            **details,
        },
        commit=False,
    )
