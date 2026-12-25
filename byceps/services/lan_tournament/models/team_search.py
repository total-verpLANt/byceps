"""
byceps.services.lan_tournament.models.team_search
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.user.models import UserID

from .tournament import TournamentID
from .tournament_team import TournamentTeamID


TeamSearchPostID = NewType('TeamSearchPostID', UUID)

TeamInvitationID = NewType('TeamInvitationID', UUID)


class TeamInvitationStatus(Enum):
    OPEN = 'open'
    ACCEPTED = 'accepted'
    DECLINED = 'declined'
    WITHDRAWN = 'withdrawn'
    EXPIRED = 'expired'


@dataclass(frozen=True, kw_only=True)
class TeamSearchPost:
    """A player who looks for a team, or a team that looks for players.

    Exactly one of `user_id` and `team_id` is set.
    """

    id: TeamSearchPostID
    tournament_id: TournamentID
    user_id: UserID | None
    team_id: TournamentTeamID | None
    note: str
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class TeamInvitation:
    id: TeamInvitationID
    tournament_id: TournamentID
    team_id: TournamentTeamID
    user_id: UserID
    invited_by: UserID
    status: TeamInvitationStatus
    created_at: datetime
    closed_at: datetime | None = None
