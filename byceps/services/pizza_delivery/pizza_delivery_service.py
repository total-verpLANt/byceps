from datetime import datetime, timezone, UTC

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import pizza_delivery_domain_service, signals
from .dbmodels import DbPizzaDeliveryEntry, DbPizzaDeliveryPartyCounter
from .errors import (
    DuplicateDeliveryNumberError,
    PizzaDeliveryEntryAlreadyClaimedError,
    PizzaDeliveryEntryAlreadyDeliveredError,
    PizzaDeliveryEntryNotClaimedByUserError,
    PizzaDeliveryEntryNotDeliveredError,
    PizzaDeliveryEntryNotFoundError,
    PizzaDeliveryNumberNotFoundError,
)
from .events import (
    PizzaDeliveryEntryClaimedEvent,
    PizzaDeliveryEntryCreatedEvent,
    PizzaDeliveryEntryDeletedEvent,
    PizzaDeliveryEntryDeliveredEvent,
    PizzaDeliveryEntryUndeliveredEvent,
    PizzaDeliveryEntryUpdatedEvent,
)
from .models import PizzaDeliveryEntry, PizzaDeliveryEntryID, PizzaDeliveryStatus


def create_entry(
    party_id: PartyID,
    number: str,
    user_id: UserID | None,
    created_by_id: UserID,
    *,
    initiator: User | None = None,
) -> Result[PizzaDeliveryEntry, DuplicateDeliveryNumberError]:
    """Create a pizza delivery entry."""
    number = number.upper()

    # Check uniqueness.
    existing = (
        db.session.execute(
            select(DbPizzaDeliveryEntry).filter_by(
                party_id=party_id, number=number
            )
        )
        .scalars()
        .one_or_none()
    )
    if existing is not None:
        return Err(DuplicateDeliveryNumberError(party_id=party_id, number=number))

    entry = pizza_delivery_domain_service.create_entry(
        party_id, number, user_id, created_by_id
    )

    db_entry = DbPizzaDeliveryEntry(
        entry.id,
        entry.party_id,
        entry.number,
        entry.user_id,
        entry.created_at,
        entry.updated_at,
        entry.created_by_id,
        entry.status,
    )
    db.session.add(db_entry)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return Err(DuplicateDeliveryNumberError(party_id=party_id, number=number))

    event = PizzaDeliveryEntryCreatedEvent(
        occurred_at=datetime.now(timezone.utc),
        initiator=initiator,
        party_id=party_id,
        entry_id=entry.id,
        number=number,
        user_id=user_id,
    )
    signals.entry_created.send(None, event=event)

    return Ok(entry)


def delete_entry(
    entry_id: PizzaDeliveryEntryID,
    *,
    initiator: User | None = None,
) -> Result[None, PizzaDeliveryEntryNotFoundError]:
    """Delete a pizza delivery entry."""
    db_entry = db.session.get(DbPizzaDeliveryEntry, entry_id)
    if db_entry is None:
        return Err(PizzaDeliveryEntryNotFoundError(entry_id=entry_id))

    party_id = db_entry.party_id
    number = db_entry.number
    was_delivered = db_entry.status == PizzaDeliveryStatus.DELIVERED

    db.session.delete(db_entry)
    if was_delivered:
        _increment_deleted_delivered_count(party_id)
    db.session.commit()

    event = PizzaDeliveryEntryDeletedEvent(
        occurred_at=datetime.now(timezone.utc),
        initiator=initiator,
        party_id=party_id,
        entry_id=entry_id,
        number=number,
    )
    signals.entry_deleted.send(None, event=event)

    return Ok(None)


def _increment_deleted_delivered_count(party_id: PartyID) -> None:
    """Count a delivered entry in the open transaction before its deletion."""
    db.session.execute(
        insert(DbPizzaDeliveryPartyCounter)
        .values(party_id=party_id, deleted_delivered_count=1)
        .on_conflict_do_update(
            index_elements=[DbPizzaDeliveryPartyCounter.party_id],
            set_={
                'deleted_delivered_count': (
                    DbPizzaDeliveryPartyCounter.deleted_delivered_count + 1
                )
            },
        )
    )


