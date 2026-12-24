from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from byceps.database import db
from byceps.services.lan_tournament.models.tournament import (
    TournamentID,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.user.dbmodels import DbUser
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder
from byceps.util.uuid import generate_uuid7

from .team import DbTournamentTeam
from .tournament import DbTournament


class DbTournamentParticipant(db.Model):
    """A participant in a LAN tournament."""

    __tablename__ = 'lan_tournament_participants'
    __table_args__ = (
        db.UniqueConstraint('tournament_id', 'user_id'),
        db.Index(
            'ix_lan_tournament_participants_active',
            'tournament_id',
            postgresql_where=text('removed_at IS NULL'),
        ),
        db.CheckConstraint(
            'coin_cost_bound >= 0',
            name='ck_lan_tournament_participants_coin_cost_bound',
        ),
        db.CheckConstraint(
            '(checked_in_at IS NULL) = (checked_in_by IS NULL)',
            name='ck_lan_tournament_participants_checked_in',
        ),
    )

    id: Mapped[TournamentParticipantID] = mapped_column(
        db.Uuid, default=generate_uuid7, primary_key=True
    )
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey('users.id'),
        index=True,
    )
    user: Mapped[DbUser] = relationship(DbUser, foreign_keys=[user_id])
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey('lan_tournaments.id'),
        index=True,
    )
    tournament: Mapped[DbTournament] = relationship(
        DbTournament, foreign_keys=[tournament_id]
    )
    substitute_player: Mapped[bool] = mapped_column(default=False)
    team_id: Mapped[TournamentTeamID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey('lan_tournament_teams.id'),
    )
    team: Mapped[DbTournamentTeam | None] = relationship(DbTournamentTeam)
    created_at: Mapped[datetime]
    removed_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    coin_cost_bound: Mapped[int] = mapped_column(
        db.Integer, nullable=False, default=0, server_default='0'
    )
    coin_overbooked_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    coin_overbooked_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_participants_coin_overbooked_by'
        ),
    )
    coin_overbook_reason: Mapped[str | None] = mapped_column(db.UnicodeText)
    checked_in_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    checked_in_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_participants_checked_in_by'
        ),
    )

    def __init__(
        self,
        participant_id: TournamentParticipantID,
        user_id: UserID,
        tournament_id: TournamentID,
        created_at: datetime,
        *,
        substitute_player: bool = False,
        team_id: TournamentTeamID | None = None,
        coin_cost_bound: int = 0,
        coin_overbooked_at: datetime | None = None,
        coin_overbooked_by: UserID | None = None,
        coin_overbook_reason: str | None = None,
    ) -> None:
        self.id = participant_id
        self.user_id = user_id
        self.tournament_id = tournament_id
        self.created_at = created_at
        self.substitute_player = substitute_player
        self.team_id = team_id
        self.coin_cost_bound = coin_cost_bound
        self.coin_overbooked_at = coin_overbooked_at
        self.coin_overbooked_by = coin_overbooked_by
        self.coin_overbook_reason = coin_overbook_reason

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('tournament_id')
            .add_with_lookup('user_id')
            .build()
        )
