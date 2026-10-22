"""
byceps.services.lan_tournament.models.substitution
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.user.models import UserID

from .tournament import TournamentID
from .tournament_participant import TournamentParticipantID
from .tournament_team import TournamentTeamID


SubstitutionID = NewType('SubstitutionID', UUID)


class SubstitutionStatus(Enum):
    REQUESTED = 'requested'  # awaiting the candidate
    ACCEPTED = 'accepted'  # awaiting review
    DECLINED = 'declined'
    REJECTED = 'rejected'
    ACTIVE = 'active'
    RETURNED = 'returned'
    CANCELLED = 'cancelled'


class SubstitutionSource(Enum):
    REQUEST = 'request'
    ADMIN_DIRECT = 'admin_direct'


@dataclass(frozen=True, kw_only=True)
class Substitution:
    id: SubstitutionID
    tournament_id: TournamentID
    team_id: TournamentTeamID
    outgoing_participant_id: TournamentParticipantID
    outgoing_user_id: UserID
    outgoing_was_captain: bool
    candidate_user_id: UserID
    candidate_previous_team_id: TournamentTeamID | None = None
    substitute_participant_id: TournamentParticipantID | None = None
    status: SubstitutionStatus
    source: SubstitutionSource
    note: str | None = None
    requested_by: UserID
    requested_at: datetime
    candidate_responded_at: datetime | None = None
    decline_reason: str | None = None
    reviewed_by: UserID | None = None
    reviewed_at: datetime | None = None
    review_reason: str | None = None
    returned_by: UserID | None = None
    returned_at: datetime | None = None
    return_reason: str | None = None
