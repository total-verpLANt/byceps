"""
byceps.services.menu_card.menu_card_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each writer of a menu returns the whole menu as it is after the change.
"""

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import menu_card_domain_service as rules, menu_card_repository
from .menu_card_image_service import sync_images
from .menu_card_templates import create_card_from_template, TEMPLATES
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


MAX_CODES_PER_CARD = 30
MIN_CODE = 1
MAX_CODE = 99

UNKNOWN_CARD_ERROR = 'The menu does not exist.'
UNKNOWN_SECTION_ERROR = 'The section does not exist.'
UNKNOWN_ITEM_ERROR = 'The entry does not exist.'
UNKNOWN_POSITION_ERROR = 'The position does not exist.'
UNKNOWN_PARTY_ERROR = 'The party does not exist.'
UNKNOWN_TEMPLATE_ERROR = 'The template does not exist.'
TOO_MANY_CARDS_ERROR = 'A party can have at most 20 menus.'
TOO_MANY_SECTIONS_ERROR = 'A menu can have at most 12 sections.'
TOO_MANY_ITEMS_ERROR = 'A menu can have at most 60 entries.'
SECOND_EXTRAS_ERROR = 'A menu can have only one section for extras.'
TOO_MANY_CODES_ERROR = 'A menu can have at most 30 codes.'
CODE_OUT_OF_RANGE_ERROR = 'A code must be a number from 1 to 99.'
DUPLICATE_CODE_ERROR = 'Each code can occur only once.'
CODE_IN_USE_ERROR = 'A code that an entry uses cannot be removed.'
UNKNOWN_CODE_ERROR = 'A code is not in the legend of this menu.'
SAME_PARTY_ERROR = 'Choose a different party to copy from.'
OTHER_BRAND_ERROR = 'Menus can only be copied within the same brand.'
NO_CARDS_SELECTED_ERROR = 'Select at least one menu.'
FOREIGN_CARD_ERROR = 'A selected menu does not belong to that party.'
STALE_FORM_ERROR = (
    'Somebody else has saved a change in the meantime. Your input is still'
    ' in the form. Save again to overwrite that change.'
)

_SLUG_CONSTRAINT = 'uq_menu_cards_slug'


# -------------------------------------------------------------------- #
# menus


def create_card(
    party_id: PartyID, title: str, template_key: str | None
) -> Result[MenuCard, str]:
    """Create a draft menu, empty or filled from a template."""
    cleaned = rules.clean_text(
        title, rules.MAX_TITLE_LENGTH, required=template_key is None
    )
    if cleaned.is_err():
        return Err(cleaned.unwrap_err())
    title = cleaned.unwrap()

    if template_key is not None and template_key not in TEMPLATES:
        return Err(UNKNOWN_TEMPLATE_ERROR)

    if _find_party(party_id) is None:
        return Err(UNKNOWN_PARTY_ERROR)

    def add() -> Result[MenuCard, str]:
        taken = _lock_party_slugs(party_id)
        if len(taken) >= rules.MAX_CARDS_PER_PARTY:
            return Err(TOO_MANY_CARDS_ERROR)

        card = _build_card(party_id, title, template_key, taken)
        menu_card_repository.add_card(card)
        return Ok(card)

    return _add_with_fresh_slugs(add)


