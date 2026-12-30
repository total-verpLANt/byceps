"""
tests.integration.blueprints.admin.menu_card.test_move
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from flask import get_flashed_messages
import pytest

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.blueprints.admin import editor_views


BASE_URL = 'http://admin.acmecon.test/menu-cards'
UNKNOWN_ID = '00000000-0000-0000-0000-000000000000'


@pytest.fixture()
def card(menu_party, make_card):
    return make_card(menu_party, template_key='catering')


@pytest.fixture()
def flashed(monkeypatch):
    """Collect the error messages that a view flashes."""
    messages = []
    monkeypatch.setattr(editor_views, 'flash_error', messages.append)
    return messages


@pytest.fixture()
def msgids(monkeypatch):
    """Keep the views independent of the translation catalogue."""
    monkeypatch.setattr(
        editor_views,
        'gettext',
        lambda msgid, **values: msgid % values if values else msgid,
    )


@pytest.fixture()
def rendered(monkeypatch):
    """Stand in for the editor template and keep its context."""
    calls = []

    def render(name, **context):
        calls.append((name, context))
        return ''

    monkeypatch.setattr(editor_views, 'render_template', render)
    return calls


@pytest.mark.parametrize(('source', 'target'), [(0, 3), (3, 0), (2, 2)])
def test_move_item_to(menu_admin_client, card, flashed, source, target):
    ids = [item.id for item in card.sections[0].items]
    expected = list(ids)
    expected.insert(target, expected.pop(source))

    response = _move(menu_admin_client, ids[source], {'position': str(target)})

    assert response.status_code == 302
    assert response.location.endswith(
        f'/menu-cards/{card.id}#item-{ids[source]}'
    )
    changed = menu_card_service.find_card(card.id)
    assert [item.id for item in changed.sections[0].items] == expected
    assert flashed == []


@pytest.mark.parametrize(
    'data',
    [
        {},
        {'position': ''},
        {'position': '-1'},
        {'position': 'length'},
        {'position': '99'},
        {'position': 'two'},
        {'position': '1.0'},
        {'position': ' 1'},
        {'position': '\u0661'},
        {'position': '1\x00'},
        {'position': '\x00'},
        {'position': '9' * 5000},
        {'position': '0' * 4999 + '1'},
    ],
)
def test_hostile_position_changes_nothing(
    menu_admin_client, card, flashed, msgids, data
):
    items = card.sections[0].items
    if data.get('position') == 'length':
        data = {'position': str(len(items))}

    response = _move(menu_admin_client, items[0].id, data)

    assert response.status_code == 302
    assert response.location.endswith(f'#item-{items[0].id}')
    assert flashed == ['The position does not exist.']
    assert menu_card_service.find_card(card.id) == card


def test_error_is_flashed_for_the_next_page(menu_admin_client, card):
    item = card.sections[0].items[0]

    with menu_admin_client:
        _move(menu_admin_client, item.id, {'position': 'x'})

        assert len(get_flashed_messages()) == 1


@pytest.mark.parametrize('data', [{'position': '0'}, {'position': 'x'}])
def test_unknown_item_gives_404(menu_admin_client, data):
    response = _move(menu_admin_client, UNKNOWN_ID, data)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ('path', 'tab'),
    [
        ('', 'entries'),
        ('?tab=head', 'head'),
        ('?tab=codes', 'entries'),
        ('?tab=%22%3Cx', 'entries'),
        ('?tab=head&add=section', 'entries'),
        ('?tab=head&section={section}', 'entries'),
        ('?tab=head&item={item}', 'entries'),
        ('?tab=head&delete_section={section}', 'entries'),
        ('/codes', 'codes'),
        ('/codes?tab=head', 'codes'),
    ],
)
def test_editor_selects_the_tab(menu_admin_client, card, rendered, path, tab):
    section = card.sections[0]
    path = path.format(section=section.id, item=section.items[0].id)

    response = menu_admin_client.get(f'{BASE_URL}/{card.id}{path}')

    assert response.status_code == 200
    [(name, context)] = rendered
    assert name == 'admin/menu_card/edit.html'
    assert context['tab'] == tab


def test_editor_context(menu_admin_client, card, rendered, msgids):
    menu_admin_client.get(f'{BASE_URL}/{card.id}')

    [(_, context)] = rendered
    assert context['item_count'] == sum(len(s.items) for s in card.sections)
    assert context['status'] == 'Draft'
    assert context['changed'].startswith('Changed today at ')
    assert context['views'] == [
        ('poster', 'Print · A4 / A3'),
        ('landscape', 'Landscape'),
        ('portrait', 'Portrait'),
    ]
    assert (context['code_rows'], context['used']) == ([], {})
    assert (context['code_errors'], context['code_form_error']) == ({}, None)


def test_codes_tab_context(menu_admin_client, card, rendered):
    legend = [(str(entry.code), entry.text) for entry in card.codes]
    uses = [
        str(code)
        for section in card.sections
        for item in section.items
        for code in item.codes
    ]

    menu_admin_client.get(f'{BASE_URL}/{card.id}/codes')

    [(_, context)] = rendered
    assert context['code_rows'] == legend + [('', '')] * 3
    assert uses
    assert context['used'] == {code: uses.count(code) for code in uses}
    assert (context['code_errors'], context['code_form_error']) == ({}, None)


def test_failed_codes_save_stays_on_its_tab(menu_admin_client, card, rendered):
    url = f'{BASE_URL}/{card.id}/codes'

    menu_admin_client.post(url, data={'code': 'x', 'text': 'Nuss'})
    menu_admin_client.post(url, data={'code': '', 'text': ''})

    (_, field), (_, form) = rendered
    assert (field['tab'], form['tab']) == ('codes', 'codes')
    assert field['code_rows'] == [('x', 'Nuss')] + [('', '')] * 3
    assert list(field['code_errors']) == [(0, 'code')]
    assert field['code_form_error'] is None
    assert form['code_errors'] == {}
    assert form['code_form_error']


def test_failed_head_save_stays_on_its_tab(menu_admin_client, card, rendered):
    menu_admin_client.post(f'{BASE_URL}/{card.id}/head', data={'title': ''})

    [(_, context)] = rendered
    assert context['tab'] == 'head'
    assert 'title' in context['head_errors']


def test_successful_saves_return_to_their_tab(menu_admin_client, card):
    head = menu_admin_client.post(
        f'{BASE_URL}/{card.id}/head', data={'title': 'Bar', 'theme': 'blue'}
    )
    codes = menu_admin_client.post(
        f'{BASE_URL}/{card.id}/codes',
        data={
            'code': [str(entry.code) for entry in card.codes],
            'text': [entry.text for entry in card.codes],
        },
    )

    assert head.location.endswith(f'/menu-cards/{card.id}?tab=head')
    assert codes.location.endswith(f'/menu-cards/{card.id}/codes')


def _move(client, item_id, data):
    return client.post(f'{BASE_URL}/items/{item_id}/position', data=data)
