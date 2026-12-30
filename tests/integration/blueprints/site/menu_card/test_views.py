import pytest

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.models import MenuCardTheme, MenuSectionKind

from tests.helpers import create_site, generate_token


@pytest.fixture(scope='module')
def menu_brand(make_brand):
    return make_brand()


@pytest.fixture(scope='module')
def make_site_client(make_site_app, make_client, menu_brand):
    def _wrapper(party_id):
        site_id = generate_token()
        server_name = f'{site_id}.acmecon.test'
        create_site(
            site_id,
            menu_brand.id,
            server_name=server_name,
            party_id=party_id,
        )

        return make_client(make_site_app(server_name, site_id))

    return _wrapper


@pytest.fixture()
def party(make_party, menu_brand):
    return make_party(menu_brand)


@pytest.fixture()
def client(make_site_client, party):
    return make_site_client(party.id)


def create_card(party_id, title, *, published=True):
    """Create a menu with one section and one entry."""
    card = menu_card_service.create_card(party_id, title, None).unwrap()
    card = menu_card_service.add_section(
        card.id,
        title=f'{title} section',
        kind=MenuSectionKind.list,
        icon=None,
        size_note='',
        deposit_note='',
        has_deposit=False,
        hidden=False,
    ).unwrap()
    card = menu_card_service.add_item(
        card.sections[0].id, **item_values(f'{title} entry', '5')
    ).unwrap()

    if published:
        card = menu_card_service.set_published(card.id, True).unwrap()

    return card


def item_values(name, price, **kwargs):
    return {
        'name': name,
        'description': '',
        'price': price,
        'remark': '',
        'is_virgin': False,
        'is_vegan': False,
        'has_deposit': False,
        'codes': [],
        'hidden': False,
    } | kwargs


def screen_urls(card):
    for orientation in 'landscape', 'portrait':
        url = f'/menu/screens/{card.slug}/{orientation}'
        yield url
        yield f'{url}/state'