def copy_cards(
    source_party_id: PartyID,
    card_ids: Sequence[MenuCardID],
    target_party_id: PartyID,
) -> Result[list[MenuCard], str]:
    """Copy menus of a party to another party of the same brand."""
    if source_party_id == target_party_id:
        return Err(SAME_PARTY_ERROR)

    source_party = _find_party(source_party_id)
    target_party = _find_party(target_party_id)
    if source_party is None or target_party is None:
        return Err(UNKNOWN_PARTY_ERROR)

    if source_party.brand_id != target_party.brand_id:
        return Err(OTHER_BRAND_ERROR)

    wanted = set(card_ids)
    if not wanted:
        return Err(NO_CARDS_SELECTED_ERROR)

    def add() -> Result[list[MenuCard], str]:
        taken = _lock_party_slugs(target_party.id)
        if len(taken) + len(wanted) > rules.MAX_CARDS_PER_PARTY:
            return Err(TOO_MANY_CARDS_ERROR)

        source_ids = [
            card.id
            for card in menu_card_repository.get_cards_for_party(
                source_party.id
            )
        ]
        if not wanted.issubset(source_ids):
            return Err(FOREIGN_CARD_ERROR)

        # Lock in ID order, then copy in the order of the source party.
        locked = {
            card_id: menu_card_repository.lock_card(card_id)
            for card_id in sorted(wanted)
        }

        now = datetime.utcnow()
        copies = []
        for card_id in source_ids:
            if card_id not in wanted:
                continue

            card = locked[card_id]
            if card is None:
                return Err(UNKNOWN_CARD_ERROR)

            copy = rules.copy_card(card, target_party.id, taken, now)
            menu_card_repository.add_card(copy)
            taken.add(copy.slug)
            copies.append(copy)

        return Ok(copies)

    return _add_with_fresh_slugs(add)


def update_head(
    card_id: MenuCardID,
    *,
    title: str,
    ribbon_text: str,
    theme: MenuCardTheme,
    compact_header: bool,
    legend_for_extras: bool,
    notice: str,
    loaded: str | None = None,
) -> Result[MenuCard, str]:
    """Update title, ribbon, theme, header size, legend and notice."""
    texts = _clean_texts(
        ('title', title, rules.MAX_TITLE_LENGTH, True),
        ('ribbon_text', ribbon_text, rules.MAX_RIBBON_TEXT_LENGTH, False),
        ('notice', notice, rules.MAX_NOTICE_LENGTH, False),
    )
    if texts.is_err():
        return Err(texts.unwrap_err())

    fields: dict[str, Any] = dict(
        texts.unwrap(),
        theme=theme,
        compact_header=bool(compact_header),
        legend_for_extras=bool(legend_for_extras),
    )

    def change(card: MenuCard) -> Result[bool, str]:
        if replace(card, **fields) == card:
            return Ok(False)

        if _is_stale(loaded, rules.fingerprint_form(card)):
            return Err(STALE_FORM_ERROR)

        menu_card_repository.update_card(
            card.id, slug=card.slug, published=card.published, **fields
        )
        return Ok(True)

    return _change_card(card_id, change)


def set_published(
    card_id: MenuCardID, published: bool
) -> Result[MenuCard, str]:
    """Publish a menu, or take it back to draft."""

    def change(card: MenuCard) -> Result[bool, str]:
        if card.published == published:
            return Ok(False)

        menu_card_repository.update_card(
            card.id,
            slug=card.slug,
            title=card.title,
            ribbon_text=card.ribbon_text,
            theme=card.theme,
            compact_header=card.compact_header,
            legend_for_extras=card.legend_for_extras,
            notice=card.notice,
            published=published,
        )
        return Ok(True)

    return _change_card(card_id, change)


