"""
byceps.services.announcement.announcement_purge_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Delete the texts of a party's messages for good. The events stay.
"""

from datetime import datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, update

from byceps.database import db
from byceps.services.party.models import Party, PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import announcement_log_service
from .dbmodels import (
    DbAnnouncement,
    DbAnnouncementLogEntry,
    DbAnnouncementRead,
    DbAnnouncementTemplate,
    DbAnnouncementUpdate,
)
from .models import AnnouncementLogEntryID, Origin


PARTY_NOT_OVER_ERROR = (
    'The texts can be deleted only after the party has ended.'
)

PURGE_DUE_AFTER = timedelta(days=30)

_TEXT_COLUMNS = ('title', 'highlight', 'body', 'screen_text')


def purge_texts(party: Party, *, initiator_id: UserID) -> Result[int, str]:
    """Delete all texts and withdraw all messages; this cannot be undone.

    Return the number of messages that had a text. The caller checks the
    permission; orga membership is not required.
    """
    now = datetime.utcnow()
    if now < party.ends_at:
        return Err(PARTY_NOT_OVER_ERROR)

    db_announcements = db.session.scalars(
        select(DbAnnouncement)
        .filter_by(party_id=party.id)
        .order_by(DbAnnouncement.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    announcement_ids = [a.id for a in db_announcements]

    # While the messages are not withdrawn yet.
    announcement_log_service.record_due_transitions(party.id, now)

    count = count_messages_with_text(party.id)
    updates_cleared = db.session.scalars(
        update(DbAnnouncementUpdate)
        .filter(DbAnnouncementUpdate.announcement_id.in_(announcement_ids))
        .filter(DbAnnouncementUpdate.text != '')
        .values(text='')
        .returning(DbAnnouncementUpdate.announcement_id)
    ).all()

    changed = bool(updates_cleared)
    for a in db_announcements:
        has_text = any(getattr(a, name) for name in _TEXT_COLUMNS)
        if (
            not has_text
            and a.withdrawn_at is not None
            and a.id not in updates_cleared
        ):
            continue

        for name in _TEXT_COLUMNS:
            setattr(a, name, '')
        if a.withdrawn_at is None:
            a.withdrawn_at = now
        a.pinned_until = None
        a.revision += 1
        changed = True

    templates_cleared = db.session.scalars(
        update(DbAnnouncementTemplate)
        .filter(DbAnnouncementTemplate.party_id == party.id)
        .filter(DbAnnouncementTemplate.highlight != '')
        .values(highlight='')
        .returning(DbAnnouncementTemplate.id)
    ).all()
    entries_cleared = db.session.scalars(
        update(DbAnnouncementLogEntry)
        .filter(*_entries_with_content(party.id))
        .values(before=None, after=None)
        .returning(DbAnnouncementLogEntry.id)
    ).all()
    reads_deleted = db.session.scalars(
        delete(DbAnnouncementRead)
        .filter(DbAnnouncementRead.announcement_id.in_(announcement_ids))
        .returning(DbAnnouncementRead.announcement_id)
    ).all()

    if not (changed or templates_cleared or entries_cleared or reads_deleted):
        db.session.rollback()
        return Ok(0)

    db.session.add(
        DbAnnouncementLogEntry(
            AnnouncementLogEntryID(generate_uuid7()),
            now,
            party.id,
            None,
            'texts-purged',
            None,
            Origin.onsite.value,
            initiator_id,
            None,
            None,
        )
    )
    db.session.commit()

    return Ok(count)


def count_messages_with_text(party_id: PartyID) -> int:
    """Count the party's messages that still have a text."""
    has_update_text = exists().where(
        DbAnnouncementUpdate.announcement_id == DbAnnouncement.id,
        DbAnnouncementUpdate.text != '',
    )
    stmt = (
        select(func.count(DbAnnouncement.id))
        .filter(DbAnnouncement.party_id == party_id)
        .filter(
            or_(
                *(
                    getattr(DbAnnouncement, name) != ''
                    for name in _TEXT_COLUMNS
                ),
                has_update_text,
            )
        )
    )
    return db.session.scalar(stmt) or 0


def is_purge_overdue(party: Party, now: datetime) -> bool:
    """Tell if texts are still stored 30 days after the party has ended."""
    if now < party.ends_at + PURGE_DUE_AFTER:
        return False

    return has_stored_texts(party.id)


def has_stored_texts(party_id: PartyID) -> bool:
    """Tell if a purge would still delete a text."""
    # The log still has the texts of deleted messages.
    return count_messages_with_text(party_id) > 0 or bool(
        db.session.scalar(
            select(
                or_(
                    exists().where(*_entries_with_content(party_id)),
                    exists().where(
                        DbAnnouncementTemplate.party_id == party_id,
                        DbAnnouncementTemplate.highlight != '',
                    ),
                )
            )
        )
    )


def _entries_with_content(party_id: PartyID) -> tuple:
    return (
        DbAnnouncementLogEntry.party_id == party_id,
        or_(
            DbAnnouncementLogEntry.before.is_not(None),
            DbAnnouncementLogEntry.after.is_not(None),
        ),
    )
