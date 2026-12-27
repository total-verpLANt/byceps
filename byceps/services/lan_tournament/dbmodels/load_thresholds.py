"""
byceps.services.lan_tournament.dbmodels.load_thresholds
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID


class DbLoadPartyThresholds(db.Model):
    """The override of the load overview thresholds of one party.

    The party ID is a snapshot without a foreign key. A missing row means
    the default applies.
    """

    __tablename__ = 'lan_tournament_load_party_thresholds'
    # Named as in migration 036, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint(
            'party_id', name='pk_lan_tournament_load_party_thresholds'
        ),
        db.CheckConstraint(
            'yellow_count >= 1',
            name='ck_lan_tournament_load_party_thresholds_yellow_min',
        ),
        db.CheckConstraint(
            'yellow_count < red_count',
            name='ck_lan_tournament_load_party_thresholds_order',
        ),
        db.CheckConstraint(
            'red_count <= 100',
            name='ck_lan_tournament_load_party_thresholds_red_max',
        ),
    )

    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    yellow_count: Mapped[int] = mapped_column(db.Integer)
    red_count: Mapped[int] = mapped_column(db.Integer)
    revision: Mapped[int] = mapped_column(
        db.Integer, nullable=False, default=1, server_default='1'
    )
    updated_at: Mapped[datetime]
    updated_by: Mapped[UserID] = mapped_column(db.Uuid)

    def __init__(
        self,
        party_id: PartyID,
        yellow_count: int,
        red_count: int,
        updated_at: datetime,
        updated_by: UserID,
        *,
        revision: int = 1,
    ) -> None:
        self.party_id = party_id
        self.yellow_count = yellow_count
        self.red_count = red_count
        self.revision = revision
        self.updated_at = updated_at
        self.updated_by = updated_by
