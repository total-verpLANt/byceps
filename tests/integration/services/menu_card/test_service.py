from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from byceps.database import db
from byceps.services.menu_card import menu_card_repository, menu_card_service
from byceps.services.menu_card.menu_card_domain_service import (
    INVALID_PRICE_ERROR,
    REQUIRED_TEXT_ERROR,
)
from byceps.services.menu_card.models import (
    MenuCardTheme,
    MenuItemID,
    MenuSectionKind,
)
from byceps.services.party.models import PartyID
from byceps.util.result import Err
from byceps.util.uuid import generate_uuid7

from tests.helpers import generate_token


@pytest.fixture()
def party(make_brand, make_party):
    return make_party(make_brand())


def _item_fields(**changes):
    fields = {
        'name': 'Cola',
        'description': '',
        'price': '1,50',
        'remark': '',
        'is_virgin': False,
        'is_vegan': False,
        'has_deposit': False,
        'codes': (),
        'hidden': False,
    }
    return fields | changes


def _section_fields(**changes):
    fields = {
        'title': 'Drinks',
        'kind': MenuSectionKind.list,
        'icon': None,
        'size_note': '',
        'deposit_note': '',
        'has_deposit': False,
        'hidden': False,
    }
    return fields | changes


def _create(party, template_key='catering', title=''):
    return menu_card_service.create_card(party.id, title, template_key).unwrap()


def _revision(card) -> int:
    return menu_card_service.find_card(card.id).revision


def test_create_from_template(admin_app, party):
    card = _create(party)

    assert (card.title, card.slug) == ('Catering', 'catering')
    assert not card.published
    assert card.revision == 1
    assert card.codes
    assert menu_card_service.find_card(card.id) == card

    second = _create(party, title='  Catering ')
    assert (second.title, second.slug) == ('Catering', 'catering-2')

    empty = _create(party, template_key=None, title='Bar  Karte')
    assert (empty.title, empty.slug) == ('Bar Karte', 'bar-karte')
    assert empty.sections == ()

    assert menu_card_service.get_cards_for_party(party.id) == [
        card,
        second,
        empty,
    ]


def test_create_rejects_bad_input(admin_app, party):
    create = menu_card_service.create_card

    assert create(party.id, '', None) == Err(REQUIRED_TEXT_ERROR)
    assert create(party.id, 'A', 'nope') == Err(
        menu_card_service.UNKNOWN_TEMPLATE_ERROR
    )
    for unknown in generate_token(), 'a\x00b':
        assert create(PartyID(unknown), 'A', None) == Err(
            menu_card_service.UNKNOWN_PARTY_ERROR
        )


def test_a_party_has_at_most_20_menus(admin_app, make_brand, make_party):
    brand = make_brand()
    source, target = make_party(brand), make_party(brand)
    card = _create(source, template_key=None, title='Source')
    for _ in range(20):
        _create(target, template_key=None, title='Menu')

    expected = Err(menu_card_service.TOO_MANY_CARDS_ERROR)
    assert menu_card_service.create_card(target.id, 'One', None) == expected
    assert (
        menu_card_service.copy_cards(source.id, [card.id], target.id)
        == expected
    )
    assert len(menu_card_service.get_cards_for_party(target.id)) == 20


def test_taken_slug_leads_to_one_new_attempt(admin_app, party, monkeypatch):
    _create(party)
    original = menu_card_service._lock_party_slugs
    calls = []

    def stale_slugs(party_id):
        slugs = original(party_id)
        calls.append(party_id)
        return set() if len(calls) == 1 else slugs

    monkeypatch.setattr(menu_card_service, '_lock_party_slugs', stale_slugs)

    assert _create(party).slug == 'catering-2'
    assert len(calls) == 2


def test_taken_slug_is_not_retried_forever(admin_app, party, monkeypatch):
    _create(party)
    calls = []

    def stale_slugs(party_id):
        calls.append(party_id)
        return set()

    monkeypatch.setattr(menu_card_service, '_lock_party_slugs', stale_slugs)

    with pytest.raises(IntegrityError):
        _create(party)

    assert len(calls) == 2
    assert not db.session().in_transaction()


