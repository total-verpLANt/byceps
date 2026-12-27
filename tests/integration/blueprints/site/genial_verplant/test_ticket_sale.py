"""
tests.integration.blueprints.site.genial_verplant.test_ticket_sale
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from datetime import datetime, timedelta
import re

from flask import g, render_template_string, session
from moneyed import EUR, Money
import pytest
from sqlalchemy import delete

from byceps.database import db
from byceps.services.authn.session import authn_session_repository
from byceps.services.page import page_service
from byceps.services.party import party_service
from byceps.services.shop.catalog import catalog_service
from byceps.services.shop.catalog.dbmodels import (
    DbCatalog,
    DbCatalogProduct,
    DbCollection,
)
from byceps.services.shop.order import order_sequence_service
from byceps.services.shop.order.dbmodels.order import DbLineItem, DbOrder
from byceps.services.shop.order.log.dbmodels import DbOrderLogEntry
from byceps.services.shop.product import product_service
from byceps.services.shop.shop import shop_service
from byceps.services.shop.storefront import storefront_service
from byceps.services.site import site_service
from byceps.services.ticket_sale.models import (
    PartyPhase,
    SaleState,
    TicketSale,
)
from byceps.services.ticketing import (
    ticket_category_service,
    ticket_creation_service,
    ticket_service,
    ticket_user_management_service,
)

from tests.helpers import generate_token, log_in_user
from tests.helpers.shop import (
    create_orderer,
    create_ticket_product,
    place_order,
)

from .conftest import update_party, update_site


PRICE = Money('35.00', EUR)
SHOWN_PRICE = '35,00\xa0€'
TICKETS_BODY = """\
<h2>Tickets für die nächste LAN</h2>
<h3>Das ist dabei</h3>
<p>Dein Platz.</p>
<h3>Preis &amp; Verkauf</h3>
<!-- gv-sale -->
<h3>Eigenes Konto</h3>
<p>Konto erstellen.</p>
"""


@pytest.fixture(scope='module')
def sale_brand(make_brand):
    return make_brand()


@pytest.fixture(scope='module')
def sale_shop(sale_brand, make_shop, make_order_number_sequence):
    shop = make_shop(sale_brand)
    sequence = make_order_number_sequence(shop.id)
    yield shop, sequence
    order_sequence_service.delete_order_number_sequence(sequence.id)
    shop_service.delete_shop(shop.id)


@pytest.fixture(scope='module')
def sale_category(gv_party, make_ticket_category):
    """Ticket category of the site's party."""
    category = make_ticket_category(gv_party.id, f'Sale {generate_token()}')
    yield category
    ticket_category_service.delete_category(category.id)


@pytest.fixture(scope='module')
def other_category(sale_brand, make_party, make_ticket_category):
    """Ticket category of another edition."""
    party = make_party(sale_brand)
    category = make_ticket_category(party.id, f'Sale {generate_token()}')
    yield category
    ticket_category_service.delete_category(category.id)


@pytest.fixture
def catalog(gv_app, sale_shop):
    """Catalog with one collection."""
    shop, _ = sale_shop
    catalog = catalog_service.create_catalog(shop.id, generate_token())
    collection = catalog_service.create_collection(catalog.id, 'Tickets')
    yield catalog, collection
    db.session.execute(delete(DbCollection).filter_by(id=collection.id))
    db.session.execute(delete(DbCatalog).filter_by(id=catalog.id))
    db.session.commit()


@pytest.fixture
def storefront(gv_site, sale_shop, catalog):
    """Open storefront of the site; close it via `storefront_service`."""
    shop, sequence = sale_shop
    storefront = storefront_service.create_storefront(
        generate_token(),
        shop.id,
        sequence.id,
        closed=False,
        catalog=catalog[0],
    )
    previous_id = site_service.get_site(gv_site.id).storefront_id
    update_site(gv_site.id, storefront_id=storefront.id)
    yield storefront
    update_site(gv_site.id, storefront_id=previous_id)
    storefront_service.delete_storefront(storefront.id)


