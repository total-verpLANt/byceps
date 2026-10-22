"""
byceps.services.lan_tournament.models.coin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from typing import NewType
from uuid import UUID

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .tournament import TournamentID
from .tournament_participant import TournamentParticipantID


CoinAdjustmentID = NewType('CoinAdjustmentID', UUID)


@dataclass(frozen=True, kw_only=True)
class PartyCoinSettings:
    """The coin budget rules of one party; no row means coins are off."""

    party_id: PartyID
    enabled: bool
    default_coins: int
    revision: int
    updated_at: datetime
    updated_by: UserID | None = None


@dataclass(frozen=True, kw_only=True)
class CoinAccount:
    """The adjustment an orga granted to one user for one party."""

    party_id: PartyID
    user_id: UserID
    adjustment: int


@dataclass(frozen=True, kw_only=True)
class CoinAdjustment:
    """One change of a coin account, as kept in the history."""

    id: CoinAdjustmentID
    party_id: PartyID
    user_id: UserID
    delta: int
    reason: str
    initiator_id: UserID
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class CoinBinding:
    """The coins one participation holds."""

    tournament_id: TournamentID
    tournament_name: str
    cost: int
    participant_id: TournamentParticipantID


@dataclass(frozen=True, kw_only=True)
class CoinBalance:
    """What a user owns, holds and has left; derived, never stored."""

    user_id: UserID
    total: int
    bound: int
    free: int
    bindings: tuple[CoinBinding, ...] = ()
