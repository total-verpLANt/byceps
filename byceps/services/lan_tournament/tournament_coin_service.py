"""
byceps.services.lan_tournament.tournament_coin_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from datetime import datetime, UTC
from functools import wraps
import logging
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from byceps.services.party.models import PartyID
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_coin_repository,
    tournament_domain_service,
    tournament_elimination_service,
    tournament_log_service,
    tournament_repository,
    tournament_waitlist_repository,
)
from .db_error_helpers import extract_constraint_name
from .models.coin import (
    CoinAccount,
    CoinBalance,
    CoinBinding,
    PartyCoinSettings,
)
from .models.contestant_type import ContestantType
from .models.tournament import Tournament, TournamentID
from .models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from .models.tournament_status import TournamentStatus
from .tournament_elimination_domain_service import (
    OutReason,
    participant_out_reason,
)


COIN_INSUFFICIENT_ERROR = 'Not enough free coins.'
COIN_OVERBOOK_ACK_REQUIRED_ERROR = (
    'This change overbooks the coins of at least one participant. Check the'
    ' coin bindings and confirm the coin overbooking to continue.'
)
COIN_OVERBOOK_ADMIN_REQUIRED_ERROR = (
    'This change overbooks the coins of at least one participant. An admin'
    ' must confirm it in the admin area.'
)
COIN_CONFLICT_START_ACK_REQUIRED_ERROR = (
    'Participants have more coins bound than they own. Confirm to start anyway.'
)
# The one msgid with a placeholder: the view formats it, never the service.
COIN_ENABLE_CONFIRM_REQUIRED_ERROR = (
    'This change puts %(count)s users over their coin budget. Confirm to'
    ' continue.'
)
COIN_SETTINGS_STALE_ERROR = (
    'The coin settings changed meanwhile. Reload the page and try again.'
)
# Same text as the waitlist and substitute services, so German exists.
COIN_REASON_REQUIRED_ERROR = 'A reason is required.'
COIN_DEFAULT_RANGE_ERROR = 'The default coins are out of range.'
COIN_ADJUSTMENT_RANGE_ERROR = 'The adjustment is out of range.'
COIN_ADJUSTMENT_STALE_ERROR = (
    'The coins of this user changed meanwhile. Check the balance and try again.'
)

# Mirrors the CHECK bounds of migration 030.
_MAX_COINS = 10_000
_ADJUSTMENT_CONSTRAINT = 'ck_lan_tournament_coin_accounts_adjustment'

_TERMINAL_STATUSES = frozenset(
    {TournamentStatus.COMPLETED, TournamentStatus.CANCELLED}
)

_Row = tuple[TournamentParticipant, TournamentStatus, str]

logger = logging.getLogger(__name__)


def _rollback_on_failure[**P, T](
    operation: Callable[P, Result[T, str]],
) -> Callable[P, Result[T, str]]:
    """Release locks and discard staged writes on `Err` or an exception."""

    @wraps(operation)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> Result[T, str]:
        try:
            result = operation(*args, **kwargs)
        except BaseException:
            tournament_repository.rollback_session()
            raise
        if result.is_err():
            tournament_repository.rollback_session()
        return result

    return wrapped


# -------------------------------------------------------------------- #
# reads


def is_enabled(party_id: PartyID) -> bool:
    """Tell if the party runs the coin budget."""
    settings = tournament_coin_repository.find_settings(party_id)
    return settings is not None and settings.enabled


def get_balance(party_id: PartyID, user_id: UserID) -> CoinBalance:
    """Return what the user owns, holds and has left (unlocked read)."""
    return get_balances(party_id, [user_id])[user_id]


def get_balances(
    party_id: PartyID, user_ids: Collection[UserID] | None = None
) -> dict[UserID, CoinBalance]:
    """Return the balances of the users, keyed by the IDs passed in.

    `None` selects the users who hold coins or have an account. This is
    an unlocked read: a writer must lock the accounts first.
    """
    return _balances_of(
        party_id,
        tournament_coin_repository.find_settings(party_id),
        tournament_coin_repository.get_accounts(party_id),
        user_ids,
    )


def get_paid_bindings(
    party_id: PartyID,
) -> dict[UserID, tuple[CoinBinding, ...]]:
    """Return the bindings that cost coins now, by user."""
    return _load_bindings(party_id, None, paid_only=True)


def get_conflicts(party_id: PartyID) -> list[CoinBalance]:
    """Return the balances of the users who hold more coins than they own."""
    settings = tournament_coin_repository.find_settings(party_id)
    if settings is None or not settings.enabled:
        return []

    balances = _balances_of(
        party_id,
        settings,
        tournament_coin_repository.get_accounts(party_id),
        None,
    )
    return [b for b in balances.values() if _in_conflict(b)]


def lacks_free_coins(tournament: Tournament, balance: CoinBalance) -> bool:
    """Tell if `require_free_coins_flush` would refuse this balance.

    Only meaningful while coins are enabled.
    """
    return tournament.coin_cost > 0 and balance.free < tournament.coin_cost


def get_short_balances(
    tournament: Tournament, user_ids: Collection[UserID]
) -> dict[UserID, CoinBalance]:
    """Return the balances of the users who lack the coins to take a place
    in the tournament. Nobody lacks any while coins are disabled or the
    tournament is free.
    """
    if (
        not user_ids
        or tournament.coin_cost <= 0
        or not is_enabled(tournament.party_id)
    ):
        return {}

    return {
        user_id: balance
        for user_id, balance in get_balances(
            tournament.party_id, user_ids
        ).items()
        if lacks_free_coins(tournament, balance)
    }


def has_conflicts(tournament: Tournament) -> tuple[UserID, ...]:
    """Return the participants of the tournament who hold more coins than
    they own, waiting teams left out. Nobody has a conflict while coins
    are disabled.
    """
    settings = tournament_coin_repository.find_settings(tournament.party_id)
    if settings is None or not settings.enabled:
        return ()

    waiting_team_ids = tournament_waitlist_repository.get_waiting_team_ids(
        tournament.id
    )
    user_ids = [
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
        if p.team_id not in waiting_team_ids
    ]
    balances = _balances_of(
        tournament.party_id,
        settings,
        tournament_coin_repository.get_accounts(tournament.party_id),
        user_ids,
    )
    return tuple(u for u, b in balances.items() if _in_conflict(b))


def preview_overbooked_count(
    party_id: PartyID, *, enabled: bool, default_coins: int
) -> int:
    """Count the users the settings would put over their coin budget."""
    if not enabled:
        return 0

    return _count_overbooked(
        party_id,
        tournament_coin_repository.find_settings(party_id),
        default_coins=default_coins,
    )


# -------------------------------------------------------------------- #
# gates for the writers of other services (flush only, the caller commits)


def require_free_coins_flush(
    tournament: Tournament, user_id: UserID
) -> Result[int, str]:
    """Lock the account and return the cost to snapshot, or an `Err`.

    Disabled coins make this a no-op that returns the cost. A free
    tournament returns 0 without a lock or a check, also for a user whose
    free coins are below 0.
    """
    settings = tournament_coin_repository.find_settings(tournament.party_id)
    if settings is None or not settings.enabled:
        return Ok(tournament.coin_cost)

    if tournament.coin_cost <= 0:
        return Ok(0)

    accounts = tournament_coin_repository.lock_accounts_flush(
        tournament.party_id, [user_id]
    )
    balance = _balances_of(tournament.party_id, settings, accounts, [user_id])[
        user_id
    ]
    if lacks_free_coins(tournament, balance):
        return Err(COIN_INSUFFICIENT_ERROR)

    return Ok(tournament.coin_cost)


def snapshot_free_flush(
    party_id: PartyID, user_ids: Collection[UserID]
) -> dict[UserID, int]:
    """Lock the accounts and return the free coins of the users.

    Take it before a change, hand it to `require_overbook_ack_flush`
    after. Disabled coins lock nothing and return an empty mapping.
    """
    settings = tournament_coin_repository.find_settings(party_id)
    if settings is None or not settings.enabled or not user_ids:
        return {}

    accounts = tournament_coin_repository.lock_accounts_flush(
        party_id, user_ids
    )
    balances = _balances_of(party_id, settings, accounts, user_ids)
    return {user_id: b.free for user_id, b in balances.items()}


def require_overbook_ack_flush(
    tournament: Tournament,
    before: Mapping[UserID, int],
    *,
    acknowledged: bool,
    initiator_id: UserID | None,
    reason: str | None,
    trigger: str = 'unspecified',
) -> Result[tuple[UserID, ...], str]:
    """Refuse a change that overbooked users unless it is acknowledged.

    Call it after the change is flushed, with the free coins taken by
    `snapshot_free_flush` before. A user is overbooked when their free
    coins fell below 0 and dropped. An acknowledgement needs a person and
    a reason. Then every overbooked participant of this tournament is
    marked and audited (`trigger` names the operation). Return the users
    that were marked.
    """
    if not before:
        return Ok(())

    settings = tournament_coin_repository.find_settings(tournament.party_id)
    if settings is None or not settings.enabled:
        return Ok(())

    # The snapshot locked these accounts already; this is a no-op lock.
    accounts = tournament_coin_repository.lock_accounts_flush(
        tournament.party_id, list(before)
    )
    balances = _balances_of(
        tournament.party_id, settings, accounts, list(before)
    )
    after = {user_id: b.free for user_id, b in balances.items()}
    overbooked = _overbooked_user_ids(before, after)
    if not overbooked:
        return Ok(())

    if not acknowledged or initiator_id is None:
        return Err(COIN_OVERBOOK_ACK_REQUIRED_ERROR)

    cleaned = (reason or '').strip()
    if not cleaned:
        return Err(COIN_REASON_REQUIRED_ERROR)

    now = datetime.now(UTC)
    marked: list[UserID] = []
    for user_id in overbooked:
        for binding in balances[user_id].bindings:
            if str(binding.tournament_id) != str(tournament.id):
                continue

            if not tournament_repository.set_participant_coin_overbooked_flush(
                binding.participant_id,
                at=now,
                by=initiator_id,
                reason=cleaned,
            ):
                continue

            _stage_overbook_entry(
                tournament.id,
                initiator_id,
                participant_id=binding.participant_id,
                user_id=user_id,
                free_before=before[user_id],
                free_after=after[user_id],
                trigger=trigger,
                reason=cleaned,
            )
            if user_id not in marked:
                marked.append(user_id)

    return Ok(tuple(marked))


# -------------------------------------------------------------------- #
# writers with a commit of their own


@_rollback_on_failure
def set_party_coin_settings(
    party_id: PartyID,
    *,
    enabled: bool,
    default_coins: int,
    expected_revision: int,
    confirm_overbook: bool,
    initiator: User,
) -> Result[PartyCoinSettings, str]:
    """Store the coin settings if they are still at `expected_revision`.

    Enabling coins snapshots the cost of every live participation.
    Enabling and lowering the default need `confirm_overbook` when users
    would end up over budget; the count is taken inside the transaction.
    """
    if type(default_coins) is not int or not 0 <= default_coins <= _MAX_COINS:
        return Err(COIN_DEFAULT_RANGE_ERROR)

    if type(expected_revision) is not int or expected_revision < 0:
        return Err(COIN_SETTINGS_STALE_ERROR)

    # Tournament rows first, as every other writer, before settings, the
    # rebind and any account.
    _lock_party_tournaments(party_id)

    current = tournament_coin_repository.find_settings(party_id)
    if (0 if current is None else current.revision) != expected_revision:
        return Err(COIN_SETTINGS_STALE_ERROR)

    was_enabled = current is not None and current.enabled
    turning_on = enabled and not was_enabled
    lowering = (
        enabled
        and current is not None
        and was_enabled
        and default_coins < current.default_coins
    )
    if (turning_on or lowering) and not confirm_overbook:
        if _count_overbooked(party_id, current, default_coins=default_coins):
            return Err(COIN_ENABLE_CONFIRM_REQUIRED_ERROR)

    if turning_on:
        tournament_repository.rebind_live_participations_flush(party_id)

    updated_at = tournament_repository.get_operation_time()
    stored = tournament_coin_repository.set_settings_flush(
        party_id,
        enabled=enabled,
        default_coins=default_coins,
        expected_revision=expected_revision,
        updated_at=updated_at,
        updated_by=initiator.id,
    )
    if not stored:
        return Err(COIN_SETTINGS_STALE_ERROR)

    old_default_coins = 0 if current is None else current.default_coins
    if (enabled, default_coins) != (was_enabled, old_default_coins):
        tournament_log_service.create_log_entry(
            'coin-settings-changed',
            None,
            initiator.id,
            data={
                'party_id': str(party_id),
                'old_enabled': was_enabled,
                'enabled': enabled,
                'old_default_coins': old_default_coins,
                'default_coins': default_coins,
                'revision': expected_revision + 1,
            },
            commit=False,
        )

    tournament_repository.commit_session()

    logger.info(
        'Coin settings of party %r set by %s: enabled %s -> %s,'
        ' default coins %s -> %d (revision %d).',
        party_id,
        initiator.id,
        was_enabled,
        enabled,
        None if current is None else current.default_coins,
        default_coins,
        expected_revision + 1,
    )

    _promote_pending_after_commit(party_id, initiator.id)

    return Ok(
        PartyCoinSettings(
            party_id=party_id,
            enabled=enabled,
            default_coins=default_coins,
            revision=expected_revision + 1,
            updated_at=updated_at.replace(tzinfo=UTC),
            updated_by=initiator.id,
        )
    )


@_rollback_on_failure
def adjust_user_coins(
    party_id: PartyID,
    user_id: UserID,
    delta: int,
    *,
    expected_adjustment: int,
    reason: str,
    confirm_overbook: bool,
    initiator: User,
) -> Result[CoinBalance, str]:
    """Change the coin adjustment of the user and record why.

    `expected_adjustment` is the adjustment the caller saw: a double
    submit changes nothing the second time. Lowering the free coins of a
    user who holds coins below 0 needs `confirm_overbook`.
    """
    cleaned = reason.strip() if isinstance(reason, str) else ''
    if not cleaned:
        return Err(COIN_REASON_REQUIRED_ERROR)

    if type(expected_adjustment) is not int:
        return Err(COIN_ADJUSTMENT_STALE_ERROR)

    if (
        type(delta) is not int
        or delta == 0
        or not -_MAX_COINS <= expected_adjustment + delta <= _MAX_COINS
    ):
        return Err(COIN_ADJUSTMENT_RANGE_ERROR)

    accounts = tournament_coin_repository.lock_accounts_flush(
        party_id, [user_id]
    )
    account = accounts.get(_key(user_id))
    if account is None or account.adjustment != expected_adjustment:
        return Err(COIN_ADJUSTMENT_STALE_ERROR)

    settings = tournament_coin_repository.find_settings(party_id)
    if settings is not None and settings.enabled and not confirm_overbook:
        balance = _balances_of(party_id, settings, accounts, [user_id])[user_id]
        # A user who holds nothing cannot be overbooked.
        if balance.bound > 0 and _is_overbooked(
            balance.free, balance.free + delta
        ):
            return Err(COIN_OVERBOOK_ACK_REQUIRED_ERROR)

    try:
        adjustment = tournament_coin_repository.add_adjustment_flush(
            party_id,
            user_id,
            delta,
            expected_adjustment=expected_adjustment,
            reason=cleaned,
            initiator_id=initiator.id,
            created_at=tournament_repository.get_operation_time(),
        )
    except IntegrityError as error:
        if extract_constraint_name(error) == _ADJUSTMENT_CONSTRAINT:
            return Err(COIN_ADJUSTMENT_RANGE_ERROR)
        raise

    if adjustment is None:
        return Err(COIN_ADJUSTMENT_STALE_ERROR)

    tournament_repository.commit_session()

    _promote_pending_after_commit(party_id, initiator.id)

    return Ok(get_balance(party_id, user_id))


# -------------------------------------------------------------------- #
# pure rules


def _total(default_coins: int, adjustment: int) -> int:
    """Return what a user owns: the party default plus their adjustment."""
    return default_coins + adjustment


def _balance_of(
    user_id: UserID,
    *,
    default_coins: int,
    adjustment: int,
    bindings: Iterable[CoinBinding],
) -> CoinBalance:
    """Return the balance of a user from what they own and what they hold."""
    held = tuple(bindings)
    total = _total(default_coins, adjustment)
    bound = sum(b.cost for b in held)
    return CoinBalance(
        user_id=user_id,
        total=total,
        bound=bound,
        free=total - bound,
        bindings=held,
    )


def _bindings_by_user(
    rows: Iterable[_Row],
    tournaments: Mapping[TournamentID, Tournament],
    out_states: Mapping[TournamentID, Mapping[str, OutReason]],
) -> dict[UserID, tuple[CoinBinding, ...]]:
    """Group the coins the rows hold by user.

    A row holds the cost it was snapshotted with while its tournament is
    not completed or cancelled and its contestant is not out. The
    repository selects the rows.
    """
    held: dict[UserID, list[CoinBinding]] = defaultdict(list)
    for participant, status, tournament_name in rows:
        if status in _TERMINAL_STATUSES:
            continue

        tournament = tournaments.get(participant.tournament_id)
        reason = OutReason.NOT_OUT
        if tournament is not None:
            key = _contestant_key(tournament, participant)
            contestant_out = (
                OutReason.NOT_OUT
                if key is None
                else out_states.get(participant.tournament_id, {}).get(
                    key, OutReason.NOT_OUT
                )
            )
            reason = participant_out_reason(
                tournament, participant, contestant_out
            )
        if reason is not OutReason.NOT_OUT:
            continue

        held[_key(participant.user_id)].append(
            CoinBinding(
                tournament_id=participant.tournament_id,
                tournament_name=tournament_name,
                cost=participant.coin_cost_bound,
                participant_id=participant.id,
            )
        )
    return {user_id: tuple(bindings) for user_id, bindings in held.items()}


def _contestant_key(
    tournament: Tournament, participant: TournamentParticipant
) -> str | None:
    """Return the ID the elimination verdict of the participant is keyed by.

    A team tournament keys by team. A teamless participant has no key:
    the caller then assumes `NOT_OUT` and `participant_out_reason` decides
    whether they are on the roster.
    """
    team_tournament = (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )
    if not team_tournament:
        return str(participant.id)

    return None if participant.team_id is None else str(participant.team_id)


def _is_overbooked(free_before: int | None, free_after: int) -> bool:
    """Tell if a change pushed the free coins below 0.

    A user who was below 0 already is overbooked only if they dropped
    further. No free coins before means there was no budget at all.
    """
    return free_after < 0 and (free_before is None or free_after < free_before)


def _overbooked_user_ids(
    before: Mapping[UserID, int], after: Mapping[UserID, int]
) -> tuple[UserID, ...]:
    """Return the users whose free coins fell below 0 and dropped."""
    return tuple(
        user_id
        for user_id in sorted(before, key=str)
        if user_id in after and _is_overbooked(before[user_id], after[user_id])
    )


def _in_conflict(balance: CoinBalance) -> bool:
    """Tell if a user holds coins they do not own."""
    return balance.bound > 0 and balance.free < 0


# -------------------------------------------------------------------- #
# helpers that read the database


def _key(user_id: UserID) -> UserID:
    """Return the ID as a UUID: blueprints may hand over strings."""
    return UserID(UUID(str(user_id)))


def _adjustment_of(
    accounts: Mapping[UserID, CoinAccount], user_id: UserID
) -> int:
    account = accounts.get(_key(user_id))
    return 0 if account is None else account.adjustment


def _balances_of(
    party_id: PartyID,
    settings: PartyCoinSettings | None,
    accounts: Mapping[UserID, CoinAccount],
    user_ids: Collection[UserID] | None,
) -> dict[UserID, CoinBalance]:
    """Return the balances of the users, keyed by the IDs passed in.

    A writer passes the accounts `lock_accounts_flush` returned: the
    participations are read after that call, so a join that committed
    while the writer waited for the lock is not missed (READ COMMITTED).
    """
    default_coins = 0 if settings is None else settings.default_coins
    bindings = _load_bindings(party_id, user_ids)
    ids: Collection[UserID]
    if user_ids is None:
        ids = sorted({*bindings, *accounts}, key=str)
    else:
        ids = user_ids
    return {
        user_id: _balance_of(
            user_id,
            default_coins=default_coins,
            adjustment=_adjustment_of(accounts, user_id),
            bindings=bindings.get(_key(user_id), ()),
        )
        for user_id in ids
    }


def _load_bindings(
    party_id: PartyID,
    user_ids: Collection[UserID] | None,
    *,
    cost_from_tournament: bool = False,
    paid_only: bool = False,
) -> dict[UserID, tuple[CoinBinding, ...]]:
    """Load the coins the users hold, with the elimination rule applied.

    With `cost_from_tournament` every row holds the current cost of its
    tournament, as `rebind_live_participations_flush` would snapshot it.
    """
    rows = tournament_coin_repository.get_participation_rows(party_id, user_ids)
    if paid_only:
        rows = [row for row in rows if row[0].coin_cost_bound > 0]
    if not rows:
        return {}

    tournaments = {
        t.id: t
        for t in tournament_repository.get_tournaments_for_party(party_id)
    }
    if cost_from_tournament:
        rows = [
            (
                replace(
                    p, coin_cost_bound=tournaments[p.tournament_id].coin_cost
                )
                if p.tournament_id in tournaments
                else p,
                status,
                name,
            )
            for p, status, name in rows
        ]

    live_ids = sorted(
        {
            p.tournament_id
            for p, status, _ in rows
            if status not in _TERMINAL_STATUSES
        },
        key=str,
    )
    out_states = (
        tournament_elimination_service.get_out_states_for_tournaments(live_ids)
        if live_ids
        else {}
    )
    return _bindings_by_user(rows, tournaments, out_states)


def _count_overbooked(
    party_id: PartyID,
    current: PartyCoinSettings | None,
    *,
    default_coins: int,
) -> int:
    """Count the users who hold coins and would end up over budget.

    Turning coins on judges every live participation at the current cost
    of its tournament and compares against no budget at all. Lowering the
    default compares with the budget that applies now.
    """
    was_enabled = current is not None and current.enabled
    old_default = current.default_coins if current and was_enabled else None
    bindings = _load_bindings(
        party_id, None, cost_from_tournament=not was_enabled
    )
    accounts = tournament_coin_repository.get_accounts(party_id)

    count = 0
    for user_id, held in bindings.items():
        bound = sum(b.cost for b in held)
        if bound <= 0:
            continue

        adjustment = _adjustment_of(accounts, user_id)
        free_before = (
            None
            if old_default is None
            else _total(old_default, adjustment) - bound
        )
        if _is_overbooked(
            free_before, _total(default_coins, adjustment) - bound
        ):
            count += 1
    return count


def _lock_party_tournaments(party_id: PartyID) -> None:
    """Lock every tournament of the party that is not completed or
    cancelled, the lowest ID first.
    """
    tournament_ids = sorted(
        (
            t.id
            for t in tournament_repository.get_tournaments_for_party(party_id)
            if t.tournament_status not in _TERMINAL_STATUSES
        ),
        key=str,
    )
    for tournament_id in tournament_ids:
        tournament_repository.lock_tournament_for_update(tournament_id)


def _promote_pending_after_commit(
    party_id: PartyID, initiator_id: UserID
) -> None:
    """Fill the free slots of the party's open tournaments from the waitlist.

    A coin change can clear a skip. Each promotion is a transaction of
    its own; a failure after the commit is logged, not raised.
    """
    # Function-local: the waitlist service calls the coin service.
    from . import tournament_waitlist_service

    tournaments = [
        t
        for t in tournament_repository.get_tournaments_for_party(party_id)
        if t.tournament_status
        in tournament_domain_service.WAITLIST_PROMOTION_STATES
    ]
    open_entries = (
        tournament_waitlist_repository.count_open_entries_for_tournaments(
            [t.id for t in tournaments]
        )
    )
    for tournament in tournaments:
        if not open_entries.get(tournament.id):
            continue

        try:
            tournament_waitlist_service.promote_pending(
                tournament.id, initiator_id=initiator_id
            )
        except Exception:
            logger.exception(
                'Waitlist promotion after a coin change failed for'
                ' tournament %s',
                tournament.id,
            )


def _stage_overbook_entry(
    tournament_id: TournamentID,
    initiator_id: UserID,
    *,
    participant_id: TournamentParticipantID,
    user_id: UserID,
    free_before: int,
    free_after: int,
    trigger: str,
    reason: str,
) -> None:
    """Stage the audit entry of an overbooking (no commit)."""
    tournament_log_service.create_log_entry(
        'participant-coin-overbooked',
        tournament_id,
        initiator_id,
        data={
            'participant_id': str(participant_id),
            'user_id': str(user_id),
            'free_before': free_before,
            'free_after': free_after,
            'trigger': trigger,
            'reason': reason,
        },
        commit=False,
    )
