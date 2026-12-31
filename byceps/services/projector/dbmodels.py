"""
byceps.services.projector.dbmodels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.party.models import PartyID

from .models import ProjectorShowID


class DbProjectorShow(db.Model):
    """A combined show of several screens of a party."""

    __tablename__ = 'projector_shows'
    __table_args__ = (
        db.UniqueConstraint('party_id', 'slug', name='uq_projector_shows_slug'),
        db.CheckConstraint(
            "orientation IN ('landscape', 'portrait')",
            name='ck_projector_shows_orientation',
        ),
        db.CheckConstraint('revision >= 1', name='ck_projector_shows_revision'),
    )

    id: Mapped[ProjectorShowID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText, db.ForeignKey('parties.id', ondelete='CASCADE')
    )
    slug: Mapped[str] = mapped_column(db.UnicodeText)
    name: Mapped[str] = mapped_column(db.UnicodeText)
    orientation: Mapped[str] = mapped_column(db.UnicodeText)
    announcements_only: Mapped[bool]
    revision: Mapped[int]

    def __init__(
        self,
        show_id: ProjectorShowID,
        party_id: PartyID,
        slug: str,
        name: str,
        orientation: str,
        announcements_only: bool,
        revision: int,
    ) -> None:
        self.id = show_id
        self.party_id = party_id
        self.slug = slug
        self.name = name
        self.orientation = orientation
        self.announcements_only = announcements_only
        self.revision = revision


class DbProjectorShowItem(db.Model):
    """A screen within a combined show."""

    __tablename__ = 'projector_show_items'
    __table_args__ = (
        db.CheckConstraint(
            'seconds BETWEEN 5 AND 300', name='ck_projector_show_items_seconds'
        ),
    )

    show_id: Mapped[ProjectorShowID] = mapped_column(
        db.Uuid,
        db.ForeignKey('projector_shows.id', ondelete='CASCADE'),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    source_key: Mapped[str] = mapped_column(db.UnicodeText)
    seconds: Mapped[int]

    def __init__(
        self,
        show_id: ProjectorShowID,
        position: int,
        source_key: str,
        seconds: int,
    ) -> None:
        self.show_id = show_id
        self.position = position
        self.source_key = source_key
        self.seconds = seconds
