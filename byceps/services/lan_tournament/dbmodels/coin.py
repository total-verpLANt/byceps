"""
byceps.services.lan_tournament.dbmodels.coin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.coin import (
    CoinAdjustmentID,
    CoinMovementID,
)
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder


class DbPartyCoinSettings(db.Model):
    """The coin budget rules of one party.

    The party ID has no foreign key, as in the dashboard thresholds.
    """

    __tablename__ = 'lan_tournament_party_coin_settings'
    # Named as in migration 030, because code dispatches on the names.
    __table_args__ = (
        db.CheckConstraint(
            'default_coins BETWEEN 0 AND 10000',
            name='ck_lan_tournament_party_coin_settings_default_coins',
        ),
    )

    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText, primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        default=False, server_default=db.false()
    )
    default_coins: Mapped[int] = mapped_column(
        db.Integer, default=0, server_default='0'
    )
    revision: Mapped[int] = mapped_column(
        db.Integer, default=0, server_default='0'
    )
    updated_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    updated_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id',
            name='fk_lan_tournament_party_coin_settings_updated_by',
        ),
        default=None,
    )

    def __init__(
        self,
        party_id: PartyID,
        enabled: bool,
        default_coins: int,
        revision: int,
        updated_at: datetime,
        updated_by: UserID | None,
    ) -> None:
        self.party_id = party_id
        self.enabled = enabled
        self.default_coins = default_coins
        self.revision = revision
        self.updated_at = updated_at
        self.updated_by = updated_by

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('enabled')
            .add_with_lookup('default_coins')
            .build()
        )


class DbCoinAccount(db.Model):
    """The adjustment an orga granted to one user for one party."""

    __tablename__ = 'lan_tournament_coin_accounts'
    # Named as in migration 030, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint(
            'party_id', 'user_id', name='pk_lan_tournament_coin_accounts'
        ),
        db.CheckConstraint(
            'adjustment BETWEEN -10000 AND 10000',
            name='ck_lan_tournament_coin_accounts_adjustment',
        ),
    )

    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_coin_accounts_user_id'
        ),
    )
    adjustment: Mapped[int] = mapped_column(
        db.Integer, default=0, server_default='0'
    )

    def __init__(
        self, party_id: PartyID, user_id: UserID, adjustment: int = 0
    ) -> None:
        self.party_id = party_id
        self.user_id = user_id
        self.adjustment = adjustment

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('user_id')
            .add_with_lookup('adjustment')
            .build()
        )


class DbCoinAdjustment(db.Model):
    """One change of a coin account, kept as history."""

    __tablename__ = 'lan_tournament_coin_adjustments'
    # Named as in migration 030, because code dispatches on the names.
    __table_args__ = (
        db.CheckConstraint(
            'delta <> 0',
            name='ck_lan_tournament_coin_adjustments_delta',
        ),
        db.Index(
            'ix_lan_tournament_coin_adjustments_party_user',
            'party_id',
            'user_id',
        ),
    )

    id: Mapped[CoinAdjustmentID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_coin_adjustments_user_id'
        ),
    )
    delta: Mapped[int] = mapped_column(db.Integer)
    reason: Mapped[str] = mapped_column(db.UnicodeText)
    initiator_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_coin_adjustments_initiator_id'
        ),
    )
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))

    def __init__(
        self,
        adjustment_id: CoinAdjustmentID,
        party_id: PartyID,
        user_id: UserID,
        delta: int,
        reason: str,
        initiator_id: UserID,
        created_at: datetime,
    ) -> None:
        self.id = adjustment_id
        self.party_id = party_id
        self.user_id = user_id
        self.delta = delta
        self.reason = reason
        self.initiator_id = initiator_id
        self.created_at = created_at

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('user_id')
            .add_with_lookup('delta')
            .build()
        )


class DbCoinMovement(db.Model):
    """Coins that a tournament took from a user or gave back.

    The tournament and the participant have no foreign key: the history
    outlives them.
    """

    __tablename__ = 'lan_tournament_coin_movements'
    # Named as in migrations 033 and 034.
    __table_args__ = (
        db.PrimaryKeyConstraint('id', name='pk_lan_tournament_coin_movements'),
        db.CheckConstraint(
            'delta <> 0',
            name='ck_lan_tournament_coin_movements_delta',
        ),
        db.CheckConstraint(
            "kind IN ('BOUND', 'COST_CHANGED', 'ELIMINATED', 'LEFT', "
            "'TOURNAMENT_ENDED', 'TOURNAMENT_DELETED', 'WAITLISTED')",
            name='ck_lan_tournament_coin_movements_kind',
        ),
        db.Index(
            'ix_lan_tournament_coin_movements_party_occurred_at',
            'party_id',
            'occurred_at',
        ),
    )

    id: Mapped[CoinMovementID] = mapped_column(db.Uuid)
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_coin_movements_user_id'
        ),
    )
    participant_id: Mapped[TournamentParticipantID] = mapped_column(db.Uuid)
    tournament_id: Mapped[TournamentID] = mapped_column(db.Uuid)
    tournament_name: Mapped[str] = mapped_column(db.UnicodeText)
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    delta: Mapped[int] = mapped_column(db.Integer)
    occurred_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))

    def __init__(
        self,
        movement_id: CoinMovementID,
        party_id: PartyID,
        user_id: UserID,
        participant_id: TournamentParticipantID,
        tournament_id: TournamentID,
        tournament_name: str,
        kind: str,
        delta: int,
        occurred_at: datetime,
    ) -> None:
        self.id = movement_id
        self.party_id = party_id
        self.user_id = user_id
        self.participant_id = participant_id
        self.tournament_id = tournament_id
        self.tournament_name = tournament_name
        self.kind = kind
        self.delta = delta
        self.occurred_at = occurred_at

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('user_id')
            .add_with_lookup('kind')
            .add_with_lookup('delta')
            .build()
        )
