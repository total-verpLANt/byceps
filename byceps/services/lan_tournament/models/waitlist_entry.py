"""
byceps.services.lan_tournament.models.waitlist_entry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.user.models import UserID

from .tournament import TournamentID
from .tournament_team import TournamentTeamID


WaitlistEntryID = NewType('WaitlistEntryID', UUID)


class WaitlistCloseReason(Enum):
    PROMOTED = 'promoted'
    LEFT = 'left'
    REMOVED = 'removed'
    JOINED = 'joined'
    EXPIRED = 'expired'


@dataclass(frozen=True, kw_only=True)
class WaitlistEntry:
    id: WaitlistEntryID
    tournament_id: TournamentID
    user_id: UserID
    created_at: datetime
    closed_at: datetime | None = None
    close_reason: WaitlistCloseReason | None = None
    closed_by: UserID | None = None
    last_skip_reason: str | None = None
    last_skipped_at: datetime | None = None
    prioritized_at: datetime | None = None
    prioritized_by: UserID | None = None
    team_id: TournamentTeamID | None = None
