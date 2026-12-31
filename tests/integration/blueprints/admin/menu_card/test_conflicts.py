import re

import pytest

from byceps.services.menu_card import (
    menu_card_image_service,
    menu_card_service,
)
from byceps.services.menu_card.blueprints.admin import views


BASE_URL = 'http://admin.acmecon.test/menu-cards'
NOTICE = 'Somebody else has saved a change in the meantime.'


@pytest.fixture()
def card(menu_party, make_card):
    return make_card(menu_party, template_key='catering')


@pytest.fixture()
def flashed(monkeypatch):
    """Collect the error messages that a view flashes."""
    messages: list[str] = []
    monkeypatch.setattr(views, 'flash_error', messages.append)
    return messages


def _item_form(card):
    item = card.sections[0].items[0]
    data = {'name': item.name, 'price': '0,50'}
    return (
        f'/{card.id}?item={item.id}',
        f'/items/{item.id}',
        data,
        {'price': '9,50'},
        {'remark': 'Neu'},
        lambda c: c.sections[0].items[0],
        'remark',
    )


def _section_form(card):
    section = card.sections[0]
    data = {
        'title': section.title,
        'kind': section.kind.value,
        'icon': section.icon.value if section.icon else '',
        'size_note': '',
        'deposit_note': '',
    }
    return (
        f'/{card.id}?section={section.id}',
        f'/sections/{section.id}',
        data,
        {'title': 'Erste'},
        {'size_note': 'Neu'},
        lambda c: c.sections[0],
        'size_note',
    )


def _head_form(card):
    data = {'title': card.title, 'theme': card.theme.value}
    return (
        f'/{card.id}?tab=head',
        f'/{card.id}/head',
        data,
        {'title': 'Erste'},
        {'notice': 'Neu'},
        lambda c: c,
        'notice',
    )


def _codes_form(card):
    numbers = [str(entry.code) for entry in card.codes]
    texts = [entry.text for entry in card.codes]
    return (
        f'/{card.id}/codes',
        f'/{card.id}/codes',
        {'code': numbers, 'text': texts},
        {'text': ['Erste', *texts[1:]]},
        {'text': [*texts[:-1], 'Neu']},
        lambda c: c,
        None,
    )


@pytest.mark.parametrize(
    'form', [_item_form, _section_form, _head_form, _codes_form]
)
def test_stale_form_is_refused_once(menu_admin_client, card, form):
    page, action, data, first, second, pick, field = form(card)
    loaded = _loaded(menu_admin_client, page)

    response = menu_admin_client.post(
        f'{BASE_URL}{action}', data={**data, **first, 'loaded': loaded}
    )
    assert response.status_code == 302
    after_first = menu_card_service.find_card(card.id)

    stale = {**data, **second, 'loaded': loaded}
    response = menu_admin_client.post(f'{BASE_URL}{action}', data=stale)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert NOTICE in body
    assert 'value="Neu"' in body
    assert menu_card_service.find_card(card.id) == after_first

    response = menu_admin_client.post(
        f'{BASE_URL}{action}', data={**stale, 'loaded': _find_loaded(body)}
    )
    assert response.status_code == 302
    saved = menu_card_service.find_card(card.id)
    if field:
        assert getattr(pick(saved), field) == 'Neu'
    else:
        assert saved.codes[-1].text == 'Neu'


def test_other_changes_give_no_conflict(menu_admin_client, card):
    page, action, data, first, _, pick, _ = _item_form(card)
    loaded = _loaded(menu_admin_client, page)
    item, other = card.sections[0].items[:2]

    menu_card_service.set_sold_out(item.id, True).unwrap()
    menu_card_service.move_item(other.id, up=True).unwrap()
    menu_card_service.delete_item(card.sections[0].items[2].id).unwrap()

    response = menu_admin_client.post(
        f'{BASE_URL}{action}', data={**data, **first, 'loaded': loaded}
    )

    assert response.status_code == 302


def test_invalid_input_does_not_accept_the_other_change(
    menu_admin_client, card
):
    page, action, data, first, second, _, _ = _item_form(card)
    loaded = _loaded(menu_admin_client, page)
    menu_admin_client.post(
        f'{BASE_URL}{action}', data={**data, **first, 'loaded': loaded}
    )

    response = menu_admin_client.post(
        f'{BASE_URL}{action}',
        data={**data, 'price': 'teuer', 'loaded': loaded},
    )

    assert _find_loaded(response.get_data(as_text=True)) == loaded


@pytest.mark.parametrize('action', ['delete', 'unpublish'])
def test_image_that_stays_is_named(
    menu_admin_client,
    card,
    flashed,
    menu_image_dir,
    monkeypatch,
    action,
):
    menu_card_service.set_published(card.id, True).unwrap()
    image = menu_image_dir(card.party_id) / f'{card.slug}.svg'
    assert image.exists()

    def fail(*args, **kwargs):
        raise PermissionError('menus')

    monkeypatch.setattr(menu_card_image_service, 'remove_files', fail)

    response = menu_admin_client.post(f'{BASE_URL}/{card.id}/{action}')

    assert response.status_code == 302
    assert image.exists()
    path = f'/data/parties/{card.party_id}/menus/{card.slug}.svg'
    assert len(flashed) == 1
    assert path in flashed[0]


@pytest.mark.parametrize('action', ['delete', 'unpublish'])
def test_removed_image_gives_no_error(menu_admin_client, card, flashed, action):
    menu_card_service.set_published(card.id, True).unwrap()

    menu_admin_client.post(f'{BASE_URL}/{card.id}/{action}')

    assert flashed == []


def _loaded(client, path) -> str:
    response = client.get(f'{BASE_URL}{path}')
    assert response.status_code == 200
    return _find_loaded(response.get_data(as_text=True))


def _find_loaded(body: str) -> str:
    match = re.search(r'name="loaded" value="([0-9a-f]+)"', body)
    assert match, 'The form carries no loaded values.'
    return match.group(1)
