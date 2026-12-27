"""
byceps.services.lan_tournament.dbmodels.match_ruling
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.user.models import UserID


class DbMatchRuling(db.Model):
    """A dispute or a decision of one match.

    The subject is a snapshot without a foreign key, so it outlives a
    participant or team that is removed.
    """

    __tablename__ = 'lan_tournament_match_rulings'
    # Named as in migration 036, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint('id', name='pk_lan_tournament_match_rulings'),
        db.CheckConstraint(
            "kind IN ('dispute', 'defwin', 'random_defwin', "
            "'disqualification')",
            name='ck_lan_tournament_match_rulings_kind',
        ),
        db.CheckConstraint(
            '(resolution IS NULL) = (closed_at IS NULL)'
            ' AND (resolution IS NULL OR resolution IN '
            "('upheld', 'corrected', 'withdrawn', 'superseded'))",
            name='ck_lan_tournament_match_rulings_resolution',
        ),
        db.Index(
            'uq_lan_tournament_match_rulings_open_dispute',
            'match_id',
            unique=True,
            postgresql_where=text("kind = 'dispute' AND closed_at IS NULL"),
        ),
        db.Index(
            'uq_lan_tournament_match_rulings_active_decision',
            'match_id',
            unique=True,
            postgresql_where=text("kind <> 'dispute' AND closed_at IS NULL"),
        ),
        db.Index(
            'ix_lan_tournament_match_rulings_tournament_kind_closed',
            'tournament_id',
            'kind',
            'closed_at',
        ),
    )

    id: Mapped[UUID] = mapped_column(db.Uuid)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_match_rulings_tournament_id',
            ondelete='CASCADE',
        ),
    )
    match_id: Mapped[TournamentMatchID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournament_matches.id',
            name='fk_lan_tournament_match_rulings_match_id',
            ondelete='CASCADE',
        ),
    )
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    reason_code: Mapped[str | None] = mapped_column(db.UnicodeText)
    public_text: Mapped[str | None] = mapped_column(db.UnicodeText)
    internal_note: Mapped[str | None] = mapped_column(db.UnicodeText)
    subject_participant_id: Mapped[TournamentParticipantID | None] = (
        mapped_column(db.Uuid)
    )
    subject_team_id: Mapped[TournamentTeamID | None] = mapped_column(db.Uuid)
    subject_name: Mapped[str] = mapped_column(db.UnicodeText)
    created_at: Mapped[datetime]
    created_by: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_match_rulings_created_by'
        ),
    )
    closed_at: Mapped[datetime | None]
    closed_by: Mapped[UserID | None] = mapped_column(db.Uuid)
    resolution: Mapped[str | None] = mapped_column(db.UnicodeText)
    resolution_text: Mapped[str | None] = mapped_column(db.UnicodeText)

    def __init__(
        self,
        ruling_id: UUID,
        tournament_id: TournamentID,
        match_id: TournamentMatchID,
        kind: str,
        subject_name: str,
        created_at: datetime,
        created_by: UserID,
        *,
        reason_code: str | None = None,
        public_text: str | None = None,
        internal_note: str | None = None,
        subject_participant_id: TournamentParticipantID | None = None,
        subject_team_id: TournamentTeamID | None = None,
        closed_at: datetime | None = None,
        closed_by: UserID | None = None,
        resolution: str | None = None,
        resolution_text: str | None = None,
    ) -> None:
        self.id = ruling_id
        self.tournament_id = tournament_id
        self.match_id = match_id
        self.kind = kind
        self.subject_name = subject_name
        self.created_at = created_at
        self.created_by = created_by
        self.reason_code = reason_code
        self.public_text = public_text
        self.internal_note = internal_note
        self.subject_participant_id = subject_participant_id
        self.subject_team_id = subject_team_id
        self.closed_at = closed_at
        self.closed_by = closed_by
        self.resolution = resolution
        self.resolution_text = resolution_text


class DbTournamentDisqualification(db.Model):
    """The exclusion of one player from one tournament.

    The match ID is a snapshot without a foreign key.
    """

    __tablename__ = 'lan_tournament_disqualifications'
    # Named as in migration 036, because code dispatches on the names.
    __table_args__ = (
        db.PrimaryKeyConstraint(
            'id', name='pk_lan_tournament_disqualifications'
        ),
        db.Index(
            'uq_lan_tournament_disqualifications_active',
            'tournament_id',
            'user_id',
            unique=True,
            postgresql_where=text('lifted_at IS NULL'),
        ),
    )

    id: Mapped[UUID] = mapped_column(db.Uuid)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_disqualifications_tournament_id',
            ondelete='CASCADE',
        ),
    )
    user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_disqualifications_user_id'
        ),
    )
    team_name: Mapped[str | None] = mapped_column(db.UnicodeText)
    match_id: Mapped[TournamentMatchID | None] = mapped_column(db.Uuid)
    public_text: Mapped[str] = mapped_column(db.UnicodeText)
    internal_note: Mapped[str | None] = mapped_column(db.UnicodeText)
    created_at: Mapped[datetime]
    created_by: Mapped[UserID] = mapped_column(db.Uuid)
    lifted_at: Mapped[datetime | None]
    lifted_by: Mapped[UserID | None] = mapped_column(db.Uuid)

    def __init__(
        self,
        disqualification_id: UUID,
        tournament_id: TournamentID,
        user_id: UserID,
        public_text: str,
        created_at: datetime,
        created_by: UserID,
        *,
        team_name: str | None = None,
        match_id: TournamentMatchID | None = None,
        internal_note: str | None = None,
        lifted_at: datetime | None = None,
        lifted_by: UserID | None = None,
    ) -> None:
        self.id = disqualification_id
        self.tournament_id = tournament_id
        self.user_id = user_id
        self.public_text = public_text
        self.created_at = created_at
        self.created_by = created_by
        self.team_name = team_name
        self.match_id = match_id
        self.internal_note = internal_note
        self.lifted_at = lifted_at
        self.lifted_by = lifted_by
