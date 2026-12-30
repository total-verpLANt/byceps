"""
byceps.services.menu_card.menu_card_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Functions flush only; the caller commits.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal

from sqlalchemy import delete, select, update

from byceps.database import db
from byceps.services.party.models import PartyID

from .dbmodels import DbMenuCard, DbMenuCode, DbMenuItem, DbMenuSection
from .models import (
    MenuCard,
    MenuCardID,
    MenuCardTheme,
    MenuCode,
    MenuItem,
    MenuItemID,
    MenuSection,
    MenuSectionIcon,
    MenuSectionID,
    MenuSectionKind,
)


def find_card(card_id: MenuCardID) -> MenuCard | None:
    """Return the card, or `None` if not found."""
    return _find_one(select(DbMenuCard).filter_by(id=card_id))


def find_card_by_slug(party_id: PartyID, slug: str) -> MenuCard | None:
    """Return the party's card with that slug, or `None` if not found."""
    return _find_one(select(DbMenuCard).filter_by(party_id=party_id, slug=slug))


def get_cards_for_party(
    party_id: PartyID, *, published_only: bool = False
) -> list[MenuCard]:
    """Return the party's cards in their order."""
    stmt = (
        select(DbMenuCard)
        .filter_by(party_id=party_id)
        .order_by(DbMenuCard.position, DbMenuCard.id)
    )
    if published_only:
        stmt = stmt.filter_by(published=True)

    return _to_cards(db.session.scalars(stmt).all())


def get_party_ids_with_cards(party_ids: Iterable[PartyID]) -> set[PartyID]:
    """Return those of the parties that have at least one card."""
    stmt = (
        select(DbMenuCard.party_id)
        .filter(DbMenuCard.party_id.in_(list(party_ids)))
        .distinct()
    )

    return set(db.session.scalars(stmt))


def find_card_id_for_section(section_id: MenuSectionID) -> MenuCardID | None:
    """Return the ID of the card the section belongs to."""
    return db.session.scalar(
        select(DbMenuSection.card_id).filter_by(id=section_id)
    )


def find_card_id_for_item(item_id: MenuItemID) -> MenuCardID | None:
    """Return the ID of the card the item belongs to."""
    return db.session.scalar(
        select(DbMenuSection.card_id)
        .join(DbMenuItem, DbMenuItem.section_id == DbMenuSection.id)
        .filter(DbMenuItem.id == item_id)
    )


def lock_card(card_id: MenuCardID) -> MenuCard | None:
    """Lock the card, then its sections and items, and return it."""
    return _find_one(select(DbMenuCard).filter_by(id=card_id), lock=True)


def add_card(card: MenuCard) -> None:
    """Add a card, including its codes, sections and items, at the end."""
    db.session.add(
        DbMenuCard(
            card.id,
            card.party_id,
            card.slug,
            card.title,
            card.ribbon_text,
            card.theme.value,
            card.compact_header,
            card.legend_for_extras,
            card.notice,
            card.published,
            _next_position(DbMenuCard.position, party_id=card.party_id),
            card.revision,
            card.created_at,
            card.updated_at,
        )
    )
    db.session.flush()

    _add_codes(card.id, card.codes)
    for position, section in enumerate(card.sections):
        _add_section(card.id, section, position)


def update_card(
    card_id: MenuCardID,
    *,
    slug: str,
    title: str,
    ribbon_text: str,
    theme: MenuCardTheme,
    compact_header: bool,
    legend_for_extras: bool,
    notice: str,
    published: bool,
) -> None:
    """Update the card's own fields."""
    db.session.execute(
        update(DbMenuCard)
        .filter_by(id=card_id)
        .values(
            slug=slug,
            title=title,
            ribbon_text=ribbon_text,
            theme=theme.value,
            compact_header=compact_header,
            legend_for_extras=legend_for_extras,
            notice=notice,
            published=published,
        )
    )


def touch_card(card_id: MenuCardID, now: datetime) -> None:
    """Increase the card's revision and set its update time."""
    db.session.execute(
        update(DbMenuCard)
        .filter_by(id=card_id)
        .values(revision=DbMenuCard.revision + 1, updated_at=now)
    )


