"""
byceps.services.onsite.dbmodels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.party.models import PartyID

from .models import NoteID, ScheduleEntryID, ServerID


class DbOnsiteSettings(db.Model):
    """The opening window of a party's on-site page."""

    __tablename__ = 'onsite_settings'
    __table_args__ = (
        db.CheckConstraint(
            "mode IN ('auto', 'open', 'closed')", name='ck_onsite_settings_mode'
        ),
        db.CheckConstraint(
            'closes_at > opens_at', name='ck_onsite_settings_window'
        ),
    )

    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText,
        db.ForeignKey('parties.id', ondelete='CASCADE'),
        primary_key=True,
    )
    mode: Mapped[str] = mapped_column(db.UnicodeText)
    opens_at: Mapped[datetime | None]
    closes_at: Mapped[datetime | None]

    def __init__(
        self,
        party_id: PartyID,
        mode: str,
        opens_at: datetime | None,
        closes_at: datetime | None,
    ) -> None:
        self.party_id = party_id
        self.mode = mode
        self.opens_at = opens_at
        self.closes_at = closes_at


class DbScheduleEntry(db.Model):
    """An entry of a party's timetable."""

    __tablename__ = 'onsite_schedule_entries'
    __table_args__ = (
        db.CheckConstraint(
            'tournament_id IS NOT NULL'
            ' OR (starts_at IS NOT NULL AND ends_at IS NOT NULL)',
            name='ck_onsite_schedule_entries_times',
        ),
        db.CheckConstraint(
            'ends_at > starts_at', name='ck_onsite_schedule_entries_end'
        ),
        db.Index('ix_onsite_schedule_entries_party_id', 'party_id'),
    )

    id: Mapped[ScheduleEntryID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText, db.ForeignKey('parties.id', ondelete='CASCADE')
    )
    title: Mapped[str] = mapped_column(db.UnicodeText)
    place: Mapped[str] = mapped_column(db.UnicodeText)
    starts_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]
    original_starts_at: Mapped[datetime | None]
    original_ends_at: Mapped[datetime | None]
    # No foreign key: the tournament module is optional.
    tournament_id: Mapped[UUID | None] = mapped_column(db.Uuid)
    revision: Mapped[int] = mapped_column(default=1, server_default=text('1'))

    def __init__(
        self,
        entry_id: ScheduleEntryID,
        party_id: PartyID,
        title: str,
        place: str,
        starts_at: datetime | None,
        ends_at: datetime | None,
        original_starts_at: datetime | None,
        original_ends_at: datetime | None,
        tournament_id: UUID | None,
    ) -> None:
        self.id = entry_id
        self.party_id = party_id
        self.title = title
        self.place = place
        self.starts_at = starts_at
        self.ends_at = ends_at
        self.original_starts_at = original_starts_at
        self.original_ends_at = original_ends_at
        self.tournament_id = tournament_id


class DbServer(db.Model):
    """A server address of a party."""

    __tablename__ = 'onsite_servers'
    __table_args__ = (
        db.CheckConstraint(
            "kind IN ('game', 'voice', 'server')",
            name='ck_onsite_servers_kind',
        ),
        db.Index('ix_onsite_servers_party_id', 'party_id'),
    )

    id: Mapped[ServerID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText, db.ForeignKey('parties.id', ondelete='CASCADE')
    )
    name: Mapped[str] = mapped_column(db.UnicodeText)
    address: Mapped[str] = mapped_column(db.UnicodeText)
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    hidden: Mapped[bool]
    position: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1, server_default=text('1'))

    def __init__(
        self,
        server_id: ServerID,
        party_id: PartyID,
        name: str,
        address: str,
        kind: str,
        hidden: bool,
        position: int,
    ) -> None:
        self.id = server_id
        self.party_id = party_id
        self.name = name
        self.address = address
        self.kind = kind
        self.hidden = hidden
        self.position = position


class DbNote(db.Model):
    """A piece of venue information of a party."""

    __tablename__ = 'onsite_notes'
    __table_args__ = (db.Index('ix_onsite_notes_party_id', 'party_id'),)

    id: Mapped[NoteID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText, db.ForeignKey('parties.id', ondelete='CASCADE')
    )
    title: Mapped[str] = mapped_column(db.UnicodeText)
    body: Mapped[str] = mapped_column(db.UnicodeText)
    position: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1, server_default=text('1'))

    def __init__(
        self,
        note_id: NoteID,
        party_id: PartyID,
        title: str,
        body: str,
        position: int,
    ) -> None:
        self.id = note_id
        self.party_id = party_id
        self.title = title
        self.body = body
        self.position = position
