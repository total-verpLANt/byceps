from collections import Counter
from decimal import Decimal
from html.parser import HTMLParser

from flask_babel import get_locale
import pytest

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.blueprints.admin import editor_views


BASE_URL = 'http://admin.acmecon.test/menu-cards'
UNKNOWN_ID = '00000000-0000-0000-0000-000000000000'

SECTION_DATA = {
    'title': 'Drinks',
    'kind': 'list',
    'icon': '',
    'size_note': '',
    'deposit_note': '',
}


@pytest.fixture()
def card(menu_party, make_card):
    return make_card(menu_party, template_key='catering')


def test_item_form_keeps_input_after_an_error(menu_admin_client, card):
    item = card.sections[0].items[2]

    response = menu_admin_client.post(
        f'{BASE_URL}/items/{item.id}',
        data={
            'name': 'Sprudel <b>',
            'description': 'Frisch',
            'price': 'teuer',
            'remark': '',
            'is_vegan': 'on',
            'code': ['6'],
        },
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'value="Sprudel &lt;b&gt;"' in body
    assert 'value="Frisch"' in body
    assert 'value="teuer" aria-invalid="true"' in body
    assert 'aria-describedby="mce-price-error"' in body
    assert 'id="mce-price-error"' in body
    assert 'name="is_vegan" checked' in body
    assert 'name="code" value="6" checked' in body
    assert menu_card_service.find_card(card.id) == card


@pytest.mark.parametrize(
    'data',
    [
        {},
        {'name': 'A', 'price': '1', 'code': 'x'},
        {'name': 'A', 'price': '1', 'code': '9' * 5000},
        {'name': 'A', 'price': '1', 'code': '99'},
        {'name': 'A\x00', 'price': '1'},
    ],
)
def test_hostile_item_input_changes_nothing(menu_admin_client, card, data):
    section = card.sections[0]

    response = menu_admin_client.post(
        f'{BASE_URL}/sections/{section.id}/items', data=data
    )

    assert response.status_code == 200
    assert 'class="mce-form"' in response.get_data(as_text=True)
    assert menu_card_service.find_card(card.id) == card


def test_repeated_item_fields_save_the_first_value(menu_admin_client, card):
    section = card.sections[0]

    response = menu_admin_client.post(
        f'{BASE_URL}/sections/{section.id}/items',
        data={'name': ['a', 'b'], 'price': ['1', '2']},
    )

    assert response.status_code == 302
    item = menu_card_service.find_card(card.id).sections[0].items[-1]
    assert (item.name, item.price) == ('a', 1)


@pytest.mark.parametrize(
    ('url', 'data', 'field'),
    [
        ('head', {'title': 'Bar'}, 'mce-theme'),
        ('head', {'title': '', 'theme': 'blue'}, 'mce-title'),
        ('head', {'title': 'Bar', 'theme': 'pink'}, 'mce-theme'),
        ('sections', dict(SECTION_DATA, kind='nope'), 'mce-kind'),
        ('sections', dict(SECTION_DATA, icon='nope'), 'mce-icon'),
        ('sections', dict(SECTION_DATA, title='x' * 31), 'mce-section-title'),
    ],
)
def test_invalid_head_and_section_input(
    menu_admin_client, card, url, data, field
):
    response = menu_admin_client.post(f'{BASE_URL}/{card.id}/{url}', data=data)

    assert response.status_code == 200
    assert f'id="{field}-error"' in response.get_data(as_text=True)
    assert menu_card_service.find_card(card.id) == card


def test_section_and_item_changes(menu_admin_client, card):
    response = menu_admin_client.post(
        f'{BASE_URL}/{card.id}/head',
        data={
            'title': 'Kantine',
            'ribbon_text': 'Hunger?',
            'theme': 'red',
            'compact_header': 'on',
            'legend_for_extras': 'on',
            'notice': 'Nur bar',
        },
    )
    assert response.location.endswith(f'/menu-cards/{card.id}?tab=head')
    changed = menu_card_service.find_card(card.id)
    assert (changed.title, changed.theme.value) == ('Kantine', 'red')
    assert (changed.compact_header, changed.notice) == (True, 'Nur bar')
    assert changed.legend_for_extras is True

    response = menu_admin_client.post(
        f'{BASE_URL}/{card.id}/sections',
        data=dict(SECTION_DATA, title='Neu', icon='shot', has_deposit='on'),
    )
    section = menu_card_service.find_card(card.id).sections[-1]
    assert response.location.endswith(f'#section-{section.id}')
    assert (section.title, section.icon.value) == ('Neu', 'shot')
    assert section.has_deposit

    response = menu_admin_client.post(
        f'{BASE_URL}/sections/{section.id}', data=SECTION_DATA
    )
    assert response.status_code == 302

    for name, price in ('Eins', '1,50'), ('Zwei', '2'):
        response = menu_admin_client.post(
            f'{BASE_URL}/sections/{section.id}/items',
            data={'name': name, 'price': price, 'code': '6'},
        )
    section = menu_card_service.find_card(card.id).sections[-1]
    first, second = section.items
    assert response.location.endswith(f'#item-{second.id}')
    assert (section.title, first.price, first.codes) == (
        'Drinks',
        Decimal('1.50'),
        (6,),
    )

    response = menu_admin_client.post(f'{BASE_URL}/items/{second.id}/up')
    assert response.location.endswith(f'#item-{second.id}')
    menu_admin_client.post(f'{BASE_URL}/sections/{section.id}/up')
    moved = menu_card_service.find_card(card.id).sections[-2]
    assert [item.name for item in moved.items] == ['Zwei', 'Eins']
    menu_admin_client.post(f'{BASE_URL}/sections/{section.id}/down')

    response = menu_admin_client.post(f'{BASE_URL}/items/{first.id}/delete')
    assert response.location.endswith(f'#section-{section.id}')
    section = menu_card_service.find_card(card.id).sections[-1]
    assert [item.name for item in section.items] == ['Zwei']

    body = _get(menu_admin_client, f'/{card.id}?delete_section={section.id}')
    assert f'/sections/{section.id}/delete' in body
    assert body.count('data-mca-back>') == 1
    assert len(menu_card_service.find_card(card.id).sections) == 3

    menu_admin_client.post(f'{BASE_URL}/sections/{section.id}/delete')
    assert len(menu_card_service.find_card(card.id).sections) == 2


def test_editor_opens_one_form_and_shows_the_preview(menu_admin_client, card):
    section = card.sections[0]
    item = section.items[0]

    body = _get(menu_admin_client, f'/{card.id}')
    assert 'class="mce-form"' not in body
    assert f'src="/menu-cards/{card.id}/preview/poster"' in body
    assert 'class="mce-fit mce-fit-ok"' in body
    assert 'name="next" value="editor"' in body

    for query, focus in (
        (f'item={item.id}', f'#item-{item.id} .mce-edit'),
        (
            f'section={section.id}',
            f'#section-{section.id} .mce-section-head summary',
        ),
        (f'add={section.id}', f'#section-{section.id} .mce-section-head > a'),
        ('add=section', '#mce-add-section'),
    ):
        body = _get(menu_admin_client, f'/{card.id}?{query}')
        assert body.count('class="mce-form"') == 1
        assert f'data-mca-focus="{focus.replace(">", "&gt;")}"' in body
        # The script leaves the URL of the form through this link.
        assert body.count('data-mca-back>') == 1

    body = _get(menu_admin_client, f'/{card.id}?view=landscape')
    assert f'src="/menu-cards/{card.id}/preview/landscape"' in body

    poster = _get(menu_admin_client, f'/{card.id}/preview/poster')
    assert 'mc-poster' in poster
    assert 'mc-fit' in poster
    assert 'page-layout' not in poster
    landscape = _get(menu_admin_client, f'/{card.id}/preview/landscape')
    assert 'mc-landscape' in landscape

    body = _get(menu_admin_client, f'/{card.id}?view=portrait')
    assert f'src="/menu-cards/{card.id}/preview/portrait"' in body
    portrait = _get(menu_admin_client, f'/{card.id}/preview/portrait')
    assert 'mc-poster' in portrait
    assert '--page-height:4409' in portrait


def test_editor_shows_the_page_counts_of_a_long_menu(menu_admin_client, card):
    body = _get(menu_admin_client, f'/{card.id}')
    assert 'class="mce-fit mce-fit-info"' not in body

    _add_items(card.sections[0].id, 40, name='Noch ein Getränk')

    body = _get(menu_admin_client, f'/{card.id}')
    assert body.count('class="mce-fit mce-fit-info"') == 3
    assert 'class="mce-fit mce-fit-ok"' not in body
    assert 'class="mce-fit mce-fit-warning"' not in body
    for view in 'poster', 'landscape', 'portrait':
        preview = _get(menu_admin_client, f'/{card.id}/preview/{view}')
        assert preview.count('<main') > 1
        assert 'mc-scroll' in preview
        assert 'overflow: hidden' not in preview


def test_editor_warns_if_the_menu_does_not_fit(
    menu_admin_client, menu_party, make_card
):
    card = make_card(menu_party, template_key='pizza')
    extras = card.sections[1]
    _add_items(extras.id, 46, name='Sehr lange Zutat mit vielen Worten ' * 2)

    body = _get(menu_admin_client, f'/{card.id}')

    assert 'class="mce-fit mce-fit-warning"' in body
    assert 'class="mce-fit mce-fit-ok"' not in body
    assert 'There is no room for ' in body


@pytest.mark.parametrize('paper', ['a4', 'a3'])
def test_print_page_holds_one_sheet_per_page(menu_admin_client, card, paper):
    one = _get(menu_admin_client, f'/{card.id}/print?paper={paper}')
    assert one.count('<main') == 1
    assert 'mc-page-number' not in one
    assert 'mce-sheets' not in one

    _add_items(card.sections[0].id, 40, name='Noch ein Getränk')

    body = _get(menu_admin_client, f'/{card.id}/print?paper={paper}')
    count = body.count('<main')
    assert count > 1
    assert 'mce-sheets' in body
    assert body.count(f'mc-paper-{paper}') >= count
    for number in range(1, count + 1):
        assert f'>{number}/{count}</p>' in body
        assert f'href="#mc-arc-{card.id}-{number}"' in body
    assert body.count('Noch ein Getränk') == 40


def test_code_legend(menu_admin_client, card):
    codes = [str(entry.code) for entry in card.codes]
    texts = [entry.text for entry in card.codes]
    url = f'{BASE_URL}/{card.id}/codes'

    body = _get(menu_admin_client, f'/{card.id}/codes')
    assert f'value="{texts[0]}"' in body

    response = menu_admin_client.post(
        url, data={'code': codes + ['x'], 'text': texts + ['Nuss']}
    )
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert f'id="mce-code-{len(codes)}-error"' in body
    assert 'value="Nuss"' in body

    response = menu_admin_client.post(url, data={'code': '', 'text': ''})
    assert response.status_code == 200
    assert 'class="mca-error" role="alert"' in response.get_data(as_text=True)
    assert menu_card_service.find_card(card.id) == card

    response = menu_admin_client.post(
        url, data={'code': codes + ['42', ''], 'text': texts + ['Nuss', '']}
    )
    assert response.status_code == 302
    assert response.location.endswith(f'/menu-cards/{card.id}/codes')
    assert menu_card_service.find_card(card.id).codes[-1].text == 'Nuss'


@pytest.mark.parametrize(
    ('query', 'paper', 'page_size'),
    [
        ('', 'a4', 'A4'),
        ('?paper=a4', 'a4', 'A4'),
        ('?paper=a3', 'a3', 'A3'),
        ('?paper=%22%3Cx', 'a4', 'A4'),
    ],
)
def test_print_page_sets_the_paper_size(
    menu_admin_client, card, query, paper, page_size
):
    menu_card_service.set_sold_out(card.sections[0].items[0].id, True).unwrap()

    body = _get(menu_admin_client, f'/{card.id}/print{query}')

    assert f'mc-paper-{paper}' in body
    assert f'@page {{ size: {page_size}; margin: 0; }}' in body
    assert 'onclick="window.print()"' in body
    assert 'Sold out is not printed.' in body
    assert 'mc-sold-out' not in body
    assert 'page-layout' not in body


@pytest.mark.parametrize('path', ['print', 'preview/poster'])
def test_card_page_is_german_for_an_english_browser(
    menu_admin_client, card, monkeypatch, path
):
    locales = []
    monkeypatch.setattr(
        editor_views,
        'render_template',
        lambda *args, **kwargs: locales.append(str(get_locale())) or '',
    )

    response = menu_admin_client.get(
        f'{BASE_URL}/{card.id}/{path}', headers={'Accept-Language': 'en'}
    )

    assert response.status_code == 200
    assert locales == ['de']


def test_unknown_ids_give_404(menu_admin_client, card, menu_party, make_card):
    other = make_card(menu_party, 'Other', 'pizza')
    foreign_section = other.sections[0]
    foreign_item = foreign_section.items[0]

    gets = [
        f'/{UNKNOWN_ID}',
        f'/{UNKNOWN_ID}/codes',
        f'/{UNKNOWN_ID}/print',
        f'/{UNKNOWN_ID}/preview/poster',
        f'/{card.id}/preview/square',
        f'/{card.id}?item={foreign_item.id}',
        f'/{card.id}?item=nonsense',
        f'/{card.id}?section={foreign_section.id}',
        f'/{card.id}?add={foreign_section.id}',
        f'/{card.id}?delete_section={foreign_section.id}',
    ]
    for path in gets:
        assert menu_admin_client.get(BASE_URL + path).status_code == 404, path

    posts = [
        f'/{UNKNOWN_ID}/head',
        f'/{UNKNOWN_ID}/codes',
        f'/{UNKNOWN_ID}/sections',
        f'/sections/{UNKNOWN_ID}',
        f'/sections/{UNKNOWN_ID}/items',
        *(f'/sections/{UNKNOWN_ID}/{a}' for a in ('delete', 'up', 'down')),
        f'/items/{UNKNOWN_ID}',
        *(f'/items/{UNKNOWN_ID}/{a}' for a in ('delete', 'up', 'down')),
    ]
    for path in posts:
        assert menu_admin_client.post(BASE_URL + path).status_code == 404, path


@pytest.mark.parametrize(
    ('change', 'advice'),
    [
        ('title', 'Shorten the section title or the deposit note by about '),
        ('notice', 'Shorten the notice on the menu by about '),
        ('remark', 'Shorten the remark by about '),
    ],
)
def test_editor_names_the_text_that_is_too_long(
    menu_admin_client, card, change, advice
):
    section = card.sections[0]
    if change == 'title':
        data = dict(SECTION_DATA, title='W' * 30)
        url = f'{BASE_URL}/sections/{section.id}'
    elif change == 'notice':
        data = {'title': 'Bar', 'theme': 'blue', 'notice': 'W' * 80}
        url = f'{BASE_URL}/{card.id}/head'
    else:
        item = section.items[0]
        data = {
            'name': item.name,
            'price': '1',
            'description': 'Tomatensauce, Käse, Zwiebeln, Paprika, Mais',
            'remark': 'W' * 30,
        }
        url = f'{BASE_URL}/items/{item.id}'
    assert menu_admin_client.post(url, data=data).status_code == 302

    body = _get(menu_admin_client, f'/{card.id}')

    assert 'class="mce-fit mce-fit-warning"' in body
    assert advice in body
    assert 'is too long for the line.' in body


def test_item_form_of_extras_has_the_markers_but_no_remark(
    menu_admin_client, menu_party, make_card
):
    card = make_card(menu_party, template_key='pizza')
    pizza, extras = card.sections
    item = extras.items[0]

    body = _get(menu_admin_client, f'/{card.id}?add={pizza.id}')
    assert 'name="remark"' in body

    for query in f'add={extras.id}', f'item={item.id}':
        body = _get(menu_admin_client, f'/{card.id}?{query}')
        assert 'name="remark"' not in body
        for field in 'is_virgin', 'is_vegan', 'has_deposit', 'hidden':
            assert f'name="{field}"' in body

    response = menu_admin_client.post(
        f'{BASE_URL}/items/{item.id}',
        data={
            'name': 'Oliven',
            'price': '2',
            'is_vegan': 'on',
            'has_deposit': 'on',
        },
    )

    assert response.status_code == 302
    saved = menu_card_service.find_card(card.id).sections[1].items[0]
    assert (saved.name, saved.price, saved.has_deposit) == ('Oliven', 2, True)
    assert (saved.remark, saved.is_virgin, saved.is_vegan) == ('', False, True)


def test_legend_setting_is_offered_only_with_extras(
    menu_admin_client, menu_party, make_card
):
    for key, offered in ('pizza', True), ('catering', False):
        card = make_card(menu_party, template_key=key)

        body = _get(menu_admin_client, f'/{card.id}?tab=head')

        assert ('name="legend_for_extras"' in body) is offered


@pytest.mark.parametrize(
    ('path', 'current', 'field'),
    [
        ('', '', 'data-mce-position-url'),
        ('?tab=nonsense', '', 'data-mce-position-url'),
        ('?tab=head', '?tab=head', 'name="ribbon_text"'),
        ('/codes', '/codes', 'class="mce-codes"'),
    ],
)
def test_editor_shows_one_tab_and_counts_the_entries(
    menu_admin_client, card, path, current, field
):
    body = _get(menu_admin_client, f'/{card.id}{path}')

    page = _parse_page(body)
    [link] = [a for _, a, _ in page.elements if 'aria-current' in a]
    assert link['href'] == f'/menu-cards/{card.id}{current}'
    count = sum(len(section.items) for section in card.sections)
    assert f'<span class="mce-count">{count}</span></a>' in body
    for other in (
        'data-mce-position-url',
        'name="ribbon_text"',
        'class="mce-codes"',
    ):
        assert (other in body) is (other == field)


def test_editor_has_no_duplicate_ids_and_no_nested_forms(
    menu_admin_client, card
):
    menu_card_service.set_published(card.id, True).unwrap()
    section = card.sections[0]
    item = section.items[0]
    paths = [
        '',
        '?tab=head',
        '/codes',
        f'?item={item.id}',
        f'?section={section.id}',
        f'?add={section.id}',
        '?add=section',
        f'?delete_section={section.id}',
    ]
    bodies = [_get(menu_admin_client, f'/{card.id}{path}') for path in paths]
    for url, data in (
        (f'items/{item.id}', {'name': '', 'price': 'teuer'}),
        (f'sections/{section.id}', {'title': '', 'kind': 'x', 'icon': 'x'}),
        (f'{card.id}/head', {'title': '', 'theme': 'pink'}),
        (f'{card.id}/codes', {'code': ['x', '6'], 'text': ['', 'A']}),
    ):
        response = menu_admin_client.post(f'{BASE_URL}/{url}', data=data)
        assert response.status_code == 200
        bodies.append(response.get_data(as_text=True))

    for body in bodies:
        page = _parse_page(body)
        ids = Counter(a['id'] for _, a, _ in page.elements if 'id' in a)
        assert [i for i, count in ids.items() if count > 1] == []
        assert {'mce-image-1', 'mce-embed-1'} <= set(ids)
        for tag, _, inside in page.elements:
            assert tag != 'form' or 'form' not in inside


def test_popover_menus_hold_the_forms(menu_admin_client, card):
    section = card.sections[0]
    first, second = section.items[0], section.items[1]
    menu_card_service.set_sold_out(second.id, True).unwrap()

    page = _parse_page(_get(menu_admin_client, f'/{card.id}'))

    actions = {
        a['action']
        for tag, a, inside in page.elements
        if tag == 'form' and 'details.mce-menu' in inside
    }
    expected = {
        f'{card.id}/publish',
        f'sections/{section.id}/up',
        f'sections/{section.id}/down',
        f'items/{first.id}/up',
        f'items/{first.id}/down',
        f'items/{first.id}/sold-out',
        f'items/{second.id}/available',
    }
    assert {f'/menu-cards/{path}' for path in expected} <= actions
    for item in first, second:
        [row] = [
            a for _, a, _ in page.elements if a.get('id') == f'item-{item.id}'
        ]
        assert row['data-mce-position-url'] == (
            f'/menu-cards/items/{item.id}/position'
        )


def test_every_preview_shows_sold_out_but_the_print_never_does(
    menu_admin_client, menu_party, make_card
):
    card = make_card(menu_party, template_key='pizza')
    pizza, extras = card.sections
    items = pizza.items[0], extras.items[0]
    previews = [
        f'/{card.id}/preview/{view}'
        for view in ('poster', 'landscape', 'portrait')
    ]
    prints = [f'/{card.id}/print?paper={paper}' for paper in ('a4', 'a3')]

    for item in items:
        menu_card_service.set_sold_out(item.id, True).unwrap()

        for path in previews:
            body = _get(menu_admin_client, path)
            assert (
                body.count('class="mc-sold-out"')
                + body.count('class="mc-item mc-sold-out"')
                == 1
            ), path
        for path in prints:
            assert 'mc-sold-out' not in _get(menu_admin_client, path), path

        menu_card_service.set_sold_out(item.id, False).unwrap()

        for path in previews:
            assert 'mc-sold-out' not in _get(menu_admin_client, path), path


@pytest.mark.parametrize('section_index', [0, 1])
def test_editor_notes_that_sold_out_is_not_printed(
    menu_admin_client, menu_party, make_card, section_index
):
    card = make_card(menu_party, template_key='pizza')
    section = card.sections[section_index]
    item = section.items[0]
    note = 'Sold out is not printed.'

    def find_note(query=''):
        page = _parse_page(_get(menu_admin_client, f'/{card.id}{query}'))
        return [a for _, a, _ in page.elements if 'data-mce-poster-note' in a]

    assert find_note() == []

    menu_card_service.set_sold_out(item.id, True).unwrap()

    assert note in _get(menu_admin_client, f'/{card.id}')
    [shown] = find_note()
    assert 'hidden' not in shown
    for view in 'landscape', 'portrait':
        # Present for the script, which shows it on a switch to the poster.
        [other] = find_note(f'?view={view}')
        assert 'hidden' in other

    menu_card_service.set_sold_out(item.id, False).unwrap()
    assert find_note() == []
    menu_card_service.set_sold_out(item.id, True).unwrap()

    fields = {
        'name': item.name,
        'description': item.description,
        'price': item.price,
        'remark': item.remark,
        'is_virgin': item.is_virgin,
        'is_vegan': item.is_vegan,
        'has_deposit': item.has_deposit,
        'codes': list(item.codes),
    }
    fields['price'] = str(item.price)
    menu_card_service.update_item(item.id, hidden=True, **fields).unwrap()
    assert find_note() == []
    menu_card_service.update_item(item.id, hidden=False, **fields).unwrap()
    assert len(find_note()) == 1

    menu_card_service.update_section(
        section.id,
        title=section.title,
        kind=section.kind,
        icon=section.icon,
        size_note=section.size_note,
        deposit_note=section.deposit_note,
        has_deposit=section.has_deposit,
        hidden=True,
    ).unwrap()
    assert find_note() == []


def test_status_menu_links_to_the_website_of_a_published_menu(
    menu_admin_client, menu_party, make_card, make_site_for
):
    without_site = make_card(menu_party, 'Ohne', 'catering')
    menu_card_service.set_published(without_site.id, True).unwrap()

    body = _get(menu_admin_client, f'/{without_site.id}')

    assert f'/menu-cards/{without_site.id}/unpublish' in body
    assert 'Open on the website' not in body

    site = make_site_for(menu_party)
    link = f'href="https://{site.server_name}/menu/"'

    body = _get(menu_admin_client, f'/{without_site.id}')
    assert link in body

    menu_card_service.set_published(without_site.id, False).unwrap()
    body = _get(menu_admin_client, f'/{without_site.id}')
    assert f'/menu-cards/{without_site.id}/publish' in body
    assert link not in body


class _Page(HTMLParser):
    """Collect each element together with the containers around it."""

    _CONTAINERS = ('details', 'dialog', 'form')

    def __init__(self):
        super().__init__()
        self.elements = []
        self._open = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs, tuple(self._open)))
        if tag in self._CONTAINERS:
            classes = (attrs.get('class') or '').split()
            menu = tag == 'details' and 'mce-menu' in classes
            self._open.append('details.mce-menu' if menu else tag)

    def handle_endtag(self, tag):
        if tag in self._CONTAINERS:
            self._open.pop()


def _parse_page(body: str) -> _Page:
    page = _Page()
    page.feed(body)
    return page


def _add_items(section_id, count, *, name):
    for _ in range(count):
        menu_card_service.add_item(
            section_id,
            name=name[:60].strip(),
            description='',
            price='1',
            remark='',
            is_virgin=False,
            is_vegan=False,
            has_deposit=False,
            codes=[],
            hidden=False,
        ).unwrap()


def _get(client, path) -> str:
    response = client.get(BASE_URL + path)
    assert response.status_code == 200
    return response.get_data(as_text=True)
