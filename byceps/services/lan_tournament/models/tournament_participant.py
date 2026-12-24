from dataclasses import dataclass
from datetime import datetime
from typing import NewType
from uuid import UUID

from byceps.services.user.models import UserID

from .tournament_team import TournamentTeamID
from .tournament import TournamentID

TournamentParticipantID = NewType('TournamentParticipantID', UUID)


@dataclass(frozen=True, kw_only=True)
class TournamentParticipant:
    id: TournamentParticipantID
    user_id: UserID
    tournament_id: TournamentID
    substitute_player: bool
    team_id: TournamentTeamID | None
    created_at: datetime
    removed_at: datetime | None = None
    coin_cost_bound: int = 0
    coin_overbooked_at: datetime | None = None
    coin_overbooked_by: UserID | None = None
    coin_overbook_reason: str | None = None
    checked_in_at: datetime | None = None
    checked_in_by: UserID | None = None
