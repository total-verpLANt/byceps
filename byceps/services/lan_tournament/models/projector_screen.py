"""
byceps.services.lan_tournament.models.projector_screen
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .tournament import TournamentID


ProjectorScreenID = NewType('ProjectorScreenID', UUID)


class ScreenMode(Enum):
    SHOW = 'show'
    MATCHES = 'matches'
    BRACKET = 'bracket'


class ScreenView(Enum):
    """A view of the rotating show, listed in the order of the show."""

    NOW = 'now'
    RESULTS = 'results'
    STARTS = 'starts'
    WINNERS = 'winners'
    STANDINGS = 'standings'


MIN_SECONDS = 5
MAX_SECONDS = 120
DEFAULT_SECONDS = 15
MAX_NAME_LENGTH = 40
MAX_SCREENS_PER_PARTY = 20


@dataclass(frozen=True, kw_only=True)
class ScreenSettings:
    mode: ScreenMode = ScreenMode.SHOW
    tournament_ids: tuple[TournamentID, ...] | None = None  # None: all
    views: tuple[ScreenView, ...] = tuple(ScreenView)
    seconds_per_view: int = DEFAULT_SECONDS
    bracket_tournament_id: TournamentID | None = None


@dataclass(frozen=True, kw_only=True)
class ProjectorScreen:
    id: ProjectorScreenID
    party_id: PartyID
    slug: str
    name: str
    settings: ScreenSettings
    revision: int
    created_at: datetime
    updated_at: datetime
    updated_by: UserID
