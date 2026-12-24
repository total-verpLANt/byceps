"""
byceps.services.lan_tournament.models.tournament_draft
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.lan_tournament.models.tournament_image import (
    TournamentImageID,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID


TournamentDraftID = NewType('TournamentDraftID', UUID)


class TournamentDraftKind(Enum):
    TOURNAMENT = 'TOURNAMENT'
    TEMPLATE = 'TEMPLATE'


@dataclass(frozen=True, kw_only=True)
class TournamentDraft:
    id: TournamentDraftID
    party_id: PartyID
    kind: TournamentDraftKind
    title: str
    form_values: Mapping[str, str]
    step: int
    image_id: TournamentImageID | None
    version: int
    created_at: datetime
    creator_id: UserID
    updated_at: datetime
    updated_by_id: UserID
