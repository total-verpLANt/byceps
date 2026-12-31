"""
byceps.services.announcement.announcement_log_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import fields
from datetime import datetime
from enum import Enum
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert

from byceps.database import db, paginate, Pagination
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from . import announcement_domain_service as rules, announcement_repository
from .dbmodels import DbAnnouncementLogEntry
from .models import (
    Announcement,
    AnnouncementLogEntry,
    AnnouncementLogEntryID,
    Origin,
)


ENTRIES_PER_PAGE = 50

# Stored in columns of the entry, or logged as `text`.
_UNLOGGED_FIELDS = frozenset(
    ('id', 'party_id', 'revision', 'created_at', 'created_by', 'updates')
)


def log(
    before: Announcement | None,
    after: Announcement | None,
    operation: str,
    module: Origin,
    initiator_id: UserID,
    now: datetime,
) -> None:
    """Add the entry for a change by a user; flush only."""
    subject = after or before
    if subject is None:
        raise ValueError('Nothing to log.')

    old = _to_json(before)
    new = _to_json(after)
    if before is not None and after is not None:
        changed = [name for name in new if old[name] != new[name]]
        old = {name: old[name] for name in changed}
        new = {name: new[name] for name in changed}

        known_ids = {u.id for u in before.updates}
        for update in after.updates:
            if update.id not in known_ids:
                old['text'] = (
                    before.updates[-1].text if before.updates else before.body
                )
                new['text'] = update.text

    db.session.add(
        DbAnnouncementLogEntry(
            AnnouncementLogEntryID(generate_uuid7()),
            now,
            subject.party_id,
            subject.id,
            operation,
            subject.revision,
            module.value,
            initiator_id,
            old if before is not None else None,
            new if after is not None else None,
        )
    )
    db.session.flush()


def log_change(
    before: Any,
    after: Any,
    operation: str,
    module: Origin,
    initiator_id: UserID,
    now: datetime,
    *,
    subject_fields: tuple[str, ...] = (),
) -> None:
    """Add the entry for a change that concerns no message; flush only.

    `before` and `after` are dataclasses with a `party_id`. A change holds
    the changed fields and `subject_fields`; without one, nothing is added.
    """
    subject = after or before
    old = _to_json(before)
    new = _to_json(after)
    if before is not None and after is not None:
        changed = {name for name in new if old[name] != new[name]}
        if not changed:
            return

        names = [n for n in new if n in changed or n in subject_fields]
        old = {name: old[name] for name in names}
        new = {name: new[name] for name in names}

    db.session.add(
        DbAnnouncementLogEntry(
            AnnouncementLogEntryID(generate_uuid7()),
            now,
            subject.party_id,
            None,
            operation,
            None,
            module.value,
            initiator_id,
            old if before is not None else None,
            new if after is not None else None,
        )
    )
    db.session.flush()


def has_entry(party_id: PartyID, operation: str) -> bool:
    """Tell if the party's log has an entry for that operation."""
    stmt = select(
        exists().where(
            DbAnnouncementLogEntry.party_id == party_id,
            DbAnnouncementLogEntry.operation == operation,
        )
    )
    return bool(db.session.scalar(stmt))


def record_due_transitions(party_id: PartyID, now: datetime) -> None:
    """Add the missing entries for automatic steps; flush only."""
    published = set(
        db.session.execute(
            select(
                DbAnnouncementLogEntry.announcement_id,
                DbAnnouncementLogEntry.occurred_at,
            ).filter_by(party_id=party_id, operation='published')
        ).tuples()
    )

    # Ordered by announcement ID, so that concurrent callers cannot deadlock.
    values = [
        {
            'id': generate_uuid7(),
            'occurred_at': deadline,
            'party_id': party_id,
            'announcement_id': a.id,
            'operation': operation,
            'revision': a.revision,
            'module': '',
        }
        for a in announcement_repository.get_announcements_for_party(party_id)
        for operation, deadline in rules.due_transitions(a, now)
        if not (operation == 'released' and (a.id, deadline) in published)
    ]
    if not values:
        return

    db.session.execute(
        insert(DbAnnouncementLogEntry)
        .values(values)
        .on_conflict_do_nothing(
            index_elements=['announcement_id', 'operation', 'occurred_at'],
            index_where=DbAnnouncementLogEntry.initiator_id.is_(None),
        )
    )


def record_due_transitions_and_commit(party_id: PartyID, now: datetime) -> None:
    """Record the automatic steps, e.g. before the log is shown."""
    record_due_transitions(party_id, now)
    db.session.commit()


def get_entries_for_party(party_id: PartyID, *, page: int) -> Pagination:
    """Return a page of the party's entries, newest first."""
    stmt = (
        select(DbAnnouncementLogEntry)
        .filter_by(party_id=party_id)
        .order_by(
            DbAnnouncementLogEntry.occurred_at.desc(),
            DbAnnouncementLogEntry.id.desc(),
        )
    )
    return paginate(stmt, page, ENTRIES_PER_PAGE, item_mapper=_to_entry)


def _to_json(a: Any) -> dict[str, Any]:
    if a is None:
        return {}

    return {
        f.name: _to_json_value(getattr(a, f.name))
        for f in fields(a)
        if f.name not in _UNLOGGED_FIELDS
    }


def _to_json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, tuple):
        return list(value)
    return value


def _to_entry(entry: DbAnnouncementLogEntry) -> AnnouncementLogEntry:
    return AnnouncementLogEntry(
        id=entry.id,
        occurred_at=entry.occurred_at,
        party_id=entry.party_id,
        announcement_id=entry.announcement_id,
        operation=entry.operation,
        revision=entry.revision,
        module=entry.module,
        initiator_id=entry.initiator_id,
        before=entry.before,
        after=entry.after,
    )
