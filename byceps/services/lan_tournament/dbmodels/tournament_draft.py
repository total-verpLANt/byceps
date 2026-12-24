"""
byceps.services.lan_tournament.dbmodels.tournament_draft
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.tournament_draft import (
    TournamentDraftID,
)
from byceps.services.lan_tournament.models.tournament_image import (
    TournamentImageID,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder


class DbTournamentDraft(db.Model):
    """An unfinished tournament or template in the editor."""

    __tablename__ = 'lan_tournament_drafts'
    # Named as in migration 031, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint('id', name='pk_lan_tournament_drafts'),
        db.CheckConstraint(
            "kind IN ('TOURNAMENT', 'TEMPLATE')",
            name='ck_lan_tournament_drafts_kind',
        ),
        db.CheckConstraint(
            "jsonb_typeof(form_values) = 'object'",
            name='ck_lan_tournament_drafts_form_values',
        ),
        db.Index('ix_lan_tournament_drafts_party_id', 'party_id'),
    )

    id: Mapped[TournamentDraftID] = mapped_column(db.Uuid)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText,
        db.ForeignKey('parties.id', name='fk_lan_tournament_drafts_party_id'),
    )
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    title: Mapped[str] = mapped_column(db.UnicodeText)
    form_values: Mapped[dict[str, str]] = mapped_column(
        db.JSONB(none_as_null=True)
    )
    step: Mapped[int] = mapped_column(db.SmallInteger)
    image_id: Mapped[TournamentImageID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_images.id',
            name='fk_lan_tournament_drafts_image_id',
            ondelete='SET NULL',
        ),
    )
    version: Mapped[int] = mapped_column(
        db.Integer, default=1, server_default='1'
    )
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    creator_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey('users.id', name='fk_lan_tournament_drafts_creator_id'),
    )
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    updated_by_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_drafts_updated_by_id'
        ),
    )

    def __init__(
        self,
        draft_id: TournamentDraftID,
        party_id: PartyID,
        kind: str,
        title: str,
        form_values: dict[str, str],
        step: int,
        image_id: TournamentImageID | None,
        created_at: datetime,
        creator_id: UserID,
    ) -> None:
        self.id = draft_id
        self.party_id = party_id
        self.kind = kind
        self.title = title
        self.form_values = form_values
        self.step = step
        self.image_id = image_id
        self.version = 1
        self.created_at = created_at
        self.creator_id = creator_id
        self.updated_at = created_at
        self.updated_by_id = creator_id

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('title')
            .build()
        )
