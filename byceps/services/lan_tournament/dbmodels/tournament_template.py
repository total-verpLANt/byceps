"""
byceps.services.lan_tournament.dbmodels.tournament_template
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.brand.models import BrandID
from byceps.services.lan_tournament.models.tournament_image import (
    TournamentImageID,
)
from byceps.services.lan_tournament.models.tournament_template import (
    TournamentTemplateID,
)
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder


class DbTournamentTemplate(db.Model):
    """A reusable set of tournament editor values.

    Every party can use it; `brand_id` tells where it was created.
    """

    __tablename__ = 'lan_tournament_templates'
    # Named as in migration 031, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint('id', name='pk_lan_tournament_templates'),
        db.CheckConstraint(
            "jsonb_typeof(form_values) = 'object'",
            name='ck_lan_tournament_templates_form_values',
        ),
        db.Index('ix_lan_tournament_templates_brand_id', 'brand_id'),
    )

    id: Mapped[TournamentTemplateID] = mapped_column(db.Uuid)
    brand_id: Mapped[BrandID] = mapped_column(
        db.UnicodeText,
        db.ForeignKey('brands.id', name='fk_lan_tournament_templates_brand_id'),
    )
    name: Mapped[str] = mapped_column(db.UnicodeText)
    form_values: Mapped[dict[str, str]] = mapped_column(
        db.JSONB(none_as_null=True)
    )
    image_id: Mapped[TournamentImageID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_images.id',
            name='fk_lan_tournament_templates_image_id',
            ondelete='SET NULL',
        ),
    )
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    creator_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_templates_creator_id'
        ),
    )

    def __init__(
        self,
        template_id: TournamentTemplateID,
        brand_id: BrandID,
        name: str,
        form_values: dict[str, str],
        image_id: TournamentImageID | None,
        created_at: datetime,
        creator_id: UserID,
    ) -> None:
        self.id = template_id
        self.brand_id = brand_id
        self.name = name
        self.form_values = form_values
        self.image_id = image_id
        self.created_at = created_at
        self.creator_id = creator_id

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('brand_id')
            .add_with_lookup('name')
            .build()
        )
