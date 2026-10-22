"""
byceps.services.lan_tournament.dbmodels.substitution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.substitution import SubstitutionID
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder


class DbTournamentSubstitution(db.Model):
    """A member of a LAN tournament team swapped for a substitute."""

    __tablename__ = 'lan_tournament_substitutions'
    # Named as in migration 029, because code dispatches on the names.
    __table_args__ = (
        db.CheckConstraint(
            "status IN ('requested', 'accepted', 'declined', 'rejected',"
            " 'active', 'returned', 'cancelled')",
            name='ck_lan_tournament_substitutions_status',
        ),
        db.CheckConstraint(
            "source IN ('request', 'admin_direct')",
            name='ck_lan_tournament_substitutions_source',
        ),
        db.Index(
            'uq_lan_tournament_substitutions_open_slot',
            'outgoing_participant_id',
            unique=True,
            postgresql_where=text(
                "status IN ('requested', 'accepted', 'active')"
            ),
        ),
        db.Index(
            'ix_lan_tournament_substitutions_tournament_id', 'tournament_id'
        ),
        db.Index('ix_lan_tournament_substitutions_team_id', 'team_id'),
        db.Index(
            'ix_lan_tournament_substitutions_candidate_user_id',
            'candidate_user_id',
        ),
    )

    id: Mapped[SubstitutionID] = mapped_column(db.Uuid, primary_key=True)
    tournament_id: Mapped[TournamentID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'lan_tournaments.id',
            name='fk_lan_tournament_substitutions_tournament_id',
        ),
    )
    team_id: Mapped[TournamentTeamID] = mapped_column(db.Uuid)
    outgoing_participant_id: Mapped[TournamentParticipantID] = mapped_column(
        db.Uuid
    )
    outgoing_user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id',
            name='fk_lan_tournament_substitutions_outgoing_user_id',
        ),
    )
    outgoing_was_captain: Mapped[bool] = mapped_column(
        default=False, server_default=db.false()
    )
    candidate_user_id: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id',
            name='fk_lan_tournament_substitutions_candidate_user_id',
        ),
    )
    candidate_previous_team_id: Mapped[TournamentTeamID | None] = mapped_column(
        db.Uuid, default=None
    )
    substitute_participant_id: Mapped[TournamentParticipantID | None] = (
        mapped_column(db.Uuid, default=None)
    )
    status: Mapped[str] = mapped_column(db.UnicodeText)
    source: Mapped[str] = mapped_column(db.UnicodeText)
    note: Mapped[str | None] = mapped_column(db.UnicodeText, default=None)
    requested_by: Mapped[UserID] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_substitutions_requested_by'
        ),
    )
    requested_at: Mapped[datetime] = mapped_column(db.DateTime(timezone=True))
    candidate_responded_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    decline_reason: Mapped[str | None] = mapped_column(
        db.UnicodeText, default=None
    )
    reviewed_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_substitutions_reviewed_by'
        ),
        default=None,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    review_reason: Mapped[str | None] = mapped_column(
        db.UnicodeText, default=None
    )
    returned_by: Mapped[UserID | None] = mapped_column(
        db.Uuid,
        db.ForeignKey(
            'users.id', name='fk_lan_tournament_substitutions_returned_by'
        ),
        default=None,
    )
    returned_at: Mapped[datetime | None] = mapped_column(
        db.DateTime(timezone=True), default=None
    )
    return_reason: Mapped[str | None] = mapped_column(
        db.UnicodeText, default=None
    )

    def __init__(
        self,
        substitution_id: SubstitutionID,
        tournament_id: TournamentID,
        team_id: TournamentTeamID,
        outgoing_participant_id: TournamentParticipantID,
        outgoing_user_id: UserID,
        outgoing_was_captain: bool,
        candidate_user_id: UserID,
        candidate_previous_team_id: TournamentTeamID | None,
        status: str,
        source: str,
        note: str | None,
        requested_by: UserID,
        requested_at: datetime,
    ) -> None:
        self.id = substitution_id
        self.tournament_id = tournament_id
        self.team_id = team_id
        self.outgoing_participant_id = outgoing_participant_id
        self.outgoing_user_id = outgoing_user_id
        self.outgoing_was_captain = outgoing_was_captain
        self.candidate_user_id = candidate_user_id
        self.candidate_previous_team_id = candidate_previous_team_id
        self.status = status
        self.source = source
        self.note = note
        self.requested_by = requested_by
        self.requested_at = requested_at

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('tournament_id')
            .add_with_lookup('outgoing_user_id')
            .add_with_lookup('candidate_user_id')
            .add_with_lookup('status')
            .build()
        )