def test_copy_is_limited_to_the_brand(admin_app, make_brand, make_party):
    brand = make_brand()
    source, target = make_party(brand), make_party(brand)
    foreign = make_party(make_brand())
    first = _create(source)
    second = _create(source, template_key='pizza')
    other = _create(foreign)
    copy = menu_card_service.copy_cards

    assert copy(foreign.id, [other.id], target.id) == Err(
        menu_card_service.OTHER_BRAND_ERROR
    )
    assert copy(source.id, [first.id, other.id], target.id) == Err(
        menu_card_service.FOREIGN_CARD_ERROR
    )
    assert copy(source.id, [first.id], source.id) == Err(
        menu_card_service.SAME_PARTY_ERROR
    )
    assert copy(source.id, [], target.id) == Err(
        menu_card_service.NO_CARDS_SELECTED_ERROR
    )
    assert menu_card_service.get_cards_for_party(target.id) == []
    assert menu_card_service.get_copy_sources(target) == [source]

    item = first.sections[0].items[0]
    menu_card_service.set_published(first.id, True).unwrap()
    menu_card_service.set_sold_out(item.id, True).unwrap()

    copies = copy(source.id, [second.id, first.id], target.id).unwrap()

    assert [c.title for c in copies] == [first.title, second.title]
    assert menu_card_service.get_cards_for_party(target.id) == copies
    assert not copies[0].published
    assert copies[0].revision == 1
    assert copies[0].sections[0].items[0].sold_out_at is None
    assert copies[0].codes == first.codes


def test_each_change_increases_the_revision(admin_app, party):
    card = _create(party, template_key=None, title='Menu')
    service = menu_card_service
    revision = 1

    def check(result):
        nonlocal revision
        revision += 1
        changed = result.unwrap()
        assert changed.revision == revision
        assert service.find_card(card.id) == changed
        return changed

    head = {
        'title': 'New',
        'ribbon_text': 'Ribbon',
        'theme': MenuCardTheme.red,
        'compact_header': True,
        'legend_for_extras': True,
        'notice': 'Note',
    }
    changed = check(service.update_head(card.id, **head))
    assert changed.slug == 'menu'
    check(service.set_published(card.id, True))
    assert service.find_published_card(party.id, 'menu') is not None
    check(service.update_codes(card.id, [(2, 'two'), (1, ' one ')]))
    changed = check(service.add_section(card.id, **_section_fields()))
    first_id = changed.sections[0].id
    changed = check(
        service.add_section(card.id, **_section_fields(title='Snacks'))
    )
    second_id = changed.sections[1].id
    check(service.update_section(first_id, **_section_fields(title='Cold')))
    changed = check(service.move_section(second_id, up=True))
    assert [s.id for s in changed.sections] == [second_id, first_id]
    check(service.add_item(first_id, **_item_fields(codes=(2, 1, 2))))
    changed = check(service.add_item(first_id, **_item_fields(name='Fanta')))
    cola, fanta = changed.sections[1].items
    assert (cola.price, cola.codes) == (Decimal('1.50'), (1, 2))
    check(service.update_item(cola.id, **_item_fields(price='2')))
    changed = check(service.move_item(fanta.id, up=True))
    assert [i.name for i in changed.sections[1].items] == ['Fanta', 'Cola']
    check(service.set_sold_out(cola.id, True))
    check(service.set_sold_out(cola.id, False))
    check(service.delete_item(cola.id))
    check(service.delete_section(first_id))
    check(service.set_published(card.id, False))
    assert service.find_published_card(party.id, 'menu') is None

    # Nothing changes, so nothing is counted.
    current = service.find_card(card.id)
    fanta_fields = _section_fields(title='Snacks')
    for result in (
        service.update_head(card.id, **head),
        service.set_published(card.id, False),
        service.update_codes(card.id, [(1, 'one'), (2, 'two')]),
        service.update_section(second_id, **fanta_fields),
        service.move_section(second_id, up=True),
        service.move_section(second_id, up=False),
    ):
        assert result.unwrap() == current
        assert not db.session().in_transaction()

    assert service.delete_card(card.id).unwrap() == current
    assert service.find_card(card.id) is None


