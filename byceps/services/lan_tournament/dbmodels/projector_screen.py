"""
byceps.services.lan_tournament.dbmodels.projector_screen
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.projector_screen import (
    ProjectorScreenID,
)
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID


class DbProjectorScreen(db.Model):
    """A named projector screen of a party and its settings.

    The party, tournament and user IDs are snapshots without foreign keys.
    """

    __tablename__ = 'lan_tournament_projector_screens'
    # Named as in migration 038, because code dispatches on the names.
    __table_args__ = (
        db.UniqueConstraint(
            'party_id',
            'slug',
            name='uq_lan_tournament_projector_screens_slug',
        ),
        db.CheckConstraint(
            "mode IN ('show', 'matches', 'bracket')",
            name='ck_lan_tournament_projector_screens_mode',
        ),
        db.CheckConstraint(
            'seconds_per_view BETWEEN 5 AND 120',
            name='ck_lan_tournament_projector_screens_seconds',
        ),
        db.CheckConstraint(
            'char_length(name) BETWEEN 1 AND 40',
            name='ck_lan_tournament_projector_screens_name',
        ),
        db.CheckConstraint(
            'revision >= 1',
            name='ck_lan_tournament_projector_screens_revision',
        ),
        db.Index(
            'uq_lan_tournament_projector_screens_name',
            'party_id',
            db.text('lower(name)'),
            unique=True,
        ),
    )

    id: Mapped[ProjectorScreenID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    slug: Mapped[str] = mapped_column(db.UnicodeText)
    name: Mapped[str] = mapped_column(db.UnicodeText)
    mode: Mapped[str] = mapped_column(db.UnicodeText)
    tournament_ids: Mapped[list[str] | None] = mapped_column(
        db.JSONB(none_as_null=True)
    )
    views: Mapped[list[str]] = mapped_column(db.JSONB(none_as_null=True))
    seconds_per_view: Mapped[int] = mapped_column(db.Integer)
    bracket_tournament_id: Mapped[TournamentID | None] = mapped_column(db.Uuid)
    revision: Mapped[int] = mapped_column(
        db.Integer, nullable=False, default=1, server_default='1'
    )
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    updated_by: Mapped[UserID] = mapped_column(db.Uuid)

    def __init__(
        self,
        screen_id: ProjectorScreenID,
        party_id: PartyID,
        slug: str,
        name: str,
        mode: str,
        views: list[str],
        seconds_per_view: int,
        created_at: datetime,
        updated_at: datetime,
        updated_by: UserID,
        *,
        tournament_ids: list[str] | None = None,
        bracket_tournament_id: TournamentID | None = None,
        revision: int = 1,
    ) -> None:
        self.id = screen_id
        self.party_id = party_id
        self.slug = slug
        self.name = name
        self.mode = mode
        self.tournament_ids = tournament_ids
        self.views = views
        self.seconds_per_view = seconds_per_view
        self.bracket_tournament_id = bracket_tournament_id
        self.revision = revision
        self.created_at = created_at
        self.updated_at = updated_at
        self.updated_by = updated_by