@pytest.fixture
def make_sale_product(sale_shop, catalog, storefront, sale_category):
    """Put a ticket product into the catalog; `available_from` is the sale start."""
    shop, _ = sale_shop
    _, collection = catalog
    products = []

    def _wrapper(category=None, **kwargs):
        kwargs.setdefault('price', PRICE)
        product = create_ticket_product(
            shop.id, (category or sale_category).id, **kwargs
        )
        catalog_service.add_product_to_collection(product.id, collection.id)
        products.append(product)
        return product

    yield _wrapper
    for product in products:
        db.session.execute(
            delete(DbCatalogProduct).filter_by(product_id=product.id)
        )
        db.session.commit()
        product_service.delete_product(product.id)


@pytest.fixture
def make_order(sale_shop, storefront, make_sale_product):
    """Place an open order for one product."""
    shop, _ = sale_shop
    orders = []

    def _wrapper(user, product):
        order = place_order(
            shop, storefront, create_orderer(user), [(product, 1)]
        )
        orders.append(order)
        return order

    yield _wrapper
    for order in orders:
        db.session.execute(delete(DbOrderLogEntry).filter_by(order_id=order.id))
        db.session.execute(
            delete(DbLineItem).filter_by(order_number=order.order_number)
        )
        db.session.execute(delete(DbOrder).filter_by(id=order.id))
    db.session.commit()


@pytest.fixture
def make_ticket(sale_category):
    """Create a ticket, optionally with a user manager."""
    tickets = []

    def _wrapper(owner, *, category=None, user_manager=None):
        ticket = ticket_creation_service.create_ticket(
            category or sale_category, owner
        )
        tickets.append(ticket.id)
        if user_manager:
            ticket_user_management_service.appoint_user_manager(
                ticket.id, user_manager, owner
            ).unwrap()
        return ticket

    yield _wrapper
    for ticket_id in tickets:
        ticket_service.delete_ticket(ticket_id)


@pytest.fixture
def buyer(make_user):
    user = make_user()
    log_in_user(user.id)
    return user


@pytest.fixture
def upcoming_party(gv_party):
    """Move the site's party into the future."""
    update_party(
        gv_party,
        starts_at=datetime(2038, 4, 2, 15, 0),
        ends_at=datetime(2038, 4, 4, 8, 0),
    )
    yield
    update_party(gv_party)


@pytest.fixture
def tickets_page(gv_site, make_user):
    version, _ = page_service.create_page(
        gv_site,
        'tickets',
        'de',
        '/tickets-info',
        make_user(),
        'Tickets',
        TICKETS_BODY,
    )
    yield
    page_service.delete_page(version.page.id)


def fetch(client, url='/tickets-info'):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def find_panel(html):
    """Return the ticket panel, or an empty string without one."""
    found = re.search(
        r'<aside class="gv-prompt" aria-label="Ticketverkauf">.*?</aside>',
        html,
        re.DOTALL,
    )
    return found.group() if found else ''


def find_targets(html):
    return re.findall(r'<a [^>]*href="([^"]*)"', html)


@pytest.fixture
def client_of(make_client, gv_app):
    def _wrapper(user):
        client = make_client(gv_app, user_id=user.id)
        client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
        return client

    return _wrapper


@contextmanager
def site_request(app, site, user=None):
    """Run the site's request hooks and yield the template global."""
    with app.test_request_context('/', base_url=f'http://{site.server_name}'):
        if user:
            token = authn_session_repository.find_session_token_for_user(
                user.id
            )
            session['user_id'] = str(user.id)
            session['user_auth_token'] = str(token.token)
        assert app.preprocess_request() is None
        assert g.user.authenticated == (user is not None)
        yield app.jinja_env.globals['get_ticket_sale']


@pytest.fixture
def get_sale(gv_app, gv_site):
    """Call the global in a request of the visitor."""

    def _wrapper(user=None):
        with site_request(gv_app, gv_site, user) as get_ticket_sale:
            return get_ticket_sale()

    return _wrapper