def test_used_code_cannot_be_removed(admin_app, party):
    card = _create(party, template_key=None, title='Menu')
    service = menu_card_service
    service.update_codes(card.id, [(1, 'one'), (2, 'two')]).unwrap()
    section = service.add_section(card.id, **_section_fields()).unwrap()
    section_id = section.sections[0].id
    service.add_item(section_id, **_item_fields(codes=[1])).unwrap()
    before = service.find_card(card.id)

    assert service.update_codes(card.id, [(2, 'two')]) == Err(
        service.CODE_IN_USE_ERROR
    )
    assert not db.session().in_transaction()
    assert service.add_item(section_id, **_item_fields(codes=[3])) == Err(
        service.UNKNOWN_CODE_ERROR
    )
    item_id = before.sections[0].items[0].id
    assert service.update_item(item_id, **_item_fields(codes=[3])) == Err(
        service.UNKNOWN_CODE_ERROR
    )
    assert service.find_card(card.id) == before

    changed = service.update_codes(card.id, [(1, 'uno')]).unwrap()
    assert [(c.code, c.text) for c in changed.codes] == [(1, 'uno')]


@pytest.mark.parametrize(
    ('codes', 'error'),
    [
        ([(0, 'a')], menu_card_service.CODE_OUT_OF_RANGE_ERROR),
        ([(100, 'a')], menu_card_service.CODE_OUT_OF_RANGE_ERROR),
        ([(1, 'a'), (1, 'b')], menu_card_service.DUPLICATE_CODE_ERROR),
        ([(1, '  ')], REQUIRED_TEXT_ERROR),
        (
            [(n, 'a') for n in range(1, 32)],
            menu_card_service.TOO_MANY_CODES_ERROR,
        ),
    ],
)
def test_invalid_codes_are_rejected(admin_app, party, codes, error):
    card = _create(party, template_key=None, title='Menu')

    assert menu_card_service.update_codes(card.id, codes) == Err(error)
    assert menu_card_service.find_card(card.id) == card


def test_section_and_item_limits(admin_app, party):
    card = _create(party, template_key=None, title='Menu')
    service = menu_card_service
    extras = _section_fields(kind=MenuSectionKind.extras)
    changed = service.add_section(card.id, **extras).unwrap()
    extras_id = changed.sections[0].id
    changed = service.add_section(card.id, **_section_fields()).unwrap()
    list_id = changed.sections[1].id

    second_extras = Err(service.SECOND_EXTRAS_ERROR)
    assert service.add_section(card.id, **extras) == second_extras
    assert service.update_section(list_id, **extras) == second_extras
    assert service.update_section(extras_id, **extras).is_ok()

    for _ in range(10):
        service.add_section(card.id, **_section_fields()).unwrap()
    assert service.add_section(card.id, **_section_fields()) == Err(
        service.TOO_MANY_SECTIONS_ERROR
    )

    # The limit of entries counts for the whole menu.
    for _ in range(60):
        service.add_item(list_id, **_item_fields()).unwrap()
    assert service.add_item(extras_id, **_item_fields()) == Err(
        service.TOO_MANY_ITEMS_ERROR
    )


def test_invalid_input_changes_nothing(admin_app, party):
    card = _create(party)
    item = card.sections[0].items[0]
    service = menu_card_service

    assert service.update_item(item.id, **_item_fields(price='-1')) == Err(
        INVALID_PRICE_ERROR
    )
    assert service.update_item(item.id, **_item_fields(name=' ')) == Err(
        REQUIRED_TEXT_ERROR
    )
    assert service.add_section(card.id, **_section_fields(title='')) == Err(
        REQUIRED_TEXT_ERROR
    )
    assert service.find_card(card.id) == card


def test_entry_deleted_in_the_meantime(admin_app, party, monkeypatch):
    card = _create(party)
    for name in 'find_card_id_for_item', 'find_card_id_for_section':
        monkeypatch.setattr(menu_card_repository, name, lambda _: card.id)
    gone = MenuItemID(generate_uuid7())

    assert menu_card_service.set_sold_out(gone, True) == Err(
        menu_card_service.UNKNOWN_ITEM_ERROR
    )
    assert menu_card_service.delete_section(gone) == Err(
        menu_card_service.UNKNOWN_SECTION_ERROR
    )
    assert not db.session().in_transaction()
    assert _revision(card) == 1


