from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from byceps.database import db
from byceps.services.menu_card import menu_card_repository
from byceps.services.menu_card.dbmodels import (
    DbMenuCard,
    DbMenuCode,
    DbMenuItem,
    DbMenuSection,
)
from byceps.services.menu_card.models import (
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
from byceps.services.party import party_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import generate_token


NOW = datetime(2026, 12, 29, 12, 30)


def test_card_round_trip(admin_app, make_brand, make_party):
    party = make_party(make_brand())
    card = _build_card(party.id)

    menu_card_repository.add_card(card)
    db.session.commit()

    assert menu_card_repository.find_card(card.id) == card
    assert menu_card_repository.find_card_by_slug(party.id, card.slug) == card
    assert menu_card_repository.lock_card(card.id) == card
    assert menu_card_repository.get_cards_for_party(party.id) == [card]
    assert (
        menu_card_repository.get_cards_for_party(party.id, published_only=True)
        == []
    )
    assert menu_card_repository.get_party_ids_with_cards([party.id]) == {
        party.id
    }

    first, second = card.sections
    item_a, item_b = first.items
    assert menu_card_repository.find_card_id_for_section(first.id) == card.id
    assert menu_card_repository.find_card_id_for_item(item_a.id) == card.id

    menu_card_repository.reorder_sections(card.id, [second.id, first.id])
    menu_card_repository.reorder_items(first.id, [item_b.id, item_a.id])
    menu_card_repository.set_sold_out_at(item_a.id, NOW)
    menu_card_repository.replace_codes(card.id, [MenuCode(code=2, text='new')])
    menu_card_repository.touch_card(card.id, NOW)
    db.session.commit()

    changed = menu_card_repository.find_card(card.id)
    assert changed == replace(
        card,
        revision=2,
        updated_at=NOW,
        codes=(MenuCode(code=2, text='new'),),
        sections=(
            second,
            replace(first, items=(item_b, replace(item_a, sold_out_at=NOW))),
        ),
    )

    new_item = _build_item('New')
    new_section = _build_section('Third', ())
    menu_card_repository.add_section(card.id, new_section)
    menu_card_repository.add_item(new_section.id, new_item)
    menu_card_repository.update_section(
        new_section.id,
        title='Renamed',
        kind=MenuSectionKind.extras,
        icon=None,
        size_note='s',
        deposit_note='d',
        has_deposit=True,
        hidden=True,
    )
    menu_card_repository.update_item(
        new_item.id,
        name='Edited',
        description='text',
        price=Decimal('999.99'),
        remark='r',
        is_virgin=True,
        is_vegan=True,
        has_deposit=True,
        codes=[2],
        hidden=True,
    )
    menu_card_repository.update_card(
        card.id,
        slug=card.slug,
        title='Other',
        ribbon_text='',
        theme=MenuCardTheme.red,
        compact_header=False,
        legend_for_extras=False,
        notice='',
        published=True,
    )
    menu_card_repository.delete_item(item_b.id)
    menu_card_repository.delete_section(second.id)
    db.session.commit()

    changed = menu_card_repository.find_card(card.id)
    assert (changed.title, changed.theme, changed.published) == (
        'Other',
        MenuCardTheme.red,
        True,
    )
    assert [s.title for s in changed.sections] == ['First', 'Renamed']
    assert [i.name for i in changed.sections[0].items] == ['A']
    added = changed.sections[1]
    assert (added.kind, added.icon) == (MenuSectionKind.extras, None)
    assert added.items == (
        replace(
            new_item,
            name='Edited',
            description='text',
            price=Decimal('999.99'),
            remark='r',
            is_virgin=True,
            is_vegan=True,
            has_deposit=True,
            codes=(2,),
            hidden=True,
        ),
    )

    menu_card_repository.delete_card(card.id)
    db.session.commit()

    assert menu_card_repository.find_card(card.id) is None
    assert _count_rows(card) == (0, 0, 0, 0)


def test_deleting_a_party_deletes_its_cards(admin_app, make_brand, make_party):
    party = make_party(make_brand())
    card = _build_card(party.id)
    menu_card_repository.add_card(card)
    db.session.commit()
    assert _count_rows(card) == (1, 2, 3, 2)

    party_service.delete_party(party.id)

    assert _count_rows(card) == (0, 0, 0, 0)


def _count_rows(card: MenuCard) -> tuple[int, int, int, int]:
    section_ids = [s.id for s in card.sections]
    item_ids = [i.id for s in card.sections for i in s.items]

    def count(model, criterion):
        return db.session.scalar(
            db.select(db.func.count()).select_from(model).filter(criterion)
        )

    return (
        count(DbMenuCard, DbMenuCard.id == card.id),
        count(DbMenuSection, DbMenuSection.id.in_(section_ids)),
        count(DbMenuItem, DbMenuItem.id.in_(item_ids)),
        count(DbMenuCode, DbMenuCode.card_id == card.id),
    )


def _build_item(name: str) -> MenuItem:
    return MenuItem(
        id=MenuItemID(generate_uuid7()),
        name=name,
        description='',
        price=Decimal('3.50'),
        remark='',
        is_virgin=False,
        is_vegan=False,
        has_deposit=False,
        codes=(1, 2),
        hidden=False,
        sold_out_at=None,
    )


def _build_section(title: str, items: tuple[MenuItem, ...]) -> MenuSection:
    return MenuSection(
        id=MenuSectionID(generate_uuid7()),
        title=title,
        kind=MenuSectionKind.list,
        icon=MenuSectionIcon.shot,
        size_note='0,3 l',
        deposit_note='',
        has_deposit=False,
        hidden=False,
        items=items,
    )


def _build_card(party_id) -> MenuCard:
    return MenuCard(
        id=MenuCardID(generate_uuid7()),
        party_id=party_id,
        slug=generate_token(),
        title='Cocktails',
        ribbon_text='ribbon',
        theme=MenuCardTheme.green,
        compact_header=True,
        legend_for_extras=True,
        notice='notice',
        published=False,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
        codes=(
            MenuCode(code=1, text='one'),
            MenuCode(code=2, text='two'),
        ),
        sections=(
            _build_section('First', (_build_item('A'), _build_item('B'))),
            _build_section('Second', (_build_item('C'),)),
        ),
    )