def get_entries_for_party(
    party_id: PartyID,
    *,
    status: str | None = None,
    limit: int | None = 200,
) -> list[PizzaDeliveryEntry]:
    """Return up to `limit` pizza delivery entries for the party, all if
    `limit` is `None`.

    Delivered entries come newest call first (`delivered_at`, entries
    without one last); all others by `created_at` descending.
    """
    stmt = select(DbPizzaDeliveryEntry).filter_by(party_id=party_id)

    if status is not None:
        stmt = stmt.filter(DbPizzaDeliveryEntry.status == status)

    if status == PizzaDeliveryStatus.DELIVERED:
        order_by = (
            DbPizzaDeliveryEntry.delivered_at.desc().nulls_last(),
            DbPizzaDeliveryEntry.created_at.desc(),
        )
    else:
        order_by = (DbPizzaDeliveryEntry.created_at.desc(),)

    stmt = stmt.order_by(*order_by).limit(limit)

    db_entries = db.session.execute(stmt).scalars().all()

    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def count_entries_for_party(
    party_id: PartyID,
    *,
    status: str | None = None,
) -> int:
    """Return the number of pizza delivery entries for the party."""
    stmt = select(func.count(DbPizzaDeliveryEntry.id)).filter_by(
        party_id=party_id
    )

    if status is not None:
        stmt = stmt.filter(DbPizzaDeliveryEntry.status == status)

    return db.session.execute(stmt).scalar_one()


def get_claimed_entries_for_user(
    user_id: UserID,
    party_id: PartyID,
) -> list[PizzaDeliveryEntry]:
    """Return all pizza delivery entries claimed by a user at a
    specific party, ordered by created_at descending.
    """
    db_entries = (
        db.session.execute(
            select(DbPizzaDeliveryEntry)
            .filter_by(party_id=party_id, user_id=user_id)
            .order_by(DbPizzaDeliveryEntry.created_at.desc())
            .limit(50)
        )
        .scalars()
        .all()
    )

    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def find_entry(
    entry_id: PizzaDeliveryEntryID,
) -> PizzaDeliveryEntry | None:
    """Return the pizza delivery entry, if found."""
    db_entry = db.session.get(DbPizzaDeliveryEntry, entry_id)
    if db_entry is None:
        return None

    return _db_entity_to_entry(db_entry)


def deliver_entry(
    entry_id: PizzaDeliveryEntryID,
    *,
    initiator: User | None = None,
) -> Result[PizzaDeliveryEntry, PizzaDeliveryEntryNotFoundError | PizzaDeliveryEntryAlreadyDeliveredError]:
    """Mark a pizza delivery entry as delivered."""
    db_entry = _find_db_entry_for_update(entry_id)
    if db_entry is None:
        return Err(PizzaDeliveryEntryNotFoundError(entry_id=entry_id))

    if db_entry.status == PizzaDeliveryStatus.DELIVERED:
        return Err(PizzaDeliveryEntryAlreadyDeliveredError(entry_id=entry_id))

    now = datetime.now(timezone.utc)
    db_entry.status = PizzaDeliveryStatus.DELIVERED
    db_entry.delivered_at = now
    db_entry.updated_at = now
    db.session.commit()

    entry = _db_entity_to_entry(db_entry)

    event = PizzaDeliveryEntryDeliveredEvent(
        occurred_at=datetime.now(timezone.utc),
        initiator=initiator,
        party_id=entry.party_id,
        entry_id=entry.id,
        number=entry.number,
        user_id=entry.user_id,
    )
    signals.entry_delivered.send(None, event=event)

    return Ok(entry)


def deliver_entry_by_number(
    party_id: PartyID,
    number: str,
    *,
    initiator: User | None = None,
) -> Result[
    PizzaDeliveryEntry,
    PizzaDeliveryNumberNotFoundError
    | PizzaDeliveryEntryNotFoundError
    | PizzaDeliveryEntryAlreadyDeliveredError,
]:
    """Mark the party's entry with that number as delivered."""
    number = number.strip().upper()

    entry_id = db.session.execute(
        select(DbPizzaDeliveryEntry.id).filter_by(
            party_id=party_id, number=number
        )
    ).scalar_one_or_none()
    if entry_id is None:
        return Err(
            PizzaDeliveryNumberNotFoundError(party_id=party_id, number=number)
        )

    match deliver_entry(entry_id, initiator=initiator):
        case Ok(entry):
            return Ok(entry)
        case Err(error):
            return Err(error)


def undeliver_entry(
    entry_id: PizzaDeliveryEntryID,
    *,
    initiator: User | None = None,
) -> Result[
    PizzaDeliveryEntry,
    PizzaDeliveryEntryNotFoundError | PizzaDeliveryEntryNotDeliveredError,
]:
    """Revert a pizza delivery entry from delivered back to pending."""
    db_entry = _find_db_entry_for_update(entry_id)
    if db_entry is None:
        return Err(PizzaDeliveryEntryNotFoundError(entry_id=entry_id))

    if db_entry.status != PizzaDeliveryStatus.DELIVERED:
        return Err(PizzaDeliveryEntryNotDeliveredError(entry_id=entry_id))

    db_entry.status = PizzaDeliveryStatus.PENDING
    db_entry.delivered_at = None
    db_entry.updated_at = datetime.now(timezone.utc)
    db.session.commit()

    entry = _db_entity_to_entry(db_entry)

    event = PizzaDeliveryEntryUndeliveredEvent(
        occurred_at=datetime.now(timezone.utc),
        initiator=initiator,
        party_id=entry.party_id,
        entry_id=entry.id,
        number=entry.number,
        user_id=entry.user_id,
    )
    signals.entry_undelivered.send(None, event=event)

    return Ok(entry)


