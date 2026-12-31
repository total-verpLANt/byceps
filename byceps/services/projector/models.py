"""
byceps.services.projector.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.party.models import PartyID


ProjectorShowID = NewType('ProjectorShowID', UUID)


class Orientation(Enum):
    landscape = 'landscape'
    portrait = 'portrait'


class ScreenKind(Enum):
    tournament = 'tournament'
    menu = 'menu'
    show = 'show'


@dataclass(frozen=True, kw_only=True)
class ScreenSource:
    key: str
    title: str
    kind: ScreenKind
    orientation: Orientation
    path: str  # on the public site
    announcements_only: bool = False


@dataclass(frozen=True, kw_only=True)
class ProjectorShowItem:
    source_key: str
    seconds: int


@dataclass(frozen=True, kw_only=True)
class ProjectorShow:
    id: ProjectorShowID
    party_id: PartyID
    slug: str
    name: str
    orientation: Orientation
    announcements_only: bool
    revision: int
    items: tuple[ProjectorShowItem, ...]


@dataclass(frozen=True, kw_only=True)
class PlayableShowItem:
    source: ScreenSource
    seconds: int
