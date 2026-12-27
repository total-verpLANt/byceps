"""
byceps.services.lan_tournament.models.match_ruling
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.user.models import UserID

from .tournament import TournamentID
from .tournament_match import TournamentMatchID
from .tournament_participant import TournamentParticipantID
from .tournament_team import TournamentTeamID


MatchRulingID = NewType('MatchRulingID', UUID)
TournamentDisqualificationID = NewType('TournamentDisqualificationID', UUID)


class RulingKind(Enum):
    DISPUTE = 'dispute'
    DEFWIN = 'defwin'
    RANDOM_DEFWIN = 'random_defwin'
    DISQUALIFICATION = 'disqualification'


class RulingReason(Enum):
    OTHER_TOURNAMENT = 'other_tournament'
    NOT_READY = 'not_ready'
    GAVE_UP = 'gave_up'
    OTHER = 'other'


class DisputeResolution(Enum):
    """How a dispute or a decision was closed."""

    UPHELD = 'upheld'
    CORRECTED = 'corrected'
    WITHDRAWN = 'withdrawn'
    SUPERSEDED = 'superseded'


@dataclass(frozen=True, kw_only=True)
class NewRuling:
    """A dispute or decision that is not stored yet.

    The subject is the winner, the disqualified side or the disputing side.
    """

    tournament_id: TournamentID
    match_id: TournamentMatchID
    kind: RulingKind
    subject_name: str
    created_by: UserID
    reason_code: RulingReason | None = None
    public_text: str | None = None
    internal_note: str | None = None
    subject_participant_id: TournamentParticipantID | None = None
    subject_team_id: TournamentTeamID | None = None


@dataclass(frozen=True, kw_only=True)
class MatchRuling:
    """A dispute or decision, including the orga-only internal note."""

    id: MatchRulingID
    tournament_id: TournamentID
    match_id: TournamentMatchID
    kind: RulingKind
    subject_name: str
    created_at: datetime
    created_by: UserID
    reason_code: RulingReason | None = None
    public_text: str | None = None
    internal_note: str | None = None
    subject_participant_id: TournamentParticipantID | None = None
    subject_team_id: TournamentTeamID | None = None
    closed_at: datetime | None = None
    closed_by: UserID | None = None
    resolution: DisputeResolution | None = None
    resolution_text: str | None = None

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


@dataclass(frozen=True, kw_only=True)
class PublicRuling:
    """What every visitor may know about a dispute or decision."""

    match_id: TournamentMatchID
    kind: RulingKind
    subject_name: str
    created_at: datetime
    created_by: UserID
    reason_code: RulingReason | None = None
    public_text: str | None = None
    subject_participant_id: TournamentParticipantID | None = None
    subject_team_id: TournamentTeamID | None = None
    closed_at: datetime | None = None
    resolution: DisputeResolution | None = None
    resolution_text: str | None = None

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


@dataclass(frozen=True, kw_only=True)
class PublicMatchRulings:
    """The active decision and the newest dispute of one match."""

    decision: PublicRuling | None = None
    dispute: PublicRuling | None = None


@dataclass(frozen=True, kw_only=True)
class TournamentDisqualification:
    """The exclusion of one user from one tournament."""

    id: TournamentDisqualificationID
    tournament_id: TournamentID
    user_id: UserID
    public_text: str
    created_at: datetime
    created_by: UserID
    team_name: str | None = None
    match_id: TournamentMatchID | None = None
    internal_note: str | None = None
    lifted_at: datetime | None = None
    lifted_by: UserID | None = None

    @property
    def is_active(self) -> bool:
        return self.lifted_at is None