def test_unknown_ids_are_errors(admin_app):
    unknown = MenuItemID(generate_uuid7())
    service = menu_card_service

    assert service.set_published(unknown, True) == Err(
        service.UNKNOWN_CARD_ERROR
    )
    assert service.delete_card(unknown) == Err(service.UNKNOWN_CARD_ERROR)
    assert service.delete_section(unknown) == Err(service.UNKNOWN_SECTION_ERROR)
    assert service.delete_item(unknown) == Err(service.UNKNOWN_ITEM_ERROR)


def test_additions_to_a_party_wait_for_each_other(admin_app, party):
    lock = text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))')
    with db.engine.connect() as connection:
        connection.execute(lock, {'key': f'menu_card:{party.id}'})
        db.session.execute(text("SET LOCAL lock_timeout = '200ms'"))

        with pytest.raises(OperationalError):
            _create(party)

    db.session.rollback()
    assert menu_card_service.get_cards_for_party(party.id) == []


def test_writers_lock_the_menu(admin_app, party, monkeypatch):
    card = _create(party)
    original = menu_card_repository.update_card
    probed = []

    # Probe before the first write, which would lock the row by itself.
    def probe(card_id, **fields):
        stmt = text(
            'SELECT id FROM menu_cards WHERE id = :id FOR UPDATE NOWAIT'
        )
        with db.engine.connect() as connection:
            with pytest.raises(OperationalError):
                connection.execute(stmt, {'id': card_id})
        probed.append(card_id)
        original(card_id, **fields)

    monkeypatch.setattr(menu_card_repository, 'update_card', probe)

    menu_card_service.set_published(card.id, True).unwrap()

    assert probed == [card.id]


def test_sold_out_is_idempotent(admin_app, party):
    card = _create(party)
    item_id = card.sections[0].items[0].id

    first = menu_card_service.set_sold_out(item_id, True).unwrap()
    since = first.sections[0].items[0].sold_out_at
    second = menu_card_service.set_sold_out(item_id, True).unwrap()

    assert since is not None
    assert second.sections[0].items[0].sold_out_at == since
    assert _revision(card) == 2

    menu_card_service.set_sold_out(item_id, False).unwrap()
    menu_card_service.set_sold_out(item_id, False).unwrap()
    assert _revision(card) == 3


def test_move_item_at_the_edge_changes_nothing(admin_app, party):
    card = _create(party)
    items = card.sections[0].items

    menu_card_service.move_item(items[0].id, up=True).unwrap()
    menu_card_service.move_item(items[-1].id, up=False).unwrap()

    assert menu_card_service.find_card(card.id) == card


@pytest.mark.parametrize(
    ('source', 'target'),
    [(0, 1), (0, 3), (1, 2), (3, 0), (2, 1), (3, 2)],
)
def test_move_item_to_position(admin_app, party, source, target):
    card = _create(party)
    ids = [item.id for item in card.sections[0].items]
    expected = list(ids)
    expected.insert(target, expected.pop(source))

    changed = menu_card_service.move_item_to(ids[source], target).unwrap()

    assert [item.id for item in changed.sections[0].items] == expected
    assert menu_card_service.find_card(card.id) == changed
    assert changed.sections[1:] == card.sections[1:]
    assert changed.revision == 2


def test_move_item_to_its_position_changes_nothing(admin_app, party):
    card = _create(party)

    for position, item in enumerate(card.sections[0].items):
        result = menu_card_service.move_item_to(item.id, position)

        assert result.unwrap() == card
        assert not db.session().in_transaction()

    assert menu_card_service.find_card(card.id) == card


@pytest.mark.parametrize('position', [-1, None, 10**20])
def test_move_item_to_rejects_positions_out_of_range(
    admin_app, party, position
):
    card = _create(party)
    items = card.sections[0].items
    if position is None:
        position = len(items)

    result = menu_card_service.move_item_to(items[1].id, position)

    assert result == Err(menu_card_service.UNKNOWN_POSITION_ERROR)
    assert not db.session().in_transaction()
    assert menu_card_service.find_card(card.id) == card


def test_move_unknown_item_to_position_is_an_error(admin_app):
    result = menu_card_service.move_item_to(MenuItemID(generate_uuid7()), 0)

    assert result == Err(menu_card_service.UNKNOWN_ITEM_ERROR)
