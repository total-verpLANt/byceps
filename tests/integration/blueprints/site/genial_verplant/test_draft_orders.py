"""
tests.integration.blueprints.site.genial_verplant.test_draft_orders
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

import re

import pytest
from sqlalchemy import delete

from byceps.database import db
from byceps.services.shop.order import order_command_service
from byceps.services.shop.order.dbmodels.payment import DbPayment
from byceps.services.shop.payment import payment_gateway_service
from byceps.services.shop.payment.dbmodels import DbStorefrontPaymentGateway
from byceps.services.shop.product import product_service
from byceps.services.shop.storefront import storefront_service
from byceps.services.snippet import snippet_service

from tests.helpers import generate_token, log_in_user
from tests.helpers.shop import create_shop_snippet

from .conftest import update_party
from .test_ticket_sale import (  # noqa: F401
    buyer,
    catalog,
    client_of,
    fetch,
    find_targets,
    make_order,
    make_sale_product,
    sale_brand,
    sale_category,
    sale_shop,
    storefront,
    upcoming_party,
)


def _split(client):
    """Return the order list and the shop panel of the orders page."""
    html = fetch(client, '/shop/orders')
    main = html[html.index('<main') : html.index('</main>')]
    assert 'data-gv-subpage="account"' in main
    found = re.search(
        r'<div class="gv-split">\s*<section>(.*?)</section>'
        r'\s*<section class="gv-paper">\s*<h2>Ticketshop</h2>(.*?)</section>',
        main,
        re.DOTALL,
    )
    assert found, main
    return found.groups()


def test_orders_panel_follows_sale_state(
    gv_party,
    storefront,
    catalog,
    make_sale_product,
    make_order,
    buyer,
    client_of,
    upcoming_party,
):
    product = make_sale_product()
    client = client_of(buyer)

    def _close(closed):
        storefront_service.update_storefront(
            storefront.id,
            catalog[0],
            storefront.order_number_sequence_id,
            closed=closed,
        )

    _close(True)
    orders, panel = _split(client)
    assert find_targets(panel) == ['/tickets-info']
    assert 'keine Bestellungen' in orders

    _close(False)
    _, panel = _split(client)
    assert find_targets(panel) == ['/shop/order']
    assert 'Ticket kaufen</a>' in panel

    order = make_order(buyer, product)
    orders, panel = _split(client)
    assert find_targets(panel) == [f'/shop/orders/{order.id}']
    assert 'Offene Bestellung ansehen</a>' in panel
    assert f'>{order.order_number}</a>' in orders

    # The fixture party lies in the past.
    update_party(gv_party)
    _, panel = _split(client)
    assert find_targets(panel) == ['/galleries/']


RELEASE_HINT = (
    'Wenn die Bestellung Tickets enthält, werden diese sofort freigeschaltet.'
)
PAYPAL_IDS = (
    'payment-failed-notice',
    'payment-processing-notice',
    'paypal-button-container',
)
STRIPE_IDS = ('stripe-failed-notice', 'stripe-checkout-button')
PAYPAL_SCRIPT = "render('#paypal-button-container')"
STRIPE_SCRIPT = "getElementById('stripe-checkout-button')"


@pytest.fixture
def plain_product(sale_shop, make_product):
    """A product without ticket actions."""
    shop, _ = sale_shop
    product = make_product(shop.id)
    yield product
    product_service.delete_product(product.id)


@pytest.fixture
def make_plain_order(plain_product, make_order):
    orders = []

    def _wrapper(user):
        order = make_order(user, plain_product)
        orders.append(order)
        return order

    yield _wrapper
    for order in orders:
        db.session.execute(delete(DbPayment).filter_by(order_id=order.id))
    db.session.commit()


@pytest.fixture
def instructions(sale_shop, make_user):
    shop, _ = sale_shop
    author = make_user()
    snippet_ids = [
        create_shop_snippet(
            shop.id,
            author,
            'payment_instructions',
            language,
            '<p id="gv-bank">Verwendungszweck {{ order_number }}</p>',
        )
        for language in ('de', 'en')
    ]
    yield
    for snippet_id in snippet_ids:
        snippet_service.delete_snippet(snippet_id)


@pytest.fixture
def enable_gateways(storefront):
    created = []
    disabled = []

    def _wrapper(*gateway_ids):
        for gateway_id in gateway_ids:
            gateway = payment_gateway_service.find_payment_gateway(gateway_id)
            if gateway is None:
                payment_gateway_service.create_payment_gateway(
                    gateway_id, f'{gateway_id} {generate_token()}', True
                )
                created.append(gateway_id)
            elif not gateway.enabled:
                payment_gateway_service.update_payment_gateway(
                    gateway_id, gateway.name, True
                ).unwrap()
                disabled.append(gateway)
            payment_gateway_service.enable_payment_gateway_for_storefront(
                gateway_id, storefront.id
            ).unwrap()

    yield _wrapper
    db.session.execute(
        delete(DbStorefrontPaymentGateway).filter_by(
            storefront_id=storefront.id
        )
    )
    db.session.commit()
    for gateway_id in created:
        payment_gateway_service.delete_payment_gateway(gateway_id)
    for gateway in disabled:
        payment_gateway_service.update_payment_gateway(
            gateway.id, gateway.name, False
        ).unwrap()


def _order_page(client, order):
    html = fetch(client, f'/shop/orders/{order.id}')
    main = html[html.index('<main') : html.index('</main>')]
    return html, main


def _title(main):
    found = re.search(r'<h1 class="gv-band-title">(.*?)</h1>', main, re.DOTALL)
    assert found, main
    return found.group(1)


def test_open_order_thanks_the_buyer(make_plain_order, buyer, client_of):
    order = make_plain_order(buyer)

    _, main = _order_page(client_of(buyer), order)

    assert f'<h2>Danke, {buyer.screen_name}!</h2>' in main
    assert order.order_number in _title(main)


def test_thanks_without_screen_name(make_plain_order, make_user, client_of):
    user = make_user(None)
    log_in_user(user.id)
    order = make_plain_order(user)

    _, main = _order_page(client_of(user), order)

    assert '<h2>Danke!</h2>' in main


def test_hostile_screen_name_is_escaped(make_plain_order, make_user, client_of):
    user = make_user(f'<script>x{generate_token(4)}</script>')
    log_in_user(user.id)
    order = make_plain_order(user)

    html, main = _order_page(client_of(user), order)

    assert user.screen_name not in html
    assert '<h2>Danke, &lt;script&gt;x' in main


@pytest.mark.parametrize(
    'gateway_ids', [('paypal',), ('stripe',), ('paypal', 'stripe')]
)
def test_instant_payment_comes_before_bank_transfer(
    enable_gateways,
    instructions,
    make_plain_order,
    buyer,
    client_of,
    gateway_ids,
):
    enable_gateways(*gateway_ids)
    order = make_plain_order(buyer)

    html, main = _order_page(client_of(buyer), order)

    instant = main.index('<h2>Sofort bezahlen</h2>')
    transfer = main.index('<h2>Oder überweisen</h2>')
    assert 'Zahlungshinweis' not in main
    card = main[main.index('gv-pay') : transfer]
    assert 'class="gv-paper"' in card
    amount = f'{order.total_amount.amount:.2f}'.replace('.', ',')
    assert f'<strong>{amount}' in card
    assert instant < main.index(RELEASE_HINT) < transfer
    assert main.count(RELEASE_HINT) == 1
    assert main.index('id="gv-bank"') > transfer
    for gateway_id, ids, script in (
        ('paypal', PAYPAL_IDS, PAYPAL_SCRIPT),
        ('stripe', STRIPE_IDS, STRIPE_SCRIPT),
    ):
        enabled = gateway_id in gateway_ids
        for element_id in ids:
            assert html.count(f'id="{element_id}"') == int(enabled)
            if enabled:
                assert instant < main.index(f'id="{element_id}"') < transfer
        assert (script in html) == enabled
    if 'paypal' in gateway_ids:
        positions = [main.index(f'id="{i}"') for i in PAYPAL_IDS]
        assert positions == sorted(positions)


def test_bank_transfer_stands_alone_without_gateways(
    instructions, make_plain_order, buyer, client_of
):
    order = make_plain_order(buyer)

    html, main = _order_page(client_of(buyer), order)

    assert 'Sofort bezahlen' not in main
    assert 'Oder überweisen' not in main
    assert 'gv-pay' not in main
    assert RELEASE_HINT not in main
    assert '<h2>Zahlungshinweis</h2>' in main
    assert f'Verwendungszweck {order.order_number}</p>' in main
    for element_id in PAYPAL_IDS + STRIPE_IDS:
        assert element_id not in html


def test_missing_payment_instructions_show_a_notice(
    make_plain_order, buyer, client_of
):
    order = make_plain_order(buyer)

    _, main = _order_page(client_of(buyer), order)

    notice = main.index('Zahlungsanweisungen nicht gefunden.')
    assert main.index('<h2>Zahlungshinweis</h2>') < notice


@pytest.mark.parametrize('state', ['paid', 'canceled'])
def test_settled_orders_have_no_payment_part(
    enable_gateways,
    instructions,
    make_plain_order,
    buyer,
    client_of,
    state,
):
    enable_gateways('paypal', 'stripe')
    order = make_plain_order(buyer)
    if state == 'paid':
        order_command_service.mark_order_as_paid(
            order.id, 'bank_transfer', buyer
        ).unwrap()
    else:
        order_command_service.cancel_order(
            order.id, buyer, 'Doch nicht'
        ).unwrap()

    html, main = _order_page(client_of(buyer), order)

    assert order.order_number in _title(main)
    for text in ('Danke', 'gv-pay', 'überweisen', 'Zahlungshinweis', 'gv-bank'):
        assert text not in main
    for text in PAYPAL_IDS + STRIPE_IDS + (PAYPAL_SCRIPT, STRIPE_SCRIPT):
        assert text not in html


@pytest.mark.parametrize(
    ('method', 'label'),
    [
        ('paypal', 'PayPal'),
        ('stripe', 'Stripe'),
        ('bank_transfer', 'Überweisung'),
    ],
)
def test_paid_order_names_the_payment_method(
    make_plain_order, buyer, client_of, method, label
):
    order = make_plain_order(buyer)
    order_command_service.mark_order_as_paid(order.id, method, buyer).unwrap()

    _, main = _order_page(client_of(buyer), order)

    assert f'<div class="data-value">{label}</div>' in main
