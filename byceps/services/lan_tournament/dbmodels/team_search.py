"""
byceps.services.lan_tournament.dbmodels.team_search
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationID,
    TeamSearchPostID,
)
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder


class DbTeamSearchPost(db.Model):
    """A player or a team listed in the team search of a tournament."""

    __tablename__ = 'lan_tournament_team_search_posts'
    # Named as in migration 034, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint(
            'id', name='pk_lan_tournament_team_search_posts'
        ),
        db.CheckConstraint(
            '(user_id IS NULL) <> (team_id IS NULL)',
            name='ck_lan_tournament_team_search_posts_one_subject',
        ),
        db.Index(
            'uq_lan_tournament_team_search_posts_user',
            'tournament_id',
            'user_id',
            unique=True,
            postgresql_where=text('user_id IS NOT NULL'),
        ),
        db.Index(
            'uq_lan_tournament_team_search_posts_team',
            'team_id',
            unique=True,
            postgresql_where=text('team_id IS NOT NULL'),
        ),
    )

    id: Mapped[TeamSearchPostID] = mapped_column(db.Uuid)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_team_search_posts_tournament_id',
            ondelete='CASCADE',
        ),
    )
    user_id: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_team_search_posts_user_id'
        ),
    )
    team_id: Mapped[TournamentTeamID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_teams.id',
            name='fk_lan_tournament_team_search_posts_team_id',
            ondelete='CASCADE',
        ),
    )
    note: Mapped[str] = mapped_column(db.UnicodeText)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))

    def __init__(
        self,
        post_id: TeamSearchPostID,
        tournament_id: TournamentID,
        note: str,
        created_at: datetime,
        *,
        user_id: UserID | None = None,
        team_id: TournamentTeamID | None = None,
    ) -> None:
        self.id = post_id
        self.tournament_id = tournament_id
        self.note = note
        self.created_at = created_at
        self.user_id = user_id
        self.team_id = team_id

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('tournament_id')
            .add_with_lookup('user_id')
            .add_with_lookup('team_id')
            .build()
        )


class DbTeamInvitation(db.Model):
    """An invitation of a player into a team."""

    __tablename__ = 'lan_tournament_team_invitations'
    # Named as in migration 034, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint(
            'id', name='pk_lan_tournament_team_invitations'
        ),
        db.CheckConstraint(
            "status IN ('open', 'accepted', 'declined', 'withdrawn',"
            " 'expired')",
            name='ck_lan_tournament_team_invitations_status',
        ),
        db.CheckConstraint(
            "(status = 'open') = (closed_at IS NULL)",
            name='ck_lan_tournament_team_invitations_closed_pair',
        ),
        db.Index(
            'uq_lan_tournament_team_invitations_open_or_declined',
            'team_id',
            'user_id',
            unique=True,
            postgresql_where=text("status IN ('open', 'declined')"),
        ),
        db.Index(
            'ix_lan_tournament_team_invitations_open_user',
            'user_id',
            postgresql_where=text("status = 'open'"),
        ),
    )

    id: Mapped[TeamInvitationID] = mapped_column(db.Uuid)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_team_invitations_tournament_id',
            ondelete='CASCADE',
        ),
    )
    team_id: Mapped[TournamentTeamID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_teams.id',
            name='fk_lan_tournament_team_invitations_team_id',
            ondelete='CASCADE',
        ),
    )
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_team_invitations_user_id'
        ),
    )
    invited_by: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_team_invitations_invited_by'
        ),
    )
    status: Mapped[str] = mapped_column(db.UnicodeText)
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )

    def __init__(
        self,
        invitation_id: TeamInvitationID,
        tournament_id: TournamentID,
        team_id: TournamentTeamID,
        user_id: UserID,
        invited_by: UserID,
        status: str,
        created_at: datetime,
    ) -> None:
        self.id = invitation_id
        self.tournament_id = tournament_id
        self.team_id = team_id
        self.user_id = user_id
        self.invited_by = invited_by
        self.status = status
        self.created_at = created_at

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('team_id')
            .add_with_lookup('user_id')
            .add_with_lookup('status')
            .build()
        )