def update_entry_user(
    entry_id: PizzaDeliveryEntryID,
    user_id: UserID | None,
    *,
    initiator: User | None = None,
) -> Result[PizzaDeliveryEntry, PizzaDeliveryEntryNotFoundError]:
    """Update the linked user of a pizza delivery entry."""
    db_entry = db.session.get(DbPizzaDeliveryEntry, entry_id)
    if db_entry is None:
        return Err(PizzaDeliveryEntryNotFoundError(entry_id=entry_id))

    db_entry.user_id = user_id
    db_entry.updated_at = datetime.now(timezone.utc)
    db.session.commit()

    entry = _db_entity_to_entry(db_entry)

    event = PizzaDeliveryEntryUpdatedEvent(
        occurred_at=datetime.now(timezone.utc),
        initiator=initiator,
        party_id=entry.party_id,
        entry_id=entry.id,
        number=entry.number,
        user_id=user_id,
    )
    signals.entry_updated.send(None, event=event)

    return Ok(entry)


def claim_entry_by_number(
    party_id: PartyID,
    number: str,
    user_id: UserID,
    *,
    initiator: User | None = None,
) -> Result[PizzaDeliveryEntry, PizzaDeliveryNumberNotFoundError | PizzaDeliveryEntryAlreadyClaimedError]:
    """Claim a pizza delivery entry by its number."""
    number = number.upper()

    db_entry = (
        db.session.execute(
            select(DbPizzaDeliveryEntry)
            .filter_by(party_id=party_id, number=number)
            .with_for_update()
        )
        .scalars()
        .one_or_none()
    )
    if db_entry is None:
        return Err(PizzaDeliveryNumberNotFoundError(party_id=party_id, number=number))

    if db_entry.user_id is not None:
        return Err(
            PizzaDeliveryEntryAlreadyClaimedError(
                entry_id=db_entry.id, claimed_by_id=db_entry.user_id
            )
        )

    db_entry.user_id = user_id
    db_entry.updated_at = datetime.now(timezone.utc)
    db.session.commit()

    entry = _db_entity_to_entry(db_entry)

    event = PizzaDeliveryEntryClaimedEvent(
        occurred_at=datetime.now(timezone.utc),
        initiator=initiator,
        party_id=entry.party_id,
        entry_id=entry.id,
        number=entry.number,
        user_id=user_id,
    )
    signals.entry_claimed.send(None, event=event)

    return Ok(entry)


def release_entry(
    entry_id: PizzaDeliveryEntryID,
    party_id: PartyID,
    user_id: UserID,
    *,
    initiator: User | None = None,
) -> Result[
    PizzaDeliveryEntry,
    PizzaDeliveryEntryNotFoundError | PizzaDeliveryEntryNotClaimedByUserError,
]:
    """Unlink the user from an entry they claimed."""
    db_entry = _find_db_entry_for_update(entry_id)
    if db_entry is None or db_entry.party_id != party_id:
        return Err(PizzaDeliveryEntryNotFoundError(entry_id=entry_id))

    if db_entry.user_id != user_id:
        return Err(
            PizzaDeliveryEntryNotClaimedByUserError(
                entry_id=entry_id, user_id=user_id
            )
        )

    db_entry.user_id = None
    db_entry.updated_at = datetime.now(UTC)
    db.session.commit()

    entry = _db_entity_to_entry(db_entry)

    event = PizzaDeliveryEntryUpdatedEvent(
        occurred_at=datetime.now(UTC),
        initiator=initiator,
        party_id=entry.party_id,
        entry_id=entry.id,
        number=entry.number,
        user_id=None,
    )
    signals.entry_updated.send(None, event=event)

    return Ok(entry)


def _find_db_entry_for_update(
    entry_id: PizzaDeliveryEntryID,
) -> DbPizzaDeliveryEntry | None:
    """Lock the entry's row and re-read it."""
    return db.session.get(
        DbPizzaDeliveryEntry,
        entry_id,
        with_for_update=True,
        populate_existing=True,
    )


def _db_entity_to_entry(
    db_entry: DbPizzaDeliveryEntry,
) -> PizzaDeliveryEntry:
    return PizzaDeliveryEntry(
        id=db_entry.id,
        party_id=db_entry.party_id,
        number=db_entry.number,
        user_id=db_entry.user_id,
        status=db_entry.status,
        created_at=db_entry.created_at,
        updated_at=db_entry.updated_at,
        created_by_id=db_entry.created_by_id,
        delivered_at=db_entry.delivered_at,
    )
