"""
byceps.services.announcement.dbmodels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from typing import Any

from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .models import (
    AnnouncementID,
    AnnouncementLogEntryID,
    AnnouncementTemplateID,
    AnnouncementUpdateID,
)


class DbAnnouncement(db.Model):
    """An announcement of a party."""

    __tablename__ = 'announcements'
    __table_args__ = (
        db.CheckConstraint(
            "origin IN ('onsite', 'projector')",
            name='ck_announcements_origin',
        ),
        db.CheckConstraint(
            "category IN ('orga', 'tournaments', 'tech', 'catering')",
            name='ck_announcements_category',
        ),
        db.CheckConstraint(
            "priority IN ('normal', 'important', 'urgent')",
            name='ck_announcements_priority',
        ),
        db.CheckConstraint(
            "display_mode IN ('banner', 'fullscreen', 'rotation')",
            name='ck_announcements_display_mode',
        ),
        db.CheckConstraint(
            "accent IN ('orange', 'blue', 'green', 'red')",
            name='ck_announcements_accent',
        ),
        db.CheckConstraint(
            'pinned_until IS NULL OR in_guest_feed',
            name='ck_announcements_pin_in_feed',
        ),
        db.CheckConstraint('revision >= 1', name='ck_announcements_revision'),
    )

    id: Mapped[AnnouncementID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText,
        db.ForeignKey('parties.id', ondelete='CASCADE'),
        index=True,
    )
    origin: Mapped[str] = mapped_column(db.UnicodeText)
    title: Mapped[str] = mapped_column(db.UnicodeText)
    highlight: Mapped[str] = mapped_column(db.UnicodeText)
    body: Mapped[str] = mapped_column(db.UnicodeText)
    screen_text: Mapped[str] = mapped_column(db.UnicodeText)
    screen_text_revision: Mapped[int]
    category: Mapped[str] = mapped_column(db.UnicodeText)
    priority: Mapped[str] = mapped_column(db.UnicodeText)
    sensitive: Mapped[bool]
    in_guest_feed: Mapped[bool]
    screen_keys: Mapped[list[str]] = mapped_column(db.JSONB)
    all_screens: Mapped[bool]
    display_mode: Mapped[str] = mapped_column(db.UnicodeText)
    banner_at_top: Mapped[bool]
    accent: Mapped[str] = mapped_column(db.UnicodeText)
    seconds_per_round: Mapped[int]
    is_draft: Mapped[bool]
    publish_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    pinned_until: Mapped[datetime | None]
    hide_after_expiry: Mapped[bool]
    resolved_at: Mapped[datetime | None]
    withdrawn_at: Mapped[datetime | None]
    text_revision: Mapped[int]
    revision: Mapped[int]
    created_at: Mapped[datetime]
    created_by: Mapped[UserID] = mapped_column(
        db.Uuid, db.ForeignKey('users.id')
    )

    def __init__(
        self,
        announcement_id: AnnouncementID,
        party_id: PartyID,
        origin: str,
        title: str,
        highlight: str,
        body: str,
        screen_text: str,
        screen_text_revision: int,
        category: str,
        priority: str,
        sensitive: bool,
        in_guest_feed: bool,
        screen_keys: list[str],
        all_screens: bool,
        display_mode: str,
        banner_at_top: bool,
        accent: str,
        seconds_per_round: int,
        is_draft: bool,
        publish_at: datetime,
        expires_at: datetime,
        pinned_until: datetime | None,
        hide_after_expiry: bool,
        resolved_at: datetime | None,
        withdrawn_at: datetime | None,
        text_revision: int,
        revision: int,
        created_at: datetime,
        created_by: UserID,
    ) -> None:
        self.id = announcement_id
        self.party_id = party_id
        self.origin = origin
        self.title = title
        self.highlight = highlight
        self.body = body
        self.screen_text = screen_text
        self.screen_text_revision = screen_text_revision
        self.category = category
        self.priority = priority
        self.sensitive = sensitive
        self.in_guest_feed = in_guest_feed
        self.screen_keys = screen_keys
        self.all_screens = all_screens
        self.display_mode = display_mode
        self.banner_at_top = banner_at_top
        self.accent = accent
        self.seconds_per_round = seconds_per_round
        self.is_draft = is_draft
        self.publish_at = publish_at
        self.expires_at = expires_at
        self.pinned_until = pinned_until
        self.hide_after_expiry = hide_after_expiry
        self.resolved_at = resolved_at
        self.withdrawn_at = withdrawn_at
        self.text_revision = text_revision
        self.revision = revision
        self.created_at = created_at
        self.created_by = created_by


class DbAnnouncementUpdate(db.Model):
    """A later text of an announcement."""

    __tablename__ = 'announcement_updates'
    __table_args__ = (
        db.CheckConstraint(
            "kind IN ('update', 'resolved', 'reopened', 'addendum')",
            name='ck_announcement_updates_kind',
        ),
    )

    id: Mapped[AnnouncementUpdateID] = mapped_column(db.Uuid, primary_key=True)
    announcement_id: Mapped[AnnouncementID] = mapped_column(
        db.Uuid,
        db.ForeignKey('announcements.id', ondelete='CASCADE'),
        index=True,
    )
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    text: Mapped[str] = mapped_column(db.UnicodeText)
    created_at: Mapped[datetime]
    created_by: Mapped[UserID] = mapped_column(
        db.Uuid, db.ForeignKey('users.id')
    )

    def __init__(
        self,
        update_id: AnnouncementUpdateID,
        announcement_id: AnnouncementID,
        kind: str,
        text: str,
        created_at: datetime,
        created_by: UserID,
    ) -> None:
        self.id = update_id
        self.announcement_id = announcement_id
        self.kind = kind
        self.text = text
        self.created_at = created_at
        self.created_by = created_by


class DbAnnouncementRead(db.Model):
    """The text revision a user has read."""

    __tablename__ = 'announcement_reads'

    announcement_id: Mapped[AnnouncementID] = mapped_column(
        db.Uuid,
        db.ForeignKey('announcements.id', ondelete='CASCADE'),
        primary_key=True,
    )
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey('users.id', ondelete='CASCADE'),
        primary_key=True,
    )
    text_revision: Mapped[int]

    def __init__(
        self,
        announcement_id: AnnouncementID,
        user_id: UserID,
        text_revision: int,
    ) -> None:
        self.announcement_id = announcement_id
        self.user_id = user_id
        self.text_revision = text_revision


class DbAnnouncementTemplate(db.Model):
    """A template, or a change to a built-in one."""

    __tablename__ = 'announcement_templates'
    __table_args__ = (
        db.UniqueConstraint(
            'party_id', 'builtin_key', name='uq_announcement_templates_builtin'
        ),
        db.CheckConstraint(
            "accent IN ('orange', 'blue', 'green', 'red')",
            name='ck_announcement_templates_accent',
        ),
        db.CheckConstraint(
            "display_mode IN ('banner', 'fullscreen', 'rotation')",
            name='ck_announcement_templates_display_mode',
        ),
    )

    id: Mapped[AnnouncementTemplateID] = mapped_column(
        db.Uuid, primary_key=True
    )
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText, db.ForeignKey('parties.id', ondelete='CASCADE')
    )
    builtin_key: Mapped[str | None] = mapped_column(db.UnicodeText)
    title: Mapped[str] = mapped_column(db.UnicodeText)
    highlight: Mapped[str] = mapped_column(db.UnicodeText)
    body: Mapped[str] = mapped_column(db.UnicodeText)
    accent: Mapped[str] = mapped_column(db.UnicodeText)
    display_mode: Mapped[str] = mapped_column(db.UnicodeText)
    minutes: Mapped[int]
    sensitive: Mapped[bool]
    hidden: Mapped[bool]

    def __init__(
        self,
        template_id: AnnouncementTemplateID,
        party_id: PartyID,
        builtin_key: str | None,
        title: str,
        highlight: str,
        body: str,
        accent: str,
        display_mode: str,
        minutes: int,
        sensitive: bool,
        hidden: bool,
    ) -> None:
        self.id = template_id
        self.party_id = party_id
        self.builtin_key = builtin_key
        self.title = title
        self.highlight = highlight
        self.body = body
        self.accent = accent
        self.display_mode = display_mode
        self.minutes = minutes
        self.sensitive = sensitive
        self.hidden = hidden


class DbAnnouncementLogEntry(db.Model):
    """An audit entry, kept without foreign keys."""

    __tablename__ = 'announcement_log_entries'
    __table_args__ = (
        db.Index(
            'uq_announcement_log_entries_automatic',
            'announcement_id',
            'operation',
            'occurred_at',
            unique=True,
            postgresql_where=sql_text('initiator_id IS NULL'),
        ),
    )

    id: Mapped[AnnouncementLogEntryID] = mapped_column(
        db.Uuid, primary_key=True
    )
    occurred_at: Mapped[datetime]
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText, index=True)
    announcement_id: Mapped[AnnouncementID | None] = mapped_column(db.Uuid)
    operation: Mapped[str] = mapped_column(db.UnicodeText)
    revision: Mapped[int | None]
    module: Mapped[str] = mapped_column(db.UnicodeText)
    initiator_id: Mapped[UserID | None] = mapped_column(db.Uuid)
    before: Mapped[dict[str, Any] | None] = mapped_column(
        db.JSONB(none_as_null=True)
    )
    after: Mapped[dict[str, Any] | None] = mapped_column(
        db.JSONB(none_as_null=True)
    )

    def __init__(
        self,
        entry_id: AnnouncementLogEntryID,
        occurred_at: datetime,
        party_id: PartyID,
        announcement_id: AnnouncementID | None,
        operation: str,
        revision: int | None,
        module: str,
        initiator_id: UserID | None,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        self.id = entry_id
        self.occurred_at = occurred_at
        self.party_id = party_id
        self.announcement_id = announcement_id
        self.operation = operation
        self.revision = revision
        self.module = module
        self.initiator_id = initiator_id
        self.before = before
        self.after = after