def delete_card(card_id: MenuCardID) -> None:
    """Delete the card and everything that belongs to it."""
    db.session.execute(delete(DbMenuCard).filter_by(id=card_id))


def replace_codes(card_id: MenuCardID, codes: Sequence[MenuCode]) -> None:
    """Replace the card's code legend."""
    db.session.execute(delete(DbMenuCode).filter_by(card_id=card_id))
    _add_codes(card_id, codes)


def add_section(card_id: MenuCardID, section: MenuSection) -> None:
    """Add a section, including its items, at the end of the card."""
    position = _next_position(DbMenuSection.position, card_id=card_id)
    _add_section(card_id, section, position)


def update_section(
    section_id: MenuSectionID,
    *,
    title: str,
    kind: MenuSectionKind,
    icon: MenuSectionIcon | None,
    size_note: str,
    deposit_note: str,
    has_deposit: bool,
    hidden: bool,
) -> None:
    """Update the section's own fields."""
    db.session.execute(
        update(DbMenuSection)
        .filter_by(id=section_id)
        .values(
            title=title,
            kind=kind.value,
            icon=icon.value if icon else None,
            size_note=size_note,
            deposit_note=deposit_note,
            has_deposit=has_deposit,
            hidden=hidden,
        )
    )


def delete_section(section_id: MenuSectionID) -> None:
    """Delete the section and its items."""
    db.session.execute(delete(DbMenuSection).filter_by(id=section_id))


def reorder_sections(
    card_id: MenuCardID, section_ids: Sequence[MenuSectionID]
) -> None:
    """Position the card's sections in the given order."""
    for position, section_id in enumerate(section_ids):
        db.session.execute(
            update(DbMenuSection)
            .filter_by(id=section_id, card_id=card_id)
            .values(position=position)
        )


def add_item(section_id: MenuSectionID, item: MenuItem) -> None:
    """Add an item at the end of the section."""
    position = _next_position(DbMenuItem.position, section_id=section_id)
    db.session.add(_to_db_item(section_id, item, position))
    db.session.flush()


def update_item(
    item_id: MenuItemID,
    *,
    name: str,
    description: str,
    price: Decimal,
    remark: str,
    is_virgin: bool,
    is_vegan: bool,
    has_deposit: bool,
    codes: Sequence[int],
    hidden: bool,
) -> None:
    """Update the item, except for its sold-out state."""
    db.session.execute(
        update(DbMenuItem)
        .filter_by(id=item_id)
        .values(
            name=name,
            description=description,
            price=price,
            remark=remark,
            is_virgin=is_virgin,
            is_vegan=is_vegan,
            has_deposit=has_deposit,
            codes=list(codes),
            hidden=hidden,
        )
    )


def set_sold_out_at(item_id: MenuItemID, at: datetime | None) -> None:
    """Mark the item as sold out since `at`, or as available with `None`."""
    db.session.execute(
        update(DbMenuItem).filter_by(id=item_id).values(sold_out_at=at)
    )


def delete_item(item_id: MenuItemID) -> None:
    """Delete the item."""
    db.session.execute(delete(DbMenuItem).filter_by(id=item_id))


def reorder_items(
    section_id: MenuSectionID, item_ids: Sequence[MenuItemID]
) -> None:
    """Position the section's items in the given order."""
    for position, item_id in enumerate(item_ids):
        db.session.execute(
            update(DbMenuItem)
            .filter_by(id=item_id, section_id=section_id)
            .values(position=position)
        )


def _next_position(column, **filters) -> int:
    stmt = select(db.func.max(column)).filter_by(**filters)
    last = db.session.scalar(stmt)
    return 0 if last is None else last + 1


def _add_codes(card_id: MenuCardID, codes: Iterable[MenuCode]) -> None:
    db.session.add_all(
        [DbMenuCode(card_id, code.code, code.text) for code in codes]
    )
    db.session.flush()


def _add_section(
    card_id: MenuCardID, section: MenuSection, position: int
) -> None:
    db.session.add(
        DbMenuSection(
            section.id,
            card_id,
            section.title,
            section.kind.value,
            section.icon.value if section.icon else None,
            section.size_note,
            section.deposit_note,
            section.has_deposit,
            section.hidden,
            position,
        )
    )
    db.session.flush()

    db.session.add_all(
        [
            _to_db_item(section.id, item, item_position)
            for item_position, item in enumerate(section.items)
        ]
    )
    db.session.flush()


