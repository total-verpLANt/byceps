"""
byceps.services.lan_tournament.tournament_coin_history_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Record when tournaments bind coins and give them back.

Which coins are bound is derived, not stored. So the recorder compares
the current bindings with the recorded ones and stores the difference. A
change it missed is recorded by its next run.
"""

from datetime import datetime, UTC
import logging

from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from . import (
    tournament_coin_repository,
    tournament_coin_service,
    tournament_repository,
    tournament_waitlist_repository,
)
from .models.coin import (
    CoinMovement,
    CoinMovementID,
    CoinMovementKind,
    RecordedBinding,
)
from .models.tournament_status import TournamentStatus


logger = logging.getLogger(__name__)


def record_all() -> None:
    """Record the movements of every party that uses coins.

    Call it after the commit: it discards what is still pending in the
    session. Never raises.
    """
    try:
        tournament_repository.rollback_session()
        for party_id in tournament_coin_repository.get_party_ids_with_coins():
            record_movements(party_id)
    except Exception:
        logger.exception('Could not record the coin movements')
        tournament_repository.rollback_session()


def record_party(party_id: PartyID) -> None:
    """Record the movements of one party, if it uses coins.

    Like `record_all`, it discards what is pending and never raises. It
    does not wait for another recorder of the party.
    """
    try:
        tournament_repository.rollback_session()
        if tournament_coin_service.is_enabled(party_id):
            record_movements(party_id, skip_locked=True)
    except Exception:
        logger.exception('Could not record the coin movements')
        tournament_repository.rollback_session()


def record_movements(
    party_id: PartyID, *, skip_locked: bool = False
) -> list[CoinMovement]:
    """Store what changed since the last run, and return it.

    With `skip_locked`, return nothing if another run holds the lock; a
    later run records the difference.
    """
    locked = tournament_coin_repository.lock_settings(
        party_id, skip_locked=skip_locked
    )
    if skip_locked and not locked:
        tournament_repository.rollback_session()
        return []

    recorded = {
        binding.participant_id: binding
        for binding in tournament_coin_repository.get_recorded_bindings(
            party_id
        )
    }
    current = {
        binding.participant_id: RecordedBinding(
            user_id=user_id,
            participant_id=binding.participant_id,
            tournament_id=binding.tournament_id,
            tournament_name=binding.tournament_name,
            cost=binding.cost,
        )
        for user_id, bindings in tournament_coin_service.get_paid_bindings(
            party_id
        ).items()
        for binding in bindings
    }

    changes = [
        (
            binding,
            CoinMovementKind.COST_CHANGED
            if participant_id in recorded
            else CoinMovementKind.BOUND,
            (recorded[participant_id].cost if participant_id in recorded else 0)
            - binding.cost,
        )
        for participant_id, binding in current.items()
    ]
    changes += [
        (binding, _release_kind(binding), binding.cost)
        for participant_id, binding in recorded.items()
        if participant_id not in current
    ]
    changes = [change for change in changes if change[2] != 0]
    if not changes:
        tournament_repository.rollback_session()
        return []

    now = datetime.now(UTC)
    joined_at = {}
    if not tournament_coin_repository.has_movements(party_id):
        # The first run finds sign-ups that are older than the history.
        rows = tournament_coin_repository.get_participation_rows(party_id, None)
        joined_at = {p.id: p.created_at for p, _, _ in rows}

    movements = [
        CoinMovement(
            id=CoinMovementID(generate_uuid7()),
            party_id=party_id,
            user_id=binding.user_id,
            participant_id=binding.participant_id,
            tournament_id=binding.tournament_id,
            tournament_name=binding.tournament_name,
            kind=kind,
            delta=delta,
            occurred_at=joined_at.get(binding.participant_id, now),
        )
        for binding, kind, delta in changes
    ]
    tournament_coin_repository.add_movements_flush(movements)
    tournament_repository.commit_session()
    return movements


def _release_kind(binding: RecordedBinding) -> CoinMovementKind:
    """Return why the participation no longer holds coins."""
    tournament = tournament_repository.find_tournament(binding.tournament_id)
    if tournament is None:
        return CoinMovementKind.TOURNAMENT_DELETED

    if tournament.tournament_status in (
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    ):
        return CoinMovementKind.TOURNAMENT_ENDED

    participant = tournament_repository.find_participant(binding.participant_id)
    if participant is None or participant.removed_at is not None:
        return CoinMovementKind.LEFT

    if (
        participant.team_id is not None
        and participant.team_id
        in tournament_waitlist_repository.get_waiting_team_ids(tournament.id)
    ):
        return CoinMovementKind.WAITLISTED

    return CoinMovementKind.ELIMINATED
