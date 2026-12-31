"""
byceps.services.lan_tournament.tournament_coin_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection, Mapping
from datetime import datetime, UTC
from typing import Any
from uuid import UUID

from sqlalchemy import (
    case,
    ColumnElement,
    func,
    literal,
    or_,
    select,
    Subquery,
    union,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.sql.base import Executable

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.dbmodels import DbUser
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from .dbmodels.coin import (
    DbCoinAccount,
    DbCoinAdjustment,
    DbCoinMovement,
    DbPartyCoinSettings,
)
from .dbmodels.participant import DbTournamentParticipant
from .dbmodels.tournament import DbTournament
from .models.coin import (
    CoinAccount,
    CoinAdjustment,
    CoinAdjustmentID,
    CoinHistoryEntry,
    CoinMovement,
    CoinMovementKind,
    PartyCoinSettings,
    RecordedBinding,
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


def get_party_ids_with_coins() -> list[PartyID]:
    """Return the parties whose coins are on."""
    return list(
        db.session.scalars(
            select(DbPartyCoinSettings.party_id)
            .where(DbPartyCoinSettings.enabled.is_(True))
            .order_by(DbPartyCoinSettings.party_id)
        ).all()
    )


def lock_settings(party_id: PartyID, *, skip_locked: bool = False) -> bool:
    """Lock the settings row, so that only one recorder runs per party.

    Return whether a row was locked. With `skip_locked`, do not wait for
    another holder.
    """
    locked = db.session.execute(
        select(DbPartyCoinSettings.party_id)
        .where(DbPartyCoinSettings.party_id == party_id)
        .with_for_update(skip_locked=skip_locked)
    ).first()
    return locked is not None


def has_movements(party_id: PartyID) -> bool:
    """Tell if the party has any recorded movement."""
    return bool(
        db.session.scalar(
            select(select(DbCoinMovement).filter_by(party_id=party_id).exists())
        )
    )


def get_recorded_bindings(party_id: PartyID) -> list[RecordedBinding]:
    """Return what each participation holds according to the movements."""
    rows = db.session.execute(
        select(
            DbCoinMovement.user_id,
            DbCoinMovement.participant_id,
            DbCoinMovement.tournament_id,
            func.max(DbCoinMovement.tournament_name),
            -func.sum(DbCoinMovement.delta),
        )
        .where(DbCoinMovement.party_id == party_id)
        .group_by(
            DbCoinMovement.user_id,
            DbCoinMovement.participant_id,
            DbCoinMovement.tournament_id,
        )
        .having(func.sum(DbCoinMovement.delta) != 0)
    ).all()
    return [
        RecordedBinding(
            user_id=user_id,
            participant_id=participant_id,
            tournament_id=tournament_id,
            tournament_name=tournament_name,
            cost=int(cost),
        )
        for user_id, participant_id, tournament_id, tournament_name, cost in rows
    ]


def add_movements_flush(movements: Collection[CoinMovement]) -> None:
    """Store the movements (flush only)."""
    db.session.add_all(
        DbCoinMovement(
            m.id,
            m.party_id,
            m.user_id,
            m.participant_id,
            m.tournament_id,
            m.tournament_name,
            m.kind.name,
            m.delta,
            _aware_utc(m.occurred_at),
        )
        for m in movements
    )
    db.session.flush()


def count_history(
    party_id: PartyID,
    *,
    person: str = '',
    person_ids: Collection[UserID] = (),
) -> int:
    """Count the movements and adjustments of the party.

    `person` limits them as in `get_history`.
    """
    history = _history_of(party_id)
    stmt = select(func.count()).select_from(history)
    if person:
        stmt = stmt.where(_concerns_person(history, person, person_ids))
    return db.session.scalar(stmt) or 0


def get_history(
    party_id: PartyID,
    *,
    offset: int,
    limit: int,
    person: str = '',
    person_ids: Collection[UserID] = (),
    sort: str = 'time',
    descending: bool = True,
    kind_ranks: Mapping[str, int] | None = None,
) -> list[CoinHistoryEntry]:
    """Return movements and adjustments of the party, by default newest
    first.

    `person` is a part of a screen name: only entries by or about such a
    user are included, or about the `person_ids` if given. The sort
    `action` needs the rank of each kind name, and of the empty name for
    an adjustment. Equal entries are newest first.
    """
    history = _history_of(party_id)
    stmt = select(history)

    column: ColumnElement[Any]
    match sort:
        case 'time':
            column = history.c.occurred_at
        case 'user' | 'by':
            user_id = (
                history.c.user_id if sort == 'user' else history.c.initiator_id
            )
            stmt = stmt.outerjoin(DbUser, user_id == DbUser.id)
            column = func.lower(DbUser.screen_name)
        case 'action':
            # `CASE` without a branch is no valid SQL.
            column = case(
                dict(kind_ranks or {'': 0}),
                value=func.coalesce(history.c.kind, ''),
            )
        case 'coins':
            column = history.c.delta
        case 'subject':
            column = func.lower(
                func.coalesce(history.c.tournament_name, history.c.reason)
            )
        case _:
            raise ValueError(f'Unknown sort: {sort}')

    if person:
        stmt = stmt.where(_concerns_person(history, person, person_ids))

    rows = db.session.execute(
        stmt.order_by(
            (column.desc() if descending else column.asc()).nulls_last(),
            history.c.occurred_at.desc(),
            history.c.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        CoinHistoryEntry(
            occurred_at=row.occurred_at,
            user_id=row.user_id,
            delta=row.delta,
            kind=None if row.kind is None else CoinMovementKind[row.kind],
            tournament_id=row.tournament_id,
            tournament_name=row.tournament_name,
            reason=row.reason,
            initiator_id=row.initiator_id,
        )
        for row in rows
    ]


def get_history_counts(party_id: PartyID) -> dict[UserID, int]:
    """Return the users and initiators of the whole history of the party,
    each with the number of entries by or about them.
    """
    history = _history_of(party_id)
    # The union counts an entry once per user.
    pairs = union(
        select(history.c.user_id, history.c.id),
        select(history.c.initiator_id, history.c.id),
    ).subquery()
    rows = db.session.execute(
        select(pairs.c.user_id, func.count())
        .where(pairs.c.user_id.is_not(None))
        .group_by(pairs.c.user_id)
    )
    return {user_id: count for user_id, count in rows}


def _history_of(party_id: PartyID) -> Subquery:
    movements = select(
        DbCoinMovement.id.label('id'),
        DbCoinMovement.occurred_at.label('occurred_at'),
        DbCoinMovement.user_id.label('user_id'),
        DbCoinMovement.delta.label('delta'),
        DbCoinMovement.kind.label('kind'),
        DbCoinMovement.tournament_id.label('tournament_id'),
        DbCoinMovement.tournament_name.label('tournament_name'),
        literal(None, db.UnicodeText).label('reason'),
        literal(None, db.Uuid).label('initiator_id'),
    ).where(DbCoinMovement.party_id == party_id)
    adjustments = select(
        DbCoinAdjustment.id,
        DbCoinAdjustment.created_at,
        DbCoinAdjustment.user_id,
        DbCoinAdjustment.delta,
        literal(None, db.UnicodeText),
        literal(None, db.Uuid),
        literal(None, db.UnicodeText),
        DbCoinAdjustment.reason,
        DbCoinAdjustment.initiator_id,
    ).where(DbCoinAdjustment.party_id == party_id)
    return union_all(movements, adjustments).subquery()


def _concerns_person(
    history: Subquery, person: str, person_ids: Collection[UserID]
) -> ColumnElement[bool]:
    user_ids = select(DbUser.id).where(
        DbUser.id.in_(person_ids)
        if person_ids
        else DbUser.screen_name.icontains(person, autoescape=True)
    )
    return or_(
        history.c.user_id.in_(user_ids), history.c.initiator_id.in_(user_ids)
    )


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
