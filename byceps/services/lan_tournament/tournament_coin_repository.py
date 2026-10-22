"""
byceps.services.lan_tournament.tournament_coin_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from datetime import datetime, UTC
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.sql.base import Executable

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from .dbmodels.coin import DbCoinAccount, DbCoinAdjustment, DbPartyCoinSettings
from .dbmodels.participant import DbTournamentParticipant
from .dbmodels.tournament import DbTournament
from .models.coin import (
    CoinAccount,
    CoinAdjustment,
    CoinAdjustmentID,
    PartyCoinSettings,
)
from .models.tournament_participant import TournamentParticipant
from .models.tournament_status import TournamentStatus
from .tournament_repository import _db_participant_to_participant


def find_settings(party_id: PartyID) -> PartyCoinSettings | None:
    """Return the freshly loaded settings, or `None` if the party has none."""
    db_settings = db.session.scalars(
        select(DbPartyCoinSettings)
        .filter_by(party_id=party_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_settings is None:
        return None
    return _db_settings_to_settings(db_settings)


def set_settings_flush(
    party_id: PartyID,
    *,
    enabled: bool,
    default_coins: int,
    expected_revision: int,
    updated_at: datetime,
    updated_by: UserID,
) -> bool:
    """Store the settings if they are still at `expected_revision`.

    Revision 0 means no row yet and inserts at revision 1. Return whether
    it stored them, `False` if another writer got there first (flush
    only). The caller validates the values; the database check is the
    backstop.
    """
    values = {
        'enabled': enabled,
        'default_coins': default_coins,
        'updated_at': _aware_utc(updated_at),
        'updated_by': updated_by,
    }
    statement: Executable
    if expected_revision == 0:
        statement = (
            pg_insert(DbPartyCoinSettings)
            .values(party_id=party_id, revision=1, **values)
            .on_conflict_do_nothing(index_elements=['party_id'])
            .returning(DbPartyCoinSettings.party_id)
        )
    else:
        statement = (
            update(DbPartyCoinSettings)
            .where(
                DbPartyCoinSettings.party_id == party_id,
                DbPartyCoinSettings.revision == expected_revision,
            )
            .values(revision=DbPartyCoinSettings.revision + 1, **values)
            .returning(DbPartyCoinSettings.party_id)
        )
    stored = db.session.execute(statement).one_or_none()
    db.session.flush()
    return stored is not None


def lock_accounts_flush(
    party_id: PartyID, user_ids: Collection[UserID]
) -> dict[UserID, CoinAccount]:
    """Create the missing accounts and lock all of them, freshly loaded.

    The caller holds the tournament row lock already: accounts come last
    in the lock order. Both statements run in ascending `user_id` order,
    as a speculative insert waits for a concurrent insert of the same
    key, and so do the row locks. Flush only; the caller commits, which
    releases the locks.
    """
    if not user_ids:
        return {}

    # Blueprints may hand over IDs as strings.
    ordered_ids = sorted({UUID(str(user_id)) for user_id in user_ids})

    db.session.execute(
        pg_insert(DbCoinAccount)
        .values(
            [
                {'party_id': party_id, 'user_id': user_id, 'adjustment': 0}
                for user_id in ordered_ids
            ]
        )
        .on_conflict_do_nothing(index_elements=['party_id', 'user_id'])
    )
    db.session.flush()

    db_accounts = db.session.scalars(
        select(DbCoinAccount)
        .where(
            DbCoinAccount.party_id == party_id,
            DbCoinAccount.user_id.in_(ordered_ids),
        )
        .order_by(DbCoinAccount.user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    return {a.user_id: _db_account_to_account(a) for a in db_accounts}


def get_accounts(party_id: PartyID) -> dict[UserID, CoinAccount]:
    """Return the accounts of the party, unlocked.

    A user without an account has an adjustment of 0.
    """
    db_accounts = db.session.scalars(
        select(DbCoinAccount)
        .filter_by(party_id=party_id)
        .order_by(DbCoinAccount.user_id)
        .execution_options(populate_existing=True)
    ).all()
    return {a.user_id: _db_account_to_account(a) for a in db_accounts}


def add_adjustment_flush(
    party_id: PartyID,
    user_id: UserID,
    delta: int,
    *,
    expected_adjustment: int,
    reason: str,
    initiator_id: UserID,
    created_at: datetime,
) -> CoinAdjustment | None:
    """Add `delta` to the account if it still holds `expected_adjustment`.

    Record the change in the history and return it. Return `None` if the
    account is missing or changed, so a double submit applies once. Both
    writes run in one SAVEPOINT: they stand or fall together. A result
    outside the account range raises `IntegrityError`, which names
    `ck_lan_tournament_coin_accounts_adjustment`. The caller has locked
    the account (flush only).
    """
    with db.session.begin_nested():
        bumped = db.session.execute(
            update(DbCoinAccount)
            .where(
                DbCoinAccount.party_id == party_id,
                DbCoinAccount.user_id == user_id,
                DbCoinAccount.adjustment == expected_adjustment,
            )
            .values(adjustment=DbCoinAccount.adjustment + delta)
            .returning(DbCoinAccount.user_id)
        ).one_or_none()
        if bumped is None:
            return None

        db_adjustment = DbCoinAdjustment(
            CoinAdjustmentID(generate_uuid7()),
            party_id,
            user_id,
            delta,
            reason,
            initiator_id,
            _aware_utc(created_at),
        )
        db.session.add(db_adjustment)
        db.session.flush()

    return _db_adjustment_to_adjustment(db_adjustment)


def get_adjustments(
    party_id: PartyID, user_id: UserID | None = None
) -> list[CoinAdjustment]:
    """Return the history of the party, or of one user, oldest first."""
    stmt = select(DbCoinAdjustment).where(DbCoinAdjustment.party_id == party_id)
    if user_id is not None:
        stmt = stmt.where(DbCoinAdjustment.user_id == user_id)

    stmt = stmt.order_by(
        DbCoinAdjustment.created_at, DbCoinAdjustment.id
    ).execution_options(populate_existing=True)
    db_adjustments = db.session.scalars(stmt).all()
    return [_db_adjustment_to_adjustment(a) for a in db_adjustments]


def get_participation_rows(
    party_id: PartyID, user_ids: Collection[UserID] | None
) -> list[tuple[TournamentParticipant, TournamentStatus, str]]:
    """Return the participations that may hold coins, with the status and
    the name of their tournament.

    These are the active rows: a substituted player holds nothing until
    they return. Tournaments of every status are included: the caller
    judges terminal ones by the status. A tournament without a
    status counts as `DRAFT`. `user_ids` of `None` selects all users.
    Ordered by tournament name, tournament, user, participant.
    """
    if user_ids is not None and not user_ids:
        return []

    tournament_ids = db.session.scalars(
        select(DbTournament.id).where(DbTournament.party_id == party_id)
    ).all()
    if not tournament_ids:
        return []

    stmt = (
        select(
            DbTournamentParticipant,
            DbTournament.tournament_status,
            DbTournament.name,
        )
        .join(
            DbTournament,
            DbTournament.id == DbTournamentParticipant.tournament_id,
        )
        .where(
            DbTournament.id.in_(tournament_ids),
            DbTournamentParticipant.removed_at.is_(None),
        )
    )
    if user_ids is not None:
        stmt = stmt.where(
            DbTournamentParticipant.user_id.in_(
                {UUID(str(user_id)) for user_id in user_ids}
            )
        )

    rows = db.session.execute(
        stmt.order_by(
            DbTournament.name,
            DbTournament.id,
            DbTournamentParticipant.user_id,
            DbTournamentParticipant.id,
        ).execution_options(populate_existing=True)
    ).all()
    return [
        (_db_participant_to_participant(p), _status_of(status), name)
        for p, status, name in rows
    ]


def _aware_utc(value: datetime) -> datetime:
    """Return the moment as aware UTC; a naive value already is UTC.

    The columns are `TIMESTAMP WITH TIME ZONE`: a naive value would
    be read in the session time zone.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)

    return value


def _status_of(name: str | None) -> TournamentStatus:
    return TournamentStatus.__members__.get(name or '', TournamentStatus.DRAFT)


def _db_settings_to_settings(
    db_settings: DbPartyCoinSettings,
) -> PartyCoinSettings:
    return PartyCoinSettings(
        party_id=db_settings.party_id,
        enabled=db_settings.enabled,
        default_coins=db_settings.default_coins,
        revision=db_settings.revision,
        updated_at=db_settings.updated_at,
        updated_by=db_settings.updated_by,
    )


def _db_account_to_account(db_account: DbCoinAccount) -> CoinAccount:
    return CoinAccount(
        party_id=db_account.party_id,
        user_id=db_account.user_id,
        adjustment=db_account.adjustment,
    )


def _db_adjustment_to_adjustment(
    db_adjustment: DbCoinAdjustment,
) -> CoinAdjustment:
    return CoinAdjustment(
        id=db_adjustment.id,
        party_id=db_adjustment.party_id,
        user_id=db_adjustment.user_id,
        delta=db_adjustment.delta,
        reason=db_adjustment.reason,
        initiator_id=db_adjustment.initiator_id,
        created_at=db_adjustment.created_at,
    )
