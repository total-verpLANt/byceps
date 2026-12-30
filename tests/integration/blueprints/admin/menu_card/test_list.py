from pathlib import Path
import re

import pytest

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.menu_card_templates import TEMPLATES

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test'

_ICONS = Path(__file__).parents[5] / 'byceps' / 'static' / 'style' / 'icons.svg'


def test_create_copy_publish_delete(
    menu_admin_client, menu_brand, make_party, make_site_for
):
    old_party = make_party(menu_brand)
    party = make_party(menu_brand)
    site = make_site_for(party)

    response = menu_admin_client.post(
        _list_url(old_party), data={'title': 'Bar', 'template': ''}
    )
    assert response.status_code == 302
    [source] = menu_card_service.get_cards_for_party(old_party.id)
    assert response.location.endswith(f'/menu-cards/{source.id}')

    response = menu_admin_client.post(
        _list_url(old_party), data={'title': '', 'template': 'catering'}
    )
    assert response.status_code == 302

    response = menu_admin_client.post(
        f'{_list_url(party)}/copy',
        data={'source_party_id': old_party.id, 'card_id': [str(source.id)]},
    )
    assert response.status_code == 302
    [card] = menu_card_service.get_cards_for_party(party.id)
    assert (card.title, card.published) == ('Bar', False)

    screen_url = f'https://{site.server_name}/menu/screens/{card.slug}'
    body = _get(menu_admin_client, _list_url(party))
    assert screen_url not in body
    assert 'Publish to enable screens' in body
    assert 'class="mce-status mce-status-off">' in body
    for asset in (
        'style/menu_card_admin.css',
        'style/menu_card_editor.css',
        'style/menu_card_list.css',
        'style/menu_card_sold_out.css',
        'behavior/menu_card_admin.js',
        'behavior/menu_card_sold_out.js',
    ):
        assert asset in body

    response = menu_admin_client.post(
        f'{BASE_URL}/menu-cards/{card.id}/publish', data={'back': 'list'}
    )
    assert response.status_code == 302
    assert response.location.endswith(f'/menu-cards/parties/{party.id}')
    assert menu_card_service.find_card(card.id).published

    body = _get(menu_admin_client, _list_url(party))
    assert f'{screen_url}/landscape' in body
    assert f'{screen_url}/portrait' in body
    assert 'Publish to enable screens' not in body
    assert 'class="mce-status">' in body
    assert 'class="mce-status mce-status-off">' not in body
    assert f'/menu-cards/{card.id}/unpublish' in body

    response = menu_admin_client.post(
        f'{BASE_URL}/menu-cards/{card.id}/unpublish'
    )
    assert response.location.endswith(f'/menu-cards/{card.id}')
    assert not menu_card_service.find_card(card.id).published

    body = _get(menu_admin_client, f'{_list_url(party)}?delete={card.id}')
    assert 'Delete the menu "Bar"?</h2>' in body
    assert f'data-mca-focus="#card-{card.id} summary"' in body
    assert f'/menu-cards/{card.id}/delete' in body
    assert menu_card_service.find_card(card.id) is not None

    response = menu_admin_client.post(f'{BASE_URL}/menu-cards/{card.id}/delete')
    assert response.status_code == 302
    assert response.location.endswith(f'/menu-cards/parties/{party.id}')
    assert menu_card_service.find_card(card.id) is None


def test_empty_state_offers_copy_and_new(
    menu_admin_client, menu_brand, make_party, make_card
):
    party = make_party(menu_brand)

    body = _get(menu_admin_client, _list_url(party))
    assert 'class="mce-panel mcl-empty"' in body
    assert 'data-mca-open="mca-new"' in body
    assert 'data-mca-open="mca-copy"' not in body

    old_party = make_party(menu_brand)
    make_card(old_party, 'Old bar')

    body = _get(menu_admin_client, _list_url(party))
    assert 'class="mce-panel mcl-empty"' in body
    assert 'data-mca-open="mca-new"' in body
    assert 'data-mca-open="mca-copy"' in body


