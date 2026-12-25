"""
byceps.services.lan_tournament.dbmodels.waitlist_entry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistEntryID,
)
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder


class DbTournamentWaitlistEntry(db.Model):
    """A user or a team queued for a free slot in a LAN tournament."""

    __tablename__ = 'lan_tournament_waitlist_entries'
    # Named as in migrations 028 and 034, because code dispatches on the names.
    __table_args__ = (
        db.CheckConstraint(
            "close_reason IN ('promoted', 'left', 'removed', 'joined',"
            " 'expired')",
            name='ck_lan_tournament_waitlist_entries_close_reason',
        ),
        db.CheckConstraint(
            '(prioritized_at IS NULL) = (prioritized_by IS NULL)',
            name='ck_lan_tournament_waitlist_entries_prioritized_pair',
        ),
        db.CheckConstraint(
            '(closed_at IS NULL) = (close_reason IS NULL)',
            name='ck_lan_tournament_waitlist_entries_closed_pair',
        ),
        db.CheckConstraint(
            '(last_skip_reason IS NULL) = (last_skipped_at IS NULL)',
            name='ck_lan_tournament_waitlist_entries_skip_pair',
        ),
        db.Index(
            'uq_lan_tournament_waitlist_entries_open_user',
            'tournament_id',
            'user_id',
            unique=True,
            postgresql_where=text('closed_at IS NULL AND team_id IS NULL'),
        ),
        db.Index(
            'uq_lan_tournament_waitlist_entries_open_team',
            'team_id',
            unique=True,
            postgresql_where=text('closed_at IS NULL AND team_id IS NOT NULL'),
        ),
        db.Index(
            'ix_lan_tournament_waitlist_entries_open',
            'tournament_id',
            'created_at',
            'id',
            postgresql_where=text('closed_at IS NULL'),
        ),
    )

    id: Mapped[WaitlistEntryID] = mapped_column(db.Uuid, primary_key=True)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_waitlist_entries_tournament_id',
        ),
    )
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_waitlist_entries_user_id'
        ),
    )
    created_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    close_reason: Mapped[str | None] = mapped_column(
        db.UnicodeText, default=None
    )
    closed_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_waitlist_entries_closed_by'
        ),
        default=None,
    )
    prioritized_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    prioritized_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id',
            name='fk_lan_tournament_waitlist_entries_prioritized_by',
        ),
        default=None,
    )
    last_skip_reason: Mapped[str | None] = mapped_column(
        db.UnicodeText, default=None
    )
    last_skipped_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    team_id: Mapped[TournamentTeamID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_teams.id',
            name='fk_lan_tournament_waitlist_entries_team_id',
            ondelete='CASCADE',
        ),
        default=None,
    )

    def __init__(
        self,
        entry_id: WaitlistEntryID,
        tournament_id: TournamentID,
        user_id: UserID,
        created_at: datetime,
        *,
        team_id: TournamentTeamID | None = None,
    ) -> None:
        self.id = entry_id
        self.tournament_id = tournament_id
        self.user_id = user_id
        self.created_at = created_at
        self.team_id = team_id

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('tournament_id')
            .add_with_lookup('user_id')
            .add_with_lookup('closed_at')
            .build()
        )
