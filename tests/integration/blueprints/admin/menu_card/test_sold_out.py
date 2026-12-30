import re

import pytest

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.models import MenuSectionKind


BASE_URL = 'http://admin.acmecon.test'


def test_report_and_take_back(menu_admin_client, menu_party, make_card):
    card = make_card(menu_party, 'Bar')
    card = _add_section(card, 'Drinks')
    card = _add_item(card.sections[0], 'Cola <b>')
    item = card.sections[0].items[0]
    menu_card_service.set_published(card.id, True).unwrap()
    page_url = _page_url(menu_party)
    anchor = f'#item-{item.id}'

    body = _get(menu_admin_client, page_url)
    assert 'name="next"' not in body
    assert 'data-mcs-search' in body
    assert f'id="item-{item.id}"' in body
    assert 'Cola &lt;b&gt;' in body
    assert f'action="/menu-cards/items/{item.id}/sold-out"' in body
    assert 'sold out since' not in body

    response = menu_admin_client.post(
        _item_url(item, 'sold-out'), data={'next': 'https://evil.example/'}
    )
    assert response.status_code == 302
    assert response.location.endswith(
        f'/menu-cards/parties/{menu_party.id}/sold-out{anchor}'
    )
    assert 'evil.example' not in response.location
    assert _find_item(card.id).sold_out_at is not None

    body = _get(menu_admin_client, page_url)
    assert f'action="/menu-cards/items/{item.id}/available"' in body
    assert 'sold out since' in body

    response = menu_admin_client.post(
        _item_url(item, 'available'), data={'next': 'editor'}
    )
    assert response.status_code == 302
    assert response.location.endswith(f'/menu-cards/{card.id}{anchor}')
    assert _find_item(card.id).sold_out_at is None

    for action in 'sold-out', 'available':
        url = f'{BASE_URL}/menu-cards/items/{card.id}/{action}'
        assert menu_admin_client.post(url).status_code == 404


def test_report_from_the_dialog_returns_to_the_overview(
    menu_admin_client, menu_party, make_card
):
    card = _make_published_card(menu_party, make_card, 'Cola "{x}" <b>')
    item = card.sections[0].items[0]
    overview = f'/menu-cards/parties/{menu_party.id}'

    for action, sold_out in ('sold-out', True), ('available', False):
        response = menu_admin_client.post(
            _item_url(item, action), data={'next': 'list'}
        )

        assert response.status_code == 302
        assert response.location.endswith(f'{overview}?dialog=sold-out')
        assert (_find_item(card.id).sold_out_at is not None) is sold_out


# fmt: off
@pytest.mark.parametrize(
    'next_value',
    [
        'https://evil.example/',
        '//evil.example/list',
        '/menu-cards/parties/other',
        'list?dialog=x',
        'LIST',
        'list\r\nLocation: https://evil.example/',
        '',
    ],
)
# fmt: on
def test_next_never_redirects_elsewhere(
    menu_admin_client, menu_party, make_card, next_value
):
    card = _make_published_card(menu_party, make_card, 'Cola')
    item = card.sections[0].items[0]

    response = menu_admin_client.post(
        _item_url(item, 'sold-out'), data={'next': next_value}
    )

    assert response.status_code == 302
    assert response.location.endswith(
        f'/menu-cards/parties/{menu_party.id}/sold-out#item-{item.id}'
    )
    assert 'evil.example' not in response.location