def get_text(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def get_state(client, url):
    response = client.get(f'{url}/state')
    assert response.status_code == 200
    assert response.content_type == 'application/json'
    assert response.headers['Cache-Control'] == 'no-store'
    return response.get_json()


def test_page_shows_published_cards_of_the_own_party_only(
    client, party, make_party, menu_brand
):
    own = create_card(party.id, 'Shown bar')
    draft = create_card(party.id, 'Secret bar', published=False)
    foreign = create_card(make_party(menu_brand).id, 'Foreign bar')

    html = get_text(client, '/menu/')

    assert own.title in html
    assert 'Shown bar entry' in html
    assert '5,00 €' in html
    assert draft.title not in html
    assert foreign.title not in html
    for url in screen_urls(foreign):
        assert client.get(url).status_code == 404


def test_page_without_published_menu_says_so(client, party):
    create_card(party.id, 'Secret bar', published=False)

    html = get_text(client, '/menu/')

    assert 'No menu has been published yet.' in html
    assert 'Secret bar' not in html


def test_page_hides_hidden_entries_and_escapes_text(client, party):
    card = create_card(party.id, 'Bar')
    section_id = card.sections[0].id
    menu_card_service.add_item(
        section_id, **item_values('Invisible', '1', hidden=True)
    ).unwrap()
    menu_card_service.add_item(
        section_id, **item_values('<script>x</script>', '1')
    ).unwrap()

    menu_card_service.add_section(
        card.id,
        title='Backstage',
        kind=MenuSectionKind.list,
        icon=None,
        size_note='',
        deposit_note='',
        has_deposit=False,
        hidden=True,
    ).unwrap()
    card = menu_card_service.find_card(card.id)
    menu_card_service.add_item(
        card.sections[1].id, **item_values('Crew beer', '1')
    ).unwrap()

    html = get_text(client, '/menu/')

    assert 'Backstage' not in html
    assert 'Crew beer' not in html
    assert 'Invisible' not in html
    assert '<script>x</script>' not in html
    assert '&lt;script&gt;x&lt;/script&gt;' in html


def test_site_without_party_gives_404(make_site_client):
    client = make_site_client(None)

    assert client.get('/menu/').status_code == 404
    assert client.get('/menu/screens/bar/landscape').status_code == 404
    assert client.get('/menu/screens/bar/portrait/state').status_code == 404


def test_draft_screen_gives_404(client, party):
    card = create_card(party.id, 'Bar', published=False)

    for url in screen_urls(card):
        assert client.get(url).status_code == 404

    menu_card_service.set_published(card.id, True).unwrap()
    for url in screen_urls(card):
        assert client.get(url).status_code == 200

    menu_card_service.delete_card(card.id).unwrap()
    for url in screen_urls(card):
        assert client.get(url).status_code == 404


@pytest.mark.parametrize(
    ('orientation', 'root_class'),
    [('landscape', 'mc-landscape'), ('portrait', '--page-height:4409')],
)
def test_screen_is_a_standalone_uncached_page(
    client, party, orientation, root_class
):
    card = create_card(party.id, 'Bar')
    url = f'/menu/screens/{card.slug}/{orientation}'

    response = client.get(url)
    html = response.get_data(as_text=True)
    state = get_state(client, url)

    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert '<html lang="de">' in html
    assert '<meta name="robots" content="noindex">' in html
    assert f'data-state-url="{url}/state"' in html
    assert f'data-revision="{card.revision}"' in html
    assert 'behavior/menu_card_screen.js' in html
    assert state['revision'] == card.revision
    assert root_class in state['html']
    assert state['html'].strip() in html


def test_unknown_screen_orientation_gives_404(client, party):
    card = create_card(party.id, 'Bar')

    assert client.get(f'/menu/screens/{card.slug}/square').status_code == 404


def test_price_change_shows_in_page_and_state(client, party):
    card = create_card(party.id, 'Bar')
    url = f'/menu/screens/{card.slug}/landscape'
    before = get_state(client, url)

    menu_card_service.update_item(
        card.sections[0].items[0].id, **item_values('Bar entry', '7.50')
    ).unwrap()

    after = get_state(client, url)
    assert after['revision'] > before['revision']
    assert '7,50 EUR' in after['html']
    assert '5,00 EUR' not in after['html']
    html = get_text(client, '/menu/')
    assert '7,50 €' in html
    assert '5,00 €' not in html


def test_sold_out_shows_in_page_and_state(client, party):
    card = create_card(party.id, 'Bar')
    url = f'/menu/screens/{card.slug}/portrait'
    before = get_state(client, url)
    assert 'mc-sold-out' not in before['html']

    menu_card_service.set_sold_out(card.sections[0].items[0].id, True).unwrap()

    after = get_state(client, url)
    assert after['revision'] > before['revision']
    assert 'mc-sold-out' in after['html']
    assert '5,00 EUR' not in after['html']
    html = get_text(client, '/menu/')
    assert 'Ausverkauft' in html or 'Sold out' in html
    assert '5,00 €' not in html


@pytest.mark.parametrize('orientation', ['landscape', 'portrait'])
def test_screen_and_state_hold_all_pages_of_a_long_menu(
    client, party, orientation
):
    card = create_card(party.id, 'Bar')
    section_id = card.sections[0].id
    for number in range(39):
        menu_card_service.add_item(
            section_id, **item_values(f'Drink {number:02}', '2')
        ).unwrap()
    menu_card_service.add_item(
        section_id, **item_values('<script>x</script>', '1')
    ).unwrap()
    url = f'/menu/screens/{card.slug}/{orientation}'

    html = get_text(client, url)
    state = get_state(client, url)

    count = state['html'].count('<main')
    assert count > 1
    assert html.count('<main') == count
    assert state['html'] in html
    for number in range(1, count + 1):
        assert f'>{number}/{count}</p>' in state['html']
        assert f'aria-label="Seite {number} von {count}"' in state['html'] or (
            f'aria-label="Page {number} of {count}"' in state['html']
        )
    for number in range(39):
        assert state['html'].count(f'Drink {number:02}') == 1
    assert '.mc-stage > .mc[hidden]' in html
    # The pages are put into the screen as markup; names must stay text.
    for document in html, state['html']:
        assert '<script>x</script>' not in document
        assert '&lt;script&gt;x&lt;/script&gt;' in document


def test_menu_theme_and_text_reach_the_screen(client, party):
    card = create_card(party.id, 'Bar')
    menu_card_service.update_head(
        card.id,
        title='Bar',
        ribbon_text='Prost',
        theme=MenuCardTheme.red,
        compact_header=False,
        legend_for_extras=False,
        notice='Kein Pfand',
    ).unwrap()

    html = get_state(client, f'/menu/screens/{card.slug}/portrait')['html']

    assert 'mc-red' in html
    assert 'Prost' in html
    assert 'Kein Pfand' in html