def test_closed_storefront_hides_price(
    get_sale,
    storefront,
    catalog,
    make_sale_product,
    upcoming_party,
    tickets_page,
    anonymous,
):
    make_sale_product()
    assert get_sale().price == PRICE
    assert SHOWN_PRICE in find_panel(fetch(anonymous))

    storefront_service.update_storefront(
        storefront.id,
        catalog[0],
        storefront.order_number_sequence_id,
        closed=True,
    )
    sale = get_sale()

    assert sale.state == SaleState.none
    assert sale.price is None
    assert sale.starts_at is None

    for url in ('/', '/tickets-info'):
        html = fetch(anonymous, url)
        assert '35,00' not in html
        assert '35.00' not in html
        assert '/shop/order' not in html
    assert not find_panel(fetch(anonymous))


def test_foreign_party_product_is_ignored(
    get_sale,
    make_sale_product,
    other_category,
    upcoming_party,
    tickets_page,
    anonymous,
    gv_app,
    gv_site,
):
    make_sale_product(other_category)

    sale = get_sale()

    assert sale.state == SaleState.none
    assert sale.price is None
    html = fetch(anonymous)
    assert not find_panel(html)
    assert '35,00' not in html
    with site_request(gv_app, gv_site):
        assert find_targets(render_action()) == ['/tickets-info']

    make_sale_product()

    assert get_sale().state == SaleState.open
    assert SHOWN_PRICE in find_panel(fetch(anonymous))


# fmt: off
@pytest.mark.parametrize(
    ('starts_at', 'shown'),
    [
        # winter time
        (datetime(2037, 2, 1, 17,  0), '1. Februar 2037 um 18 Uhr'),
        # summer time, with minutes
        (datetime(2037, 6, 1, 16, 30), '1. Juni 2037 um 18:30 Uhr'),
    ],
)
# fmt: on
def test_announced_sale_shows_start_and_price(
    get_sale,
    make_sale_product,
    upcoming_party,
    tickets_page,
    anonymous,
    starts_at,
    shown,
):
    make_sale_product(available_from=starts_at)

    sale = get_sale()

    assert sale.state == SaleState.announced
    assert sale.starts_at == starts_at
    assert sale.price == PRICE
    html = fetch(anonymous)
    panel = find_panel(html)
    assert f'<strong>Verkaufsstart am {shown}</strong>' in panel
    assert f'<span>Preis: {SHOWN_PRICE}</span>' in panel
    assert not find_targets(panel)
    assert '/shop/order' not in html


def test_open_sale_links_to_shop(
    make_sale_product, upcoming_party, tickets_page, anonymous
):
    make_sale_product()

    html = fetch(anonymous)

    panel = find_panel(html)
    assert find_targets(panel) == ['/shop/order']
    assert 'Ticket kaufen</a>' in panel
    assert f'<strong>{SHOWN_PRICE}</strong>' in panel
    assert html.index('<h3>Preis &amp; Verkauf</h3>') < html.index(panel)
    assert 'data-gv-ics' not in panel


def test_open_order_replaces_purchase_button(
    make_sale_product,
    make_order,
    buyer,
    client_of,
    upcoming_party,
    tickets_page,
):
    order = make_order(buyer, make_sale_product())

    panel = find_panel(fetch(client_of(buyer)))

    assert find_targets(panel) == [f'/shop/orders/{order.id}']
    assert 'Offene Bestellung ansehen</a>' in panel
    assert '35,00' not in panel


def test_ticket_manager_can_buy_more(
    make_sale_product,
    make_ticket,
    buyer,
    make_user,
    client_of,
    upcoming_party,
    tickets_page,
):
    make_sale_product()
    make_ticket(make_user(), user_manager=buyer)
    client = client_of(buyer)

    panel = find_panel(fetch(client))

    assert find_targets(panel) == ['/tickets/mine', '/shop/order']
    assert 'class="gv-btn" href="/shop/order"' in panel
    assert '<div class="gv-actionRow">' in panel
    assert f'<strong>{SHOWN_PRICE}</strong>' in panel

    hero = find_hero(fetch(client, '/'))
    assert hero.index('Meine Tickets</a>') < hero.index('Ticket kaufen</a>')
    assert hero.index('Ticket kaufen</a>') < hero.index('Zeitplan</a>')
    assert f'<strong>{SHOWN_PRICE}</strong>' in hero

    for url in ('/dashboard', '/shop/orders'):
        html = fetch(client, url)
        assert 'href="/tickets/mine"' in html
        assert 'Ticket kaufen</a>' not in html


