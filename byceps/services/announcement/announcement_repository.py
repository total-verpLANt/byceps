"""
byceps.services.announcement.announcement_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Writers only flush; the calling service commits.
"""

from collections import defaultdict
from datetime import datetime

from sqlalchemy import Select, select

from byceps.database import db
from byceps.services.party.models import PartyID

from .dbmodels import DbAnnouncement, DbAnnouncementUpdate
from .models import (
    Accent,
    Announcement,
    AnnouncementCategory,
    AnnouncementID,
    AnnouncementPriority,
    AnnouncementUpdate,
    DisplayMode,
    Origin,
    UpdateKind,
)


def find_announcement(
    party_id: PartyID, announcement_id: AnnouncementID
) -> Announcement | None:
    """Return the party's announcement, or `None` if not found."""
    return next(iter(_load(_select_one(party_id, announcement_id))), None)


def lock_announcement(
    party_id: PartyID, announcement_id: AnnouncementID
) -> Announcement | None:
    """Lock the party's announcement and return it, or `None`."""
    stmt = _select_one(party_id, announcement_id).with_for_update()
    return next(iter(_load(stmt)), None)


def get_announcements_for_party(party_id: PartyID) -> list[Announcement]:
    """Return all announcements of the party, ordered by ID."""
    return _load(
        select(DbAnnouncement)
        .filter_by(party_id=party_id)
        .order_by(DbAnnouncement.id)
    )


def get_pinned_announcements(
    party_id: PartyID, now: datetime
) -> list[Announcement]:
    """Return the party's announcements whose pin has not ended.

    Callers still have to apply `is_pinned_at`.
    """
    return _load(
        select(DbAnnouncement)
        .filter_by(party_id=party_id)
        .filter(DbAnnouncement.pinned_until > now)
        .order_by(DbAnnouncement.id)
    )


def add_announcement(a: Announcement) -> None:
    """Add a new announcement, without updates."""
    db.session.add(
        DbAnnouncement(
            a.id,
            a.party_id,
            created_at=a.created_at,
            created_by=a.created_by,
            **_column_values(a),
        )
    )
    db.session.flush()


def update_announcement(a: Announcement) -> None:
    """Store the changed fields of an announcement."""
    db_announcement = db.session.get_one(DbAnnouncement, a.id)
    for name, value in _column_values(a).items():
        setattr(db_announcement, name, value)
    db.session.flush()


def add_update(
    announcement_id: AnnouncementID, update: AnnouncementUpdate
) -> None:
    """Add a later text to an announcement."""
    db.session.add(
        DbAnnouncementUpdate(
            update.id,
            announcement_id,
            update.kind.value,
            update.text,
            update.created_at,
            update.created_by,
        )
    )
    db.session.flush()


def delete_announcement(announcement_id: AnnouncementID) -> None:
    """Delete an announcement, its updates and read marks."""
    db.session.delete(db.session.get_one(DbAnnouncement, announcement_id))
    db.session.flush()


def _select_one(
    party_id: PartyID, announcement_id: AnnouncementID
) -> Select[tuple[DbAnnouncement]]:
    return select(DbAnnouncement).filter_by(
        id=announcement_id, party_id=party_id
    )


def _load(stmt: Select[tuple[DbAnnouncement]]) -> list[Announcement]:
    """Load announcements and their updates with two queries."""
    db_announcements = db.session.scalars(
        stmt.execution_options(populate_existing=True)
    ).all()
    if not db_announcements:
        return []

    db_updates = db.session.scalars(
        select(DbAnnouncementUpdate)
        .filter(
            DbAnnouncementUpdate.announcement_id.in_(
                [a.id for a in db_announcements]
            )
        )
        .order_by(DbAnnouncementUpdate.created_at, DbAnnouncementUpdate.id)
    ).all()

    updates = defaultdict(list)
    for u in db_updates:
        updates[u.announcement_id].append(
            AnnouncementUpdate(
                id=u.id,
                kind=UpdateKind(u.kind),
                text=u.text,
                created_at=u.created_at,
                created_by=u.created_by,
            )
        )

    return [_to_announcement(a, tuple(updates[a.id])) for a in db_announcements]


def _column_values(a: Announcement) -> dict:
    """Return the values of the columns that a writer can change."""
    return {
        'origin': a.origin.value,
        'title': a.title,
        'highlight': a.highlight,
        'body': a.body,
        'screen_text': a.screen_text,
        'screen_text_revision': a.screen_text_revision,
        'category': a.category.value,
        'priority': a.priority.value,
        'sensitive': a.sensitive,
        'in_guest_feed': a.in_guest_feed,
        'screen_keys': list(a.screen_keys),
        'all_screens': a.all_screens,
        'display_mode': a.display_mode.value,
        'banner_at_top': a.banner_at_top,
        'accent': a.accent.value,
        'seconds_per_round': a.seconds_per_round,
        'is_draft': a.is_draft,
        'publish_at': a.publish_at,
        'expires_at': a.expires_at,
        'pinned_until': a.pinned_until,
        'hide_after_expiry': a.hide_after_expiry,
        'resolved_at': a.resolved_at,
        'withdrawn_at': a.withdrawn_at,
        'text_revision': a.text_revision,
        'revision': a.revision,
    }


def _to_announcement(
    a: DbAnnouncement, updates: tuple[AnnouncementUpdate, ...]
) -> Announcement:
    return Announcement(
        id=a.id,
        party_id=a.party_id,
        origin=Origin(a.origin),
        title=a.title,
        highlight=a.highlight,
        body=a.body,
        screen_text=a.screen_text,
        screen_text_revision=a.screen_text_revision,
        category=AnnouncementCategory(a.category),
        priority=AnnouncementPriority(a.priority),
        sensitive=a.sensitive,
        in_guest_feed=a.in_guest_feed,
        screen_keys=tuple(a.screen_keys),
        all_screens=a.all_screens,
        display_mode=DisplayMode(a.display_mode),
        banner_at_top=a.banner_at_top,
        accent=Accent(a.accent),
        seconds_per_round=a.seconds_per_round,
        is_draft=a.is_draft,
        publish_at=a.publish_at,
        expires_at=a.expires_at,
        pinned_until=a.pinned_until,
        hide_after_expiry=a.hide_after_expiry,
        resolved_at=a.resolved_at,
        withdrawn_at=a.withdrawn_at,
        text_revision=a.text_revision,
        revision=a.revision,
        created_at=a.created_at,
        created_by=a.created_by,
        updates=updates,
    )