def test_overview_has_the_sold_out_dialog(
    menu_admin_client, menu_party, make_card
):
    card = _make_published_card(menu_party, make_card, 'Cola "{x}" <b>')
    item = card.sections[0].items[0]
    overview = f'{BASE_URL}/menu-cards/parties/{menu_party.id}'
    page_path = f'/menu-cards/parties/{menu_party.id}/sold-out'

    closed = _get(menu_admin_client, overview)
    opened = _get(menu_admin_client, f'{overview}?dialog=sold-out')

    assert ' open' not in _dialog_tag(closed)
    assert ' open' in _dialog_tag(opened)
    assert re.search(
        f'<a [^>]*href="{page_path}"[^>]*data-mca-open="mca-sold-out"', closed
    )
    dialog = opened[opened.index(_dialog_tag(opened)) :]
    dialog = dialog[: dialog.index('</dialog>')]
    assert f'data-mcs-return="/menu-cards/parties/{menu_party.id}' in dialog
    assert 'data-mcs-list' in dialog
    assert 'data-mcs-search' in dialog
    assert '<h3>Bar</h3>' in dialog
    assert 'Cola &#34;{x}&#34; &lt;b&gt;' in dialog
    assert f'action="/menu-cards/items/{item.id}/sold-out"' in dialog
    assert '<input type="hidden" name="next" value="list">' in dialog
    assert f'href="{page_path}"' in dialog
    assert 'data-mca-close' in dialog
    assert 'data-mcl-cards' in opened
    assert opened.index('behavior/menu_card_admin.js') < opened.index(
        'behavior/menu_card_sold_out.js'
    )


def test_drafts_are_not_listed(
    menu_admin_client, menu_brand, make_party, make_card
):
    party = make_party(menu_brand)
    other_party = make_party(menu_brand)

    published = make_card(party, 'Bar')
    published = _add_section(published, 'Drinks')
    published = _add_item(published.sections[0], 'Listed drink')
    published = _add_item(
        published.sections[0], 'Hidden drink', item_hidden=True
    )
    published = _add_section(published, 'Secret', hidden=True)
    _add_item(published.sections[1], 'Drink of a hidden section')
    published = _add_section(published, 'Extras', kind=MenuSectionKind.extras)
    _add_item(published.sections[2], 'Listed extra')

    draft = make_card(party, 'Draft menu')
    draft = _add_section(draft, 'Drinks')
    _add_item(draft.sections[0], 'Draft drink')

    foreign = make_card(other_party, 'Foreign menu')
    foreign = _add_section(foreign, 'Drinks')
    _add_item(foreign.sections[0], 'Foreign drink')

    empty = make_card(party, 'Empty menu')

    for card in published, foreign, empty:
        menu_card_service.set_published(card.id, True).unwrap()

    body = _get(menu_admin_client, _page_url(party))

    assert '<h2>Bar</h2>' in body
    assert 'Listed drink' in body
    assert 'Listed extra' in body
    for absent in (
        'Hidden drink',
        'Drink of a hidden section',
        'Draft menu',
        'Draft drink',
        'Foreign drink',
        'Empty menu',
    ):
        assert absent not in body


def test_party_without_published_menu_shows_a_note(
    menu_admin_client, menu_party
):
    body = _get(menu_admin_client, _page_url(menu_party))

    assert 'No published menu has entries yet.' in body
    assert 'data-mcs-search' not in body


def _make_published_card(party, make_card, item_name):
    card = make_card(party, 'Bar')
    card = _add_section(card, 'Drinks')
    card = _add_item(card.sections[0], item_name)
    return menu_card_service.set_published(card.id, True).unwrap()


def _dialog_tag(body) -> str:
    return re.search('<dialog [^>]*id="mca-sold-out"[^>]*>', body)[0]


def _add_section(card, title, *, kind=MenuSectionKind.list, hidden=False):
    return menu_card_service.add_section(
        card.id,
        title=title,
        kind=kind,
        icon=None,
        size_note='',
        deposit_note='',
        has_deposit=False,
        hidden=hidden,
    ).unwrap()


def _add_item(section, name, *, item_hidden=False):
    return menu_card_service.add_item(
        section.id,
        name=name,
        description='',
        price='1,00',
        remark='',
        is_virgin=False,
        is_vegan=False,
        has_deposit=False,
        codes=[],
        hidden=item_hidden,
    ).unwrap()


def _find_item(card_id):
    return menu_card_service.find_card(card_id).sections[0].items[0]


def _page_url(party) -> str:
    return f'{BASE_URL}/menu-cards/parties/{party.id}/sold-out'


def _item_url(item, action) -> str:
    return f'{BASE_URL}/menu-cards/items/{item.id}/{action}'


def _get(client, url) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)