def test_ticket_holder_without_open_sale_sees_only_tickets(
    make_sale_product,
    make_ticket,
    buyer,
    client_of,
    upcoming_party,
    tickets_page,
):
    make_sale_product(total_quantity=0)
    make_ticket(buyer)
    client = client_of(buyer)

    panel = find_panel(fetch(client))

    assert find_targets(panel) == ['/tickets/mine']
    assert '<p>' not in panel
    assert 'Ticket kaufen</a>' not in find_hero(fetch(client, '/'))


def test_sold_out_sale_has_no_button_on_tickets_page(
    make_sale_product, upcoming_party, tickets_page, anonymous
):
    make_sale_product(total_quantity=0)

    panel = find_panel(fetch(anonymous))

    assert '<strong>Ausverkauft</strong>' in panel
    assert not find_targets(panel)


@pytest.fixture
def capacity(gv_party, upcoming_party):
    party = party_service.get_party(gv_party.id)
    update_party(party, max_ticket_quantity=240)


def find_hero(html):
    return html[html.index('class="gv-hero"') : html.index('class="gv-ribbon"')]


def test_homepage_has_no_meter_before_sale(
    storefront, make_sale_product, capacity, anonymous
):
    html = fetch(anonymous, '/')
    assert 'data-gv-meter' not in html
    assert 'gv-matrix' not in html

    make_sale_product(available_from=datetime(2037, 2, 1, 17, 0))

    html = fetch(anonymous, '/')
    assert 'data-gv-meter' not in html
    assert 'gv-matrix' not in html
    assert 'data-sale-starts="2037-02-01T17:00:00Z"' in html
    hero = find_hero(html)
    assert 'Verkaufsstart am 1. Februar 2037 um 18 Uhr' in hero
    assert SHOWN_PRICE in hero
    assert 'gv-live' not in hero
    assert 'Ticketinfos</a>' in hero
    assert 'data-gv-ics' not in hero


def test_homepage_open_sale(make_sale_product, capacity, gv_party, anonymous):
    make_sale_product()
    # Package fixtures of other test files may hold tickets for the party.
    sold = ticket_service.count_sold_tickets_for_party(gv_party.id)

    html = fetch(anonymous, '/')

    hero = find_hero(html)
    assert 'href="/shop/order"' in hero
    assert 'Ticket kaufen</a>' in hero
    assert f'<strong>{SHOWN_PRICE}</strong>' in hero
    assert '<span class="gv-live" aria-hidden="true"></span>' in hero
    assert 'data-gv-meter' in html
    assert f'aria-valuetext="{sold} von 240 Tickets verkauft"' in html
    assert '<span class="gv-of">von</span>' in html
    assert f'{240 - sold} noch verfügbar' in html
    assert 'gv-percent' not in html
    assert 'data-sale-starts' not in html


def test_homepage_sold_out(make_sale_product, capacity, anonymous):
    make_sale_product(total_quantity=0)

    html = fetch(anonymous, '/')

    assert '<strong>Ausverkauft</strong>' in find_hero(html)
    assert 'gv-live' not in html
    assert 'data-gv-meter' in html


def render_action(
    sale=None, *, on_tickets_page=False, offer_more=False, macro='action'
):
    """Call a macro of `_gv_sale.html` as an importer without context does."""
    args = 'sale'
    if macro == 'action':
        args = f'sale, {on_tickets_page}, {offer_more}'
    return render_template_string(
        f"{{% from 'layout/_gv_sale.html' import {macro} %}}"
        f'{{{{ {macro}({args}) }}}}',
        sale=sale,
    ).strip()


ORDER_ID = '0196f2a0-0000-7000-8000-000000000001'
ORDER = f'/shop/orders/{ORDER_ID}'