def delete_card(card_id: MenuCardID) -> Result[MenuCard, str]:
    """Delete a menu and return what it was."""
    try:
        card = menu_card_repository.lock_card(card_id)
        if card is None:
            db.session.rollback()
            return Err(UNKNOWN_CARD_ERROR)

        menu_card_repository.delete_card(card.id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    # Also for a draft, as a failed removal may have left its image.
    sync_images(card.party_id, card.slug)

    return Ok(card)


def update_codes(
    card_id: MenuCardID,
    codes: Sequence[tuple[int, str]],
    *,
    loaded: str | None = None,
) -> Result[MenuCard, str]:
    """Replace the legend of additive and allergen codes."""
    if len(codes) > MAX_CODES_PER_CARD:
        return Err(TOO_MANY_CODES_ERROR)

    legend: dict[int, str] = {}
    for code, text in codes:
        if not MIN_CODE <= code <= MAX_CODE:
            return Err(CODE_OUT_OF_RANGE_ERROR)

        if code in legend:
            return Err(DUPLICATE_CODE_ERROR)

        cleaned = rules.clean_text(
            text, rules.MAX_CODE_TEXT_LENGTH, required=True
        )
        if cleaned.is_err():
            return Err(cleaned.unwrap_err())

        legend[code] = cleaned.unwrap()

    new_codes = tuple(
        MenuCode(code=code, text=legend[code]) for code in sorted(legend)
    )

    def change(card: MenuCard) -> Result[bool, str]:
        used = {
            code
            for section in card.sections
            for item in section.items
            for code in item.codes
        }
        if not used.issubset(legend):
            return Err(CODE_IN_USE_ERROR)

        if card.codes == new_codes:
            return Ok(False)

        if _is_stale(loaded, rules.fingerprint_codes(card.codes)):
            return Err(STALE_FORM_ERROR)

        menu_card_repository.replace_codes(card.id, new_codes)
        return Ok(True)

    return _change_card(card_id, change)


# -------------------------------------------------------------------- #
# sections


def add_section(
    card_id: MenuCardID,
    *,
    title: str,
    kind: MenuSectionKind,
    icon: MenuSectionIcon | None,
    size_note: str,
    deposit_note: str,
    has_deposit: bool,
    hidden: bool,
) -> Result[MenuCard, str]:
    """Add a section at the end of a menu."""
    texts = _clean_section_texts(title, size_note, deposit_note)
    if texts.is_err():
        return Err(texts.unwrap_err())

    section = MenuSection(
        id=MenuSectionID(generate_uuid7()),
        kind=kind,
        icon=icon,
        has_deposit=bool(has_deposit),
        hidden=bool(hidden),
        items=(),
        **texts.unwrap(),
    )

    def change(card: MenuCard) -> Result[bool, str]:
        if len(card.sections) >= rules.MAX_SECTIONS_PER_CARD:
            return Err(TOO_MANY_SECTIONS_ERROR)

        if kind == MenuSectionKind.extras and _has_extras(card.sections):
            return Err(SECOND_EXTRAS_ERROR)

        menu_card_repository.add_section(card.id, section)
        return Ok(True)

    return _change_card(card_id, change)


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
    loaded: str | None = None,
) -> Result[MenuCard, str]:
    """Update a section."""
    texts = _clean_section_texts(title, size_note, deposit_note)
    if texts.is_err():
        return Err(texts.unwrap_err())

    fields: dict[str, Any] = dict(
        texts.unwrap(),
        kind=kind,
        icon=icon,
        has_deposit=bool(has_deposit),
        hidden=bool(hidden),
    )

    def change(card: MenuCard, section: MenuSection) -> Result[bool, str]:
        others = [s for s in card.sections if s.id != section.id]
        if kind == MenuSectionKind.extras and _has_extras(others):
            return Err(SECOND_EXTRAS_ERROR)

        if replace(section, **fields) == section:
            return Ok(False)

        if _is_stale(loaded, rules.fingerprint_form(section)):
            return Err(STALE_FORM_ERROR)

        menu_card_repository.update_section(section.id, **fields)
        return Ok(True)

    return _change_section(section_id, change)


def delete_section(section_id: MenuSectionID) -> Result[MenuCard, str]:
    """Delete a section and its entries."""

    def change(card: MenuCard, section: MenuSection) -> Result[bool, str]:
        menu_card_repository.delete_section(section.id)
        return Ok(True)

    return _change_section(section_id, change)


def move_section(
    section_id: MenuSectionID, *, up: bool
) -> Result[MenuCard, str]:
    """Move a section one place up or down."""

    def change(card: MenuCard, section: MenuSection) -> Result[bool, str]:
        section_ids = [s.id for s in card.sections]
        if not _swap_with_neighbor(section_ids, section.id, up):
            return Ok(False)

        menu_card_repository.reorder_sections(card.id, section_ids)
        return Ok(True)

    return _change_section(section_id, change)


# -------------------------------------------------------------------- #
# items