def test_dialogs_render_open_without_javascript(
    menu_admin_client, menu_brand, make_party, make_card
):
    party = make_party(menu_brand)
    first = make_party(menu_brand)
    second = make_party(menu_brand)
    first_card = make_card(first, 'First')
    second_card = make_card(second, 'Second')

    body = _get(menu_admin_client, f'{_list_url(party)}?dialog=new')
    assert 'aria-labelledby="mca-new-title" open>' in body
    assert 'aria-labelledby="mca-copy-title">' in body

    for source, card, other in (
        (first, first_card, second_card),
        (second, second_card, first_card),
    ):
        body = _get(
            menu_admin_client,
            f'{_list_url(party)}?dialog=copy&source={source.id}',
        )
        assert 'aria-labelledby="mca-copy-title" open>' in body
        assert f'value="{card.id}" checked' in body
        assert str(other.id) not in body


def test_cards_show_counts_icons_and_actions(
    menu_admin_client, menu_party, make_card
):
    cards = [
        make_card(menu_party, '', 'pizza'),
        make_card(menu_party, '', 'cocktails'),
        make_card(menu_party, '', 'catering'),
        make_card(menu_party, 'Bar'),
    ]
    menu_card_service.set_published(cards[0].id, True).unwrap()
    item = cards[0].sections[0].items[0]
    menu_card_service.set_sold_out(item.id, True).unwrap()

    body = _get(menu_admin_client, _list_url(menu_party))

    articles = _articles(body)
    assert len(articles) == 4
    for card, icon in zip(
        cards, ['pizza', 'drink', 'cup', 'list'], strict=True
    ):
        article = articles[str(card.id)]
        count = sum(len(section.items) for section in card.sections)
        noun = 'entry' if count == 1 else 'entries'
        assert f'mce-svg-{icon}"' in article.split('mcl-name')[0]
        assert f'<b>{count}</b> {noun}' in article
        assert f'href="/menu-cards/{card.id}"' in article
        assert f'href="/menu-cards/{card.id}/print"' in article
        assert f'?delete={card.id}"' in article
        assert 'Changed today at ' in article
    assert 'class="mcl-some-out"><b>1</b>' in articles[str(cards[0].id)]
    assert '<b>0</b>' in articles[str(cards[1].id)]
    assert 'mcl-some-out' not in articles[str(cards[1].id)]


def test_party_without_a_site_has_no_screen_addresses(
    menu_admin_client, menu_party, make_card
):
    card = make_card(menu_party)

    for published in False, True:
        menu_card_service.set_published(card.id, published).unwrap()

        body = _get(menu_admin_client, _list_url(menu_party))

        assert 'there are no screen addresses' in body
        assert '/menu/screens/' not in body
        assert 'Publish to enable screens' not in body


def test_titles_are_escaped(menu_admin_client, menu_party, make_card):
    card = make_card(menu_party, '<i>"A" {x}')
    escaped = '&lt;i&gt;&#34;A&#34; {x}'

    body = _get(menu_admin_client, f'{_list_url(menu_party)}?delete={card.id}')

    assert '<i>' not in body
    assert f'>{escaped}</a></h2>' in body
    assert f'Delete the menu "{escaped}"?</h2>' in body


@pytest.mark.parametrize('dialog', ['new', 'copy', 'sold-out'])
def test_only_the_requested_dialog_is_open(
    menu_admin_client, menu_brand, make_party, make_card, dialog
):
    make_card(make_party(menu_brand))
    party = make_party(menu_brand)

    body = _get(menu_admin_client, f'{_list_url(party)}?dialog={dialog}')

    opened = re.findall(r'<dialog[^>]* id="mca-([\w-]+)"[^>]* open', body)
    assert opened == [dialog]