def make_sale(state='none', phase='before', order=False, ticket=False):
    return TicketSale(
        state=SaleState[state],
        phase=PartyPhase[phase],
        price=PRICE if state in ('open', 'announced', 'sold_out') else None,
        starts_at=(
            datetime(2037, 2, 1, 17, 0) if state == 'announced' else None
        ),
        open_order_id=ORDER_ID if order else None,
        has_ticket=ticket,
    )


# fmt: off
@pytest.mark.parametrize(
    ('sale', 'target', 'calendar', 'line'),
    [
        (make_sale('open', 'running', True, True),  '/lan',          False, None),
        (make_sale('open', 'over',    True, True),  '/galleries/',   False, None),
        (make_sale('open', order=True, ticket=True), ORDER,          False, None),
        (make_sale('open', ticket=True),            '/tickets/mine', False, '35,00'),
        (make_sale('announced', ticket=True),       '/tickets/mine', False, None),
        (make_sale('sold_out', ticket=True),        '/tickets/mine', False, None),
        (make_sale('closed', ticket=True),          '/tickets/mine', False, None),
        (make_sale('none', ticket=True),            '/tickets/mine', False, None),
        (make_sale('open'),                         '/shop/order',   False, '35,00'),
        (make_sale('announced'),                    '/tickets-info', False, 'Verkaufsstart'),
        (make_sale('sold_out'),                     '/tickets-info', False, 'Ausverkauft'),
        (make_sale('none'),                         '/tickets-info', True,  None),
        (make_sale('closed'),                       '/tickets-info', True,  None),
        (None,                                      '/tickets-info', True,  None),
    ],
)
# fmt: on
def test_first_matching_row_wins(
    gv_app, gv_site, sale, target, calendar, line
):
    with site_request(gv_app, gv_site):
        action = render_action(sale)
        summary = render_action(sale, macro='summary')

    assert find_targets(action) == [target]
    assert ('data-gv-ics' in action) == calendar
    assert (line in summary) if line else (summary == '')


# fmt: off
@pytest.mark.parametrize(
    ('sale', 'targets'),
    [
        (make_sale('open', ticket=True),              ['/tickets/mine', '/shop/order']),
        (make_sale('announced', ticket=True),         ['/tickets/mine']),
        (make_sale('sold_out', ticket=True),          ['/tickets/mine']),
        (make_sale('closed', ticket=True),            ['/tickets/mine']),
        (make_sale('none', ticket=True),              ['/tickets/mine']),
        (make_sale('open', order=True, ticket=True),  [ORDER]),
        (make_sale('open', 'running', ticket=True),   ['/lan']),
        (make_sale('open', 'over', ticket=True),      ['/galleries/']),
        (make_sale('open'),                           ['/shop/order']),
    ],
)
# fmt: on
def test_ticket_holder_is_offered_more_on_opt_in(
    gv_app, gv_site, sale, targets
):
    with site_request(gv_app, gv_site):
        action = render_action(sale, offer_more=True)

    assert find_targets(action) == targets
    assert action.count('gv-primary') == 1


def test_tickets_page_omits_its_own_link_and_calendar(gv_app, gv_site):
    with site_request(gv_app, gv_site):
        for state in ('none', 'closed', 'announced', 'sold_out'):
            sale = make_sale(state)
            assert render_action(sale, on_tickets_page=True) == ''
        assert render_action(None, on_tickets_page=True) == ''


def test_calendar_button_needs_a_party(gv_app, gv_site):
    with site_request(gv_app, gv_site):
        g.party = None
        assert 'data-gv-ics' not in render_action(None)


def test_gallery_target_is_a_route(gv_app):
    adapter = gv_app.url_map.bind('gv-kontur.test')

    assert adapter.match('/galleries/')[0].startswith('gallery.')


def test_open_sale(get_sale, make_sale_product):
    make_sale_product(available_from=datetime.utcnow() - timedelta(hours=1))

    sale = get_sale()

    assert sale.state == SaleState.open
    assert sale.starts_at is None
    assert sale.price == PRICE