def add_item(
    section_id: MenuSectionID,
    *,
    name: str,
    description: str,
    price: str,
    remark: str,
    is_virgin: bool,
    is_vegan: bool,
    has_deposit: bool,
    codes: Sequence[int],
    hidden: bool,
) -> Result[MenuCard, str]:
    """Add an entry at the end of a section."""
    parsed = _parse_item_fields(name, description, price, remark, codes)
    if parsed.is_err():
        return Err(parsed.unwrap_err())

    item = MenuItem(
        id=MenuItemID(generate_uuid7()),
        is_virgin=bool(is_virgin),
        is_vegan=bool(is_vegan),
        has_deposit=bool(has_deposit),
        hidden=bool(hidden),
        sold_out_at=None,
        **parsed.unwrap(),
    )

    def change(card: MenuCard, section: MenuSection) -> Result[bool, str]:
        if sum(len(s.items) for s in card.sections) >= (
            rules.MAX_ITEMS_PER_CARD
        ):
            return Err(TOO_MANY_ITEMS_ERROR)

        if not _codes_in_legend(item.codes, card):
            return Err(UNKNOWN_CODE_ERROR)

        menu_card_repository.add_item(section.id, item)
        return Ok(True)

    return _change_section(section_id, change)


def update_item(
    item_id: MenuItemID,
    *,
    name: str,
    description: str,
    price: str,
    remark: str,
    is_virgin: bool,
    is_vegan: bool,
    has_deposit: bool,
    codes: Sequence[int],
    hidden: bool,
    loaded: str | None = None,
) -> Result[MenuCard, str]:
    """Update an entry, except for its sold-out state."""
    parsed = _parse_item_fields(name, description, price, remark, codes)
    if parsed.is_err():
        return Err(parsed.unwrap_err())

    fields: dict[str, Any] = dict(
        parsed.unwrap(),
        is_virgin=bool(is_virgin),
        is_vegan=bool(is_vegan),
        has_deposit=bool(has_deposit),
        hidden=bool(hidden),
    )

    def change(
        card: MenuCard, section: MenuSection, item: MenuItem
    ) -> Result[bool, str]:
        if not _codes_in_legend(fields['codes'], card):
            return Err(UNKNOWN_CODE_ERROR)

        if replace(item, **fields) == item:
            return Ok(False)

        if _is_stale(loaded, rules.fingerprint_form(item)):
            return Err(STALE_FORM_ERROR)

        menu_card_repository.update_item(item.id, **fields)
        return Ok(True)

    return _change_item(item_id, change)


def delete_item(item_id: MenuItemID) -> Result[MenuCard, str]:
    """Delete an entry."""

    def change(
        card: MenuCard, section: MenuSection, item: MenuItem
    ) -> Result[bool, str]:
        menu_card_repository.delete_item(item.id)
        return Ok(True)

    return _change_item(item_id, change)


def move_item(item_id: MenuItemID, *, up: bool) -> Result[MenuCard, str]:
    """Move an entry one place up or down within its section."""

    def change(
        card: MenuCard, section: MenuSection, item: MenuItem
    ) -> Result[bool, str]:
        item_ids = [i.id for i in section.items]
        if not _swap_with_neighbor(item_ids, item.id, up):
            return Ok(False)

        menu_card_repository.reorder_items(section.id, item_ids)
        return Ok(True)

    return _change_item(item_id, change)


def move_item_to(item_id: MenuItemID, position: int) -> Result[MenuCard, str]:
    """Move an entry to a zero-based position within its section."""

    def change(
        card: MenuCard, section: MenuSection, item: MenuItem
    ) -> Result[bool, str]:
        item_ids = [i.id for i in section.items]
        if not 0 <= position < len(item_ids):
            return Err(UNKNOWN_POSITION_ERROR)

        reordered = [i for i in item_ids if i != item.id]
        reordered.insert(position, item.id)
        if reordered == item_ids:
            return Ok(False)

        menu_card_repository.reorder_items(section.id, reordered)
        return Ok(True)

    return _change_item(item_id, change)


def set_sold_out(item_id: MenuItemID, sold_out: bool) -> Result[MenuCard, str]:
    """Report an entry as sold out, or as available again."""

    def change(
        card: MenuCard, section: MenuSection, item: MenuItem
    ) -> Result[bool, str]:
        if (item.sold_out_at is not None) == sold_out:
            return Ok(False)

        at = datetime.utcnow() if sold_out else None
        menu_card_repository.set_sold_out_at(item.id, at)
        return Ok(True)

    return _change_item(item_id, change)


