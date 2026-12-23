"""
tests.integration.blueprints.site.genial_verplant.test_draft_orders
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

import re

from byceps.services.shop.storefront import storefront_service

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
