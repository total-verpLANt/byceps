"""
byceps.services.lan_tournament.dbmodels.scheduled_action
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledActionID,
)
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.util.instances import ReprBuilder


class DbScheduledAction(db.Model):
    """An automatic action of a tournament."""

    __tablename__ = 'lan_tournament_scheduled_actions'
    # Named as in migration 032, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint(
            'id', name='pk_lan_tournament_scheduled_actions'
        ),
        db.CheckConstraint(
            "kind IN ('OPEN_REGISTRATION', 'CLOSE_REGISTRATION', "
            "'REMIND_CHECKIN', 'CLOSE_CHECKIN', 'REMIND_START')",
            name='ck_lan_tournament_scheduled_actions_kind',
        ),
        db.CheckConstraint(
            '(done_at IS NULL) = (outcome IS NULL)',
            name='ck_lan_tournament_scheduled_actions_done',
        ),
        db.Index(
            'uq_lan_tournament_scheduled_actions_open',
            'tournament_id',
            'kind',
            unique=True,
            postgresql_where=text('done_at IS NULL'),
        ),
    )

    id: Mapped[ScheduledActionID] = mapped_column(db.Uuid)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_scheduled_actions_tournament_id',
            ondelete='CASCADE',
        ),
    )
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    due_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    done_at: Mapped[datetime | None] = mapped_column(db.DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(db.UnicodeText)

    def __init__(
        self,
        action_id: ScheduledActionID,
        tournament_id: TournamentID,
        kind: str,
        due_at: datetime,
    ) -> None:
        self.id = action_id
        self.tournament_id = tournament_id
        self.kind = kind
        self.due_at = due_at

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('tournament_id')
            .add_with_lookup('kind')
            .build()
        )
