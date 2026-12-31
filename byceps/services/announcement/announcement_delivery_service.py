"""
byceps.services.announcement.announcement_delivery_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

What guests, the website strip and screens get. Only `mark_read` writes.
"""

from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from . import announcement_domain_service as rules, announcement_repository
from .dbmodels import DbAnnouncement, DbAnnouncementRead
from .models import (
    Accent,
    Announcement,
    AnnouncementID,
    AnnouncementPriority,
    DisplayMode,
    Feed,
    Origin,
    ScreenMessage,
    StripItem,
)


def get_feed(party_id: PartyID, user_id: UserID, now: datetime) -> Feed:
    """Return the messages that guests see, and which the user has not read."""
    visible = [
        a
        for a in announcement_repository.get_announcements_for_party(party_id)
        if rules.is_visible_to_guests(a, now)
    ]
    visible.sort(key=_newest_at, reverse=True)

    pinned = sorted(
        (a for a in visible if rules.is_pinned_at(a, now)),
        key=_pin_weight,
        reverse=True,
    )
    others = tuple(a for a in visible if not rules.is_pinned_at(a, now))

    read = dict(
        db.session.execute(
            select(
                DbAnnouncementRead.announcement_id,
                DbAnnouncementRead.text_revision,
            )
            .filter(DbAnnouncementRead.user_id == user_id)
            .filter(
                DbAnnouncementRead.announcement_id.in_([a.id for a in visible])
            )
        )
        .tuples()
        .all()
    )
    unread_ids = frozenset(
        a.id for a in visible if a.text_revision > read.get(a.id, 0)
    )

    return Feed(pinned=tuple(pinned), others=others, unread_ids=unread_ids)


def count_unread(party_id: PartyID, user_id: UserID, now: datetime) -> int:
    """Count the messages of the feed that the user has not read."""
    stmt = (
        select(func.count(DbAnnouncement.id))
        .outerjoin(
            DbAnnouncementRead,
            db.and_(
                DbAnnouncementRead.announcement_id == DbAnnouncement.id,
                DbAnnouncementRead.user_id == user_id,
            ),
        )
        .filter(*_visible_to_guests(party_id, now))
        .filter(
            DbAnnouncement.text_revision
            > func.coalesce(DbAnnouncementRead.text_revision, 0)
        )
    )
    return db.session.scalar(stmt) or 0


def get_strip(party_id: PartyID, now: datetime) -> list[StripItem]:
    """Return the pinned messages. The caller checks the audience."""
    pinned = [
        a
        for a in announcement_repository.get_pinned_announcements(party_id, now)
        if rules.is_pinned_at(a, now) and rules.is_visible_to_guests(a, now)
    ]
    pinned.sort(key=_pin_weight, reverse=True)

    return [
        StripItem(
            id=a.id,
            title=a.title,
            highlight=a.highlight,
            text=a.updates[-1].text if a.updates else a.body,
            priority=a.priority,
        )
        for a in pinned
    ]


def get_screen_messages(
    party_id: PartyID, screen_key: str, now: datetime
) -> list[ScreenMessage]:
    """Return the messages of that screen, urgent first, then newest."""
    announcements = announcement_repository.get_announcements_for_party(
        party_id
    )
    return [
        _to_screen_message(a)
        for a in rules.select_for_screen(announcements, screen_key, now)
    ]


def find_single_screen_message(
    party_id: PartyID, announcement_id: AnnouncementID, now: datetime
) -> ScreenMessage | None:
    """Return the fullscreen message if it is on air, else `None`."""
    a = announcement_repository.find_announcement(party_id, announcement_id)
    if (
        a is None
        or a.display_mode is not DisplayMode.fullscreen
        or not rules.is_on_air(a, now)
    ):
        return None

    return _to_screen_message(a)


def mark_read(
    party_id: PartyID,
    user_id: UserID,
    revisions: Mapping[AnnouncementID, int],
    now: datetime,
) -> None:
    """Remember the text revisions that the page has shown to the user."""
    rows = db.session.execute(
        select(DbAnnouncement.id, DbAnnouncement.text_revision)
        .filter(*_visible_to_guests(party_id, now))
        .filter(DbAnnouncement.id.in_(list(revisions)))
        # Ordered, so that concurrent requests cannot deadlock.
        .order_by(DbAnnouncement.id)
    ).tuples()

    values = [
        {
            'announcement_id': announcement_id,
            'user_id': user_id,
            'text_revision': min(revisions[announcement_id], text_revision),
        }
        for announcement_id, text_revision in rows
        if revisions[announcement_id] >= 1
    ]
    if not values:
        return

    stmt = insert(DbAnnouncementRead).values(values)
    db.session.execute(
        stmt.on_conflict_do_update(
            index_elements=['announcement_id', 'user_id'],
            set_={
                'text_revision': func.greatest(
                    DbAnnouncementRead.text_revision,
                    stmt.excluded.text_revision,
                )
            },
        )
    )
    db.session.commit()


def _visible_to_guests(party_id: PartyID, now: datetime) -> tuple:
    """Return `is_visible_to_guests` of the domain service as SQL."""
    return (
        DbAnnouncement.party_id == party_id,
        DbAnnouncement.in_guest_feed,
        ~DbAnnouncement.is_draft,
        DbAnnouncement.withdrawn_at.is_(None),
        DbAnnouncement.publish_at <= now,
        or_(
            DbAnnouncement.resolved_at.is_not(None),
            DbAnnouncement.expires_at > now,
            ~DbAnnouncement.hide_after_expiry,
        ),
    )


def _newest_at(a: Announcement) -> datetime:
    return a.updates[-1].created_at if a.updates else a.publish_at


def _pin_weight(a: Announcement) -> tuple[bool, datetime]:
    return a.priority is AnnouncementPriority.urgent, _newest_at(a)


def _to_screen_message(a: Announcement) -> ScreenMessage:
    onsite = a.origin is Origin.onsite
    urgent = a.priority is AnnouncementPriority.urgent
    return ScreenMessage(
        id=a.id,
        revision=a.revision,
        title=a.category if onsite else a.title,
        highlight='' if onsite else a.highlight,
        text=rules.text_for_screen(a),
        accent=Accent.red if urgent else a.accent,
        display_mode=a.display_mode,
        at_top=a.banner_at_top,
        seconds=a.seconds_per_round,
        ends_at=rules.air_ends_at(a),
    )
