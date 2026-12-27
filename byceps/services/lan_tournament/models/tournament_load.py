"""
byceps.services.lan_tournament.models.tournament_load
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime

from byceps.services.user.models import UserID


@dataclass(frozen=True, kw_only=True)
class PlayerLoad:
    """How many tournaments of a party one player is in."""

    user_id: UserID
    screen_name: str | None
    registered: int
    active: int
    finished: int
    open_matches: int
    active_tournament_names: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class PartyLoadThresholds:
    """A party's override of the active tournaments that are flagged."""

    yellow_count: int
    red_count: int
    revision: int
    updated_at: datetime
    updated_by: UserID