def _to_db_item(
    section_id: MenuSectionID, item: MenuItem, position: int
) -> DbMenuItem:
    return DbMenuItem(
        item.id,
        section_id,
        item.name,
        item.description,
        item.price,
        item.remark,
        item.is_virgin,
        item.is_vegan,
        item.has_deposit,
        list(item.codes),
        item.hidden,
        item.sold_out_at,
        position,
    )


def _find_one(stmt, *, lock: bool = False) -> MenuCard | None:
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)

    db_card = db.session.scalars(stmt).one_or_none()
    if db_card is None:
        return None

    return _to_cards([db_card], lock=lock)[0]


def _to_cards(
    db_cards: Sequence[DbMenuCard], *, lock: bool = False
) -> list[MenuCard]:
    card_ids = [db_card.id for db_card in db_cards]

    section_stmt = select(DbMenuSection).filter(
        DbMenuSection.card_id.in_(card_ids)
    )
    item_stmt = (
        select(DbMenuItem)
        .join(DbMenuSection, DbMenuItem.section_id == DbMenuSection.id)
        .filter(DbMenuSection.card_id.in_(card_ids))
    )
    if lock:
        # Lock in ID order; sorting by position happens below.
        section_stmt = (
            section_stmt.order_by(DbMenuSection.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        item_stmt = (
            item_stmt.order_by(DbMenuItem.id)
            .with_for_update(of=DbMenuItem)
            .execution_options(populate_existing=True)
        )

    db_sections = db.session.scalars(section_stmt).all()
    db_items = db.session.scalars(item_stmt).all()
    db_codes = db.session.scalars(
        select(DbMenuCode)
        .filter(DbMenuCode.card_id.in_(card_ids))
        .order_by(DbMenuCode.code)
    ).all()

    items_by_section_id = defaultdict(list)
    for db_item in sorted(db_items, key=lambda i: (i.position, i.id)):
        items_by_section_id[db_item.section_id].append(_to_item(db_item))

    sections_by_card_id = defaultdict(list)
    for db_section in sorted(db_sections, key=lambda s: (s.position, s.id)):
        sections_by_card_id[db_section.card_id].append(
            _to_section(db_section, items_by_section_id[db_section.id])
        )

    codes_by_card_id = defaultdict(list)
    for db_code in db_codes:
        codes_by_card_id[db_code.card_id].append(
            MenuCode(code=db_code.code, text=db_code.text)
        )

    return [
        MenuCard(
            id=db_card.id,
            party_id=db_card.party_id,
            slug=db_card.slug,
            title=db_card.title,
            ribbon_text=db_card.ribbon_text,
            theme=MenuCardTheme(db_card.theme),
            compact_header=db_card.compact_header,
            legend_for_extras=db_card.legend_for_extras,
            notice=db_card.notice,
            published=db_card.published,
            revision=db_card.revision,
            created_at=db_card.created_at,
            updated_at=db_card.updated_at,
            codes=tuple(codes_by_card_id[db_card.id]),
            sections=tuple(sections_by_card_id[db_card.id]),
        )
        for db_card in db_cards
    ]


def _to_section(
    db_section: DbMenuSection, items: list[MenuItem]
) -> MenuSection:
    icon = db_section.icon

    return MenuSection(
        id=db_section.id,
        title=db_section.title,
        kind=MenuSectionKind(db_section.kind),
        icon=MenuSectionIcon(icon) if icon else None,
        size_note=db_section.size_note,
        deposit_note=db_section.deposit_note,
        has_deposit=db_section.has_deposit,
        hidden=db_section.hidden,
        items=tuple(items),
    )


def _to_item(db_item: DbMenuItem) -> MenuItem:
    return MenuItem(
        id=db_item.id,
        name=db_item.name,
        description=db_item.description,
        price=db_item.price,
        remark=db_item.remark,
        is_virgin=db_item.is_virgin,
        is_vegan=db_item.is_vegan,
        has_deposit=db_item.has_deposit,
        codes=tuple(db_item.codes),
        hidden=db_item.hidden,
        sold_out_at=db_item.sold_out_at,
    )
