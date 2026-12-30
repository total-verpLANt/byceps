"""
byceps.services.menu_card.dbmodels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.party.models import PartyID

from .models import MenuCardID, MenuItemID, MenuSectionID


class DbMenuCard(db.Model):
    """A menu card of a party."""

    __tablename__ = 'menu_cards'
    __table_args__ = (
        db.UniqueConstraint('party_id', 'slug', name='uq_menu_cards_slug'),
        db.CheckConstraint(
            "theme IN ('blue', 'green', 'red')", name='ck_menu_cards_theme'
        ),
        db.CheckConstraint('revision >= 1', name='ck_menu_cards_revision'),
    )

    id: Mapped[MenuCardID] = mapped_column(db.Uuid, primary_key=True)
    party_id: Mapped[PartyID] = mapped_column(
        db.UnicodeText, db.ForeignKey('parties.id', ondelete='CASCADE')
    )
    slug: Mapped[str] = mapped_column(db.UnicodeText)
    title: Mapped[str] = mapped_column(db.UnicodeText)
    ribbon_text: Mapped[str] = mapped_column(db.UnicodeText)
    theme: Mapped[str] = mapped_column(db.UnicodeText)
    compact_header: Mapped[bool]
    legend_for_extras: Mapped[bool]
    notice: Mapped[str] = mapped_column(db.UnicodeText)
    published: Mapped[bool]
    position: Mapped[int]
    revision: Mapped[int]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]

    def __init__(
        self,
        card_id: MenuCardID,
        party_id: PartyID,
        slug: str,
        title: str,
        ribbon_text: str,
        theme: str,
        compact_header: bool,
        legend_for_extras: bool,
        notice: str,
        published: bool,
        position: int,
        revision: int,
        created_at: datetime,
        updated_at: datetime,
    ) -> None:
        self.id = card_id
        self.party_id = party_id
        self.slug = slug
        self.title = title
        self.ribbon_text = ribbon_text
        self.theme = theme
        self.compact_header = compact_header
        self.legend_for_extras = legend_for_extras
        self.notice = notice
        self.published = published
        self.position = position
        self.revision = revision
        self.created_at = created_at
        self.updated_at = updated_at


class DbMenuSection(db.Model):
    """A section of a menu card."""

    __tablename__ = 'menu_card_sections'
    __table_args__ = (
        db.CheckConstraint(
            "kind IN ('list', 'extras')", name='ck_menu_card_sections_kind'
        ),
    )

    id: Mapped[MenuSectionID] = mapped_column(db.Uuid, primary_key=True)
    card_id: Mapped[MenuCardID] = mapped_column(
        db.Uuid,
        db.ForeignKey('menu_cards.id', ondelete='CASCADE'),
        index=True,
    )
    title: Mapped[str] = mapped_column(db.UnicodeText)
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    icon: Mapped[str | None] = mapped_column(db.UnicodeText)
    size_note: Mapped[str] = mapped_column(db.UnicodeText)
    deposit_note: Mapped[str] = mapped_column(db.UnicodeText)
    has_deposit: Mapped[bool]
    hidden: Mapped[bool]
    position: Mapped[int]

    def __init__(
        self,
        section_id: MenuSectionID,
        card_id: MenuCardID,
        title: str,
        kind: str,
        icon: str | None,
        size_note: str,
        deposit_note: str,
        has_deposit: bool,
        hidden: bool,
        position: int,
    ) -> None:
        self.id = section_id
        self.card_id = card_id
        self.title = title
        self.kind = kind
        self.icon = icon
        self.size_note = size_note
        self.deposit_note = deposit_note
        self.has_deposit = has_deposit
        self.hidden = hidden
        self.position = position


class DbMenuItem(db.Model):
    """An item of a menu card section."""

    __tablename__ = 'menu_card_items'
    __table_args__ = (
        db.CheckConstraint(
            'price >= 0 AND price < 1000', name='ck_menu_card_items_price'
        ),
    )

    id: Mapped[MenuItemID] = mapped_column(db.Uuid, primary_key=True)
    section_id: Mapped[MenuSectionID] = mapped_column(
        db.Uuid,
        db.ForeignKey('menu_card_sections.id', ondelete='CASCADE'),
        index=True,
    )
    name: Mapped[str] = mapped_column(db.UnicodeText)
    description: Mapped[str] = mapped_column(db.UnicodeText)
    price: Mapped[Decimal] = mapped_column(db.Numeric(5, 2))
    remark: Mapped[str] = mapped_column(db.UnicodeText)
    is_virgin: Mapped[bool]
    is_vegan: Mapped[bool]
    has_deposit: Mapped[bool]
    codes: Mapped[list[int]] = mapped_column(db.JSONB)
    hidden: Mapped[bool]
    sold_out_at: Mapped[datetime | None]
    position: Mapped[int]

    def __init__(
        self,
        item_id: MenuItemID,
        section_id: MenuSectionID,
        name: str,
        description: str,
        price: Decimal,
        remark: str,
        is_virgin: bool,
        is_vegan: bool,
        has_deposit: bool,
        codes: list[int],
        hidden: bool,
        sold_out_at: datetime | None,
        position: int,
    ) -> None:
        self.id = item_id
        self.section_id = section_id
        self.name = name
        self.description = description
        self.price = price
        self.remark = remark
        self.is_virgin = is_virgin
        self.is_vegan = is_vegan
        self.has_deposit = has_deposit
        self.codes = codes
        self.hidden = hidden
        self.sold_out_at = sold_out_at
        self.position = position


class DbMenuCode(db.Model):
    """A legend entry for an additive or allergen code of a menu card."""

    __tablename__ = 'menu_card_codes'
    __table_args__ = (
        db.CheckConstraint(
            'code BETWEEN 1 AND 99', name='ck_menu_card_codes_code'
        ),
    )

    card_id: Mapped[MenuCardID] = mapped_column(
        db.Uuid,
        db.ForeignKey('menu_cards.id', ondelete='CASCADE'),
        primary_key=True,
    )
    code: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    text: Mapped[str] = mapped_column(db.UnicodeText)

    def __init__(self, card_id: MenuCardID, code: int, text: str) -> None:
        self.card_id = card_id
        self.code = code
        self.text = text