def test_new_menu_offers_the_templates_with_their_size(
    menu_admin_client, menu_party
):
    body = _get(menu_admin_client, _list_url(menu_party))

    for key, template in TEMPLATES.items():
        count = sum(len(section.items) for section in template.sections)
        assert (
            f'<option value="{key}">{template.title} · {count} entries</option>'
        ) in body.replace('&amp;', '&')


def test_failed_create_keeps_the_input(menu_admin_client, menu_party):
    response = menu_admin_client.post(
        _list_url(menu_party), data={'title': 'x' * 41, 'template': 'pizza'}
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert f'value="{"x" * 41}"' in body
    assert 'value="pizza" selected' in body
    assert 'id="mca-new-error"' in body
    assert 'aria-labelledby="mca-new-title" open>' in body
    assert menu_card_service.get_cards_for_party(menu_party.id) == []


@pytest.mark.parametrize(
    'case', ['other brand', 'foreign card', 'bad card ID', 'nothing selected']
)
def test_failed_copy_changes_nothing(
    menu_admin_client,
    menu_brand,
    make_brand,
    make_party,
    make_card,
    case,
):
    party = make_party(menu_brand)
    source = make_party(menu_brand)
    card = make_card(source)
    foreign_party = make_party(make_brand())
    foreign_card = make_card(foreign_party)

    source_id, card_ids = {
        'other brand': (foreign_party.id, [str(foreign_card.id)]),
        'foreign card': (source.id, [str(foreign_card.id)]),
        'bad card ID': (source.id, ['nonsense']),
        'nothing selected': (source.id, []),
    }[case]

    response = menu_admin_client.post(
        f'{_list_url(party)}/copy',
        data={'source_party_id': source_id, 'card_id': card_ids},
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'aria-labelledby="mca-copy-title" open>' in body
    assert 'class="mca-error" role="alert"' in body
    assert str(foreign_card.id) not in body
    assert str(card.id) in body
    assert menu_card_service.get_cards_for_party(party.id) == []


@pytest.mark.parametrize('action', ['publish', 'unpublish', 'delete'])
def test_actions_on_unknown_menus_give_404(menu_admin_client, action):
    url = f'{BASE_URL}/menu-cards/00000000-0000-0000-0000-000000000000/{action}'

    assert menu_admin_client.post(url).status_code == 404


def test_more_page_shows_menus_only_with_the_permission(
    admin_app, make_client, make_admin, menu_admin_client, menu_party
):
    other_admin = make_admin({'admin.access', 'party.view'})
    log_in_user(other_admin.id)
    other_client = make_client(admin_app, user_id=other_admin.id)
    more_url = f'{BASE_URL}/more/parties/{menu_party.id}'
    link = f'href="/menu-cards/parties/{menu_party.id}"'

    assert link in _get(menu_admin_client, more_url)
    assert link not in _get(other_client, more_url)


def test_more_page_shows_an_icon_that_exists(menu_admin_client, menu_party):
    html = _get(menu_admin_client, f'{BASE_URL}/more/parties/{menu_party.id}')

    entry = html[html.index(f'"/menu-cards/parties/{menu_party.id}"') :]
    [icon] = re.findall(r'icons\.svg[^"#]*#([\w-]+)', entry.split('</a>')[0])[
        :1
    ]
    assert f'id="{icon}"' in _ICONS.read_text()


def _list_url(party) -> str:
    return f'{BASE_URL}/menu-cards/parties/{party.id}'


def _articles(body) -> dict[str, str]:
    return dict(
        re.findall(
            r'<article [^>]*id="card-([^"]+)"(.*?)</article>', body, re.S
        )
    )


def _get(client, url) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize('path', ['', '/sold-out'])
def test_nul_in_the_party_id_gives_404(menu_admin_client, path):
    url = f'{BASE_URL}/menu-cards/parties/a%00b{path}'

    assert menu_admin_client.get(url).status_code == 404