# -------------------------------------------------------------------- #
# readers


def find_card(card_id: MenuCardID) -> MenuCard | None:
    """Return the menu, or `None` if not found."""
    return menu_card_repository.find_card(card_id)


def find_published_card(party_id: PartyID, slug: str) -> MenuCard | None:
    """Return the party's published menu with that slug."""
    # PostgreSQL rejects NUL in text parameters.
    if '\x00' in slug:
        return None

    card = menu_card_repository.find_card_by_slug(party_id, slug)
    return card if card is not None and card.published else None


def get_cards_for_party(party_id: PartyID) -> list[MenuCard]:
    """Return all menus of the party."""
    return menu_card_repository.get_cards_for_party(party_id)


def get_published_cards_for_party(party_id: PartyID) -> list[MenuCard]:
    """Return the published menus of the party."""
    return menu_card_repository.get_cards_for_party(
        party_id, published_only=True
    )


def get_copy_sources(party: Party) -> list[Party]:
    """Return the brand's other parties with menus, latest first."""
    others = [
        other
        for other in party_service.get_parties_for_brand(party.brand_id)
        if other.id != party.id
    ]
    ids_with_cards = menu_card_repository.get_party_ids_with_cards(
        [other.id for other in others]
    )

    return sorted(
        (other for other in others if other.id in ids_with_cards),
        key=lambda other: other.starts_at,
        reverse=True,
    )


# -------------------------------------------------------------------- #
# helpers


def _change_card(
    card_id: MenuCardID, change: Callable[[MenuCard], Result[bool, str]]
) -> Result[MenuCard, str]:
    """Lock the menu, apply the change, count it and commit.

    `change` returns whether it has written anything.
    """
    try:
        card = menu_card_repository.lock_card(card_id)
        if card is None:
            db.session.rollback()
            return Err(UNKNOWN_CARD_ERROR)

        result = change(card)
        if result.is_err():
            db.session.rollback()
            return Err(result.unwrap_err())

        if not result.unwrap():
            db.session.rollback()
            return Ok(card)

        menu_card_repository.touch_card(card.id, datetime.utcnow())
        changed_card = cast(MenuCard, menu_card_repository.lock_card(card.id))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    if card.published or changed_card.published:
        sync_images(changed_card.party_id, changed_card.slug)

    return Ok(changed_card)


def _is_stale(loaded: str | None, current: str) -> bool:
    return loaded is not None and loaded != current


def _change_section(
    section_id: MenuSectionID,
    change: Callable[[MenuCard, MenuSection], Result[bool, str]],
) -> Result[MenuCard, str]:
    card_id = menu_card_repository.find_card_id_for_section(section_id)
    if card_id is None:
        return Err(UNKNOWN_SECTION_ERROR)

    def change_card(card: MenuCard) -> Result[bool, str]:
        for section in card.sections:
            if section.id == section_id:
                return change(card, section)

        return Err(UNKNOWN_SECTION_ERROR)

    return _change_card(card_id, change_card)


def _change_item(
    item_id: MenuItemID,
    change: Callable[[MenuCard, MenuSection, MenuItem], Result[bool, str]],
) -> Result[MenuCard, str]:
    card_id = menu_card_repository.find_card_id_for_item(item_id)
    if card_id is None:
        return Err(UNKNOWN_ITEM_ERROR)

    def change_card(card: MenuCard) -> Result[bool, str]:
        for section in card.sections:
            for item in section.items:
                if item.id == item_id:
                    return change(card, section, item)

        return Err(UNKNOWN_ITEM_ERROR)

    return _change_card(card_id, change_card)