def test_sold_out_sale(get_sale, make_sale_product):
    make_sale_product(total_quantity=0)

    sale = get_sale()

    assert sale.state == SaleState.sold_out
    assert sale.price == PRICE


def test_open_order_is_reported_to_its_orderer_only(
    get_sale, make_sale_product, make_order, buyer, make_user
):
    order = make_order(buyer, make_sale_product())
    other = make_user()
    log_in_user(other.id)

    assert get_sale(buyer).open_order_id == order.id
    assert get_sale(other).open_order_id is None
    assert get_sale().open_order_id is None


def test_open_order_of_other_edition_is_ignored(
    get_sale, make_sale_product, make_order, other_category, buyer
):
    make_order(buyer, make_sale_product(other_category))

    assert get_sale(buyer).open_order_id is None

    order = make_order(buyer, make_sale_product())

    assert get_sale(buyer).open_order_id == order.id


def test_ticket_manager_has_a_ticket(
    get_sale, storefront, make_ticket, buyer, make_user
):
    assert not get_sale(buyer).has_ticket

    make_ticket(make_user(), user_manager=buyer)

    assert get_sale(buyer).has_ticket


def test_anonymous_visitor_gets_no_personal_data(
    get_sale, make_sale_product, make_order, make_ticket, buyer
):
    make_order(buyer, make_sale_product())
    make_ticket(buyer)

    sale = get_sale()

    assert sale.state == SaleState.open
    assert sale.open_order_id is None
    assert not sale.has_ticket


def test_ticket_sale_is_cached_per_request(
    gv_app, gv_site, make_sale_product, make_order, buyer, monkeypatch
):
    order = make_order(buyer, make_sale_product())
    read_catalog = catalog_service.get_product_collections_for_catalog
    reads = []

    def _spy(*args, **kwargs):
        reads.append(args)
        return read_catalog(*args, **kwargs)

    monkeypatch.setattr(
        catalog_service, 'get_product_collections_for_catalog', _spy
    )

    with site_request(gv_app, gv_site, buyer) as get_ticket_sale:
        assert not reads
        first = get_ticket_sale()
        assert get_ticket_sale() is first
        assert len(reads) == 1
    assert first.open_order_id == order.id

    with site_request(gv_app, gv_site) as get_ticket_sale:
        assert get_ticket_sale().open_order_id is None
    assert len(reads) == 2


def test_template_can_call_the_global(gv_app, gv_site, make_sale_product):
    make_sale_product()
    source = (
        '{% set sale = get_ticket_sale()'
        ' if get_ticket_sale is defined else none %}'
        '{{ sale.state.name }}'
    )

    with site_request(gv_app, gv_site):
        assert render_template_string(source) == 'open'


def test_no_party_gives_no_ticket_sale(gv_app, gv_site):
    with site_request(gv_app, gv_site) as get_ticket_sale:
        g.party = None
        assert get_ticket_sale() is None


def test_panel_stands_in_the_price_section(
    make_sale_product, upcoming_party, tickets_page, anonymous
):
    make_sale_product()

    html = fetch(anonymous)

    assert html.count('aria-label="Ticketverkauf"') == 1
    price = html.index('<h3>Preis &amp; Verkauf</h3>')
    account = html.index('<h3>Eigenes Konto</h3>')
    assert html.index('<h3>Das ist dabei</h3>') < price
    assert price < html.index('aria-label="Ticketverkauf"') < account
    assert '<!-- gv-sale -->' not in html


def test_panel_leads_a_page_without_marker(
    make_sale_product, upcoming_party, gv_site, make_user, anonymous
):
    make_sale_product()
    version, _ = page_service.create_page(
        gv_site,
        'tickets',
        'de',
        '/tickets-info',
        make_user(),
        'Tickets',
        '<h2>Ohne Marke</h2>',
    )

    try:
        html = fetch(anonymous)
    finally:
        page_service.delete_page(version.page.id)

    assert html.count('aria-label="Ticketverkauf"') == 1
    assert html.index('aria-label="Ticketverkauf"') < html.index('Ohne Marke')
