"""
byceps.services.menu_card.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import NewType
from uuid import UUID

from byceps.services.party.models import PartyID


MenuCardID = NewType('MenuCardID', UUID)
MenuSectionID = NewType('MenuSectionID', UUID)
MenuItemID = NewType('MenuItemID', UUID)


class MenuCardTheme(Enum):
    blue = 'blue'
    green = 'green'
    red = 'red'


class MenuSectionKind(Enum):
    list = 'list'
    extras = 'extras'


class MenuSectionIcon(Enum):
    cocktail = 'cocktail'
    shot = 'shot'
    softdrink = 'softdrink'


@dataclass(frozen=True, kw_only=True)
class MenuItem:
    id: MenuItemID
    name: str
    description: str
    price: Decimal
    remark: str
    is_virgin: bool
    is_vegan: bool
    has_deposit: bool
    codes: tuple[int, ...]
    hidden: bool
    sold_out_at: datetime | None


@dataclass(frozen=True, kw_only=True)
class MenuSection:
    id: MenuSectionID
    title: str
    kind: MenuSectionKind
    icon: MenuSectionIcon | None
    size_note: str
    deposit_note: str
    has_deposit: bool
    hidden: bool
    items: tuple[MenuItem, ...]


@dataclass(frozen=True, kw_only=True)
class MenuCode:
    code: int
    text: str


@dataclass(frozen=True, kw_only=True)
class MenuCard:
    id: MenuCardID
    party_id: PartyID
    slug: str
    title: str
    ribbon_text: str
    theme: MenuCardTheme
    compact_header: bool
    legend_for_extras: bool  # also if only extras carry an owl
    notice: str
    published: bool
    revision: int
    created_at: datetime
    updated_at: datetime
    codes: tuple[MenuCode, ...]
    sections: tuple[MenuSection, ...]