def _add_with_fresh_slugs[T](
    add: Callable[[], Result[T, str]],
) -> Result[T, str]:
    """Run `add` and commit; try once more if a slug was taken meanwhile."""
    for last_attempt in False, True:
        try:
            result = add()
            if result.is_err():
                db.session.rollback()
            else:
                db.session.commit()
            return result
        except IntegrityError as error:
            db.session.rollback()
            if last_attempt or _constraint_name(error) != _SLUG_CONSTRAINT:
                raise
        except Exception:
            db.session.rollback()
            raise

    raise AssertionError('unreachable')


def _constraint_name(error: IntegrityError) -> str | None:
    diag = getattr(error.orig, 'diag', None)
    return getattr(diag, 'constraint_name', None)


def _lock_party_slugs(party_id: PartyID) -> set[str]:
    """Serialize additions to the party, then return its slugs."""
    # Without this, two requests could both pass the limit of menus.
    db.session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f'menu_card:{party_id}', 0)
            )
        )
    )
    return {
        card.slug for card in menu_card_repository.get_cards_for_party(party_id)
    }


def _build_card(
    party_id: PartyID,
    title: str,
    template_key: str | None,
    taken_slugs: set[str],
) -> MenuCard:
    now = datetime.utcnow()

    if template_key is not None:
        card = create_card_from_template(template_key, party_id, '', now)
        title = title or card.title
        return replace(
            card, title=title, slug=rules.make_slug(title, taken_slugs)
        )

    return MenuCard(
        id=MenuCardID(generate_uuid7()),
        party_id=party_id,
        slug=rules.make_slug(title, taken_slugs),
        title=title,
        ribbon_text='',
        theme=MenuCardTheme.blue,
        compact_header=False,
        legend_for_extras=False,
        notice='',
        published=False,
        revision=1,
        created_at=now,
        updated_at=now,
        codes=(),
        sections=(),
    )


def _find_party(party_id: PartyID) -> Party | None:
    # PostgreSQL rejects NUL in text parameters.
    if '\x00' in party_id:
        return None

    return party_service.find_party(party_id)


def _clean_texts(
    *texts: tuple[str, str, int, bool],
) -> Result[dict[str, str], str]:
    """Clean texts given as (field name, value, max length, required)."""
    cleaned = {}
    for field, value, max_length, required in texts:
        result = rules.clean_text(value, max_length, required=required)
        if result.is_err():
            return Err(result.unwrap_err())

        cleaned[field] = result.unwrap()

    return Ok(cleaned)


def _clean_section_texts(
    title: str, size_note: str, deposit_note: str
) -> Result[dict[str, str], str]:
    return _clean_texts(
        ('title', title, rules.MAX_SECTION_TITLE_LENGTH, True),
        ('size_note', size_note, rules.MAX_SIZE_NOTE_LENGTH, False),
        ('deposit_note', deposit_note, rules.MAX_DEPOSIT_NOTE_LENGTH, False),
    )


def _parse_item_fields(
    name: str,
    description: str,
    price: str,
    remark: str,
    codes: Sequence[int],
) -> Result[dict, str]:
    texts = _clean_texts(
        ('name', name, rules.MAX_ITEM_NAME_LENGTH, True),
        ('description', description, rules.MAX_DESCRIPTION_LENGTH, False),
        ('remark', remark, rules.MAX_REMARK_LENGTH, False),
    )
    if texts.is_err():
        return Err(texts.unwrap_err())

    parsed_price = rules.parse_price(price)
    if parsed_price.is_err():
        return Err(parsed_price.unwrap_err())

    return Ok(
        dict(
            texts.unwrap(),
            price=parsed_price.unwrap(),
            codes=tuple(sorted(set(codes))),
        )
    )


def _codes_in_legend(codes: Sequence[int], card: MenuCard) -> bool:
    return set(codes).issubset(code.code for code in card.codes)


def _has_extras(sections: Sequence[MenuSection]) -> bool:
    return any(s.kind == MenuSectionKind.extras for s in sections)


def _swap_with_neighbor[T](ids: list[T], id_: T, up: bool) -> bool:
    """Swap the ID with its neighbor; `False` if it is at the edge."""
    index = ids.index(id_)
    other = index - 1 if up else index + 1
    if not 0 <= other < len(ids):
        return False

    ids[index], ids[other] = ids[other], ids[index]
    return True
