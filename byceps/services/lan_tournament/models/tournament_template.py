"""
byceps.services.lan_tournament.models.tournament_template
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import NewType
from uuid import UUID

from byceps.services.brand.models import BrandID
from byceps.services.lan_tournament.models.tournament_image import (
    TournamentImageID,
)
from byceps.services.user.models import UserID


TournamentTemplateID = NewType('TournamentTemplateID', UUID)


@dataclass(frozen=True, kw_only=True)
class TournamentTemplate:
    id: TournamentTemplateID
    brand_id: BrandID
    name: str
    form_values: Mapping[str, str]
    image_id: TournamentImageID | None
    created_at: datetime
    creator_id: UserID
