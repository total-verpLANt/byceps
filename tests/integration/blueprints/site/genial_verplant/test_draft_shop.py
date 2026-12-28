"""
tests.integration.blueprints.site.genial_verplant.test_draft_shop
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

import re

from moneyed import EUR, Money
import pytest
from sqlalchemy import delete, select

from byceps.database import db
from byceps.services.email import email_config_service
from byceps.services.shop.order.dbmodels.order import DbLineItem, DbOrder
from byceps.services.shop.order.log.dbmodels import DbOrderLogEntry
from byceps.services.shop.product import product_service
from byceps.services.shop.product.dbmodels.attached_product import (
    DbAttachedProduct,
)
from byceps.services.shop.storefront import storefront_service
from byceps.services.site import site_service

from .conftest import SEC_FETCH_SITE, update_site
from .test_ticket_sale import (  # noqa: F401
    buyer,
    catalog,
    client_of,
    fetch,
    make_sale_product,
    sale_brand,
    sale_category,
    sale_shop,
    storefront,
    upcoming_party,
)


ADDRESS = {
    'company': '',
    'first_name': 'Alex',
    'last_name': 'Muster',
    'street': 'Beispielweg 5',
    'postal_code': '26919',
    'city': 'Brake',
    'country': 'Deutschland',
}


def _main(html):
    return html[html.index('<main') : html.index('</main>')]


def _form_data(product, quantity, **changes):
    return ADDRESS | {f'product_{product.id}': str(quantity)} | changes


def _section(main, step):
    found = re.search(
        rf'<section data-gv-step="{step}".*?</section>', main, re.DOTALL
    )
    assert found, step
    return found.group()


def _row(main, product):
    start = main.index(f'data-gv-product="{product.id}"')
    end = main.find('data-gv-product="', start + 30)
    return main[start : end if end != -1 else main.index('</section>', start)]


@pytest.fixture
def mail_config(sale_brand):
    """Placing an order mails the buyer."""
    email_config_service.set_config(sale_brand.id, 'noreply@example.com')
    yield
    email_config_service.delete_config(sale_brand.id)


@pytest.fixture
def placed_orders(sale_shop, make_sale_product):
    """Return the orders placed through the site and delete them again."""
    shop, _ = sale_shop

    def _find():
        return db.session.scalars(
            select(DbOrder).filter_by(shop_id=shop.id)
        ).all()

    yield _find
    for order in _find():
        db.session.execute(delete(DbOrderLogEntry).filter_by(order_id=order.id))
        db.session.execute(
            delete(DbLineItem).filter_by(order_number=order.order_number)
        )
        db.session.execute(delete(DbOrder).filter_by(id=order.id))
    db.session.commit()


@pytest.fixture
def plain_storefront(gv_site, sale_shop, make_product):
    """Storefront without a catalog, offering a product with an attachment."""
    shop, sequence = sale_shop
    bundle = make_product(shop.id, name='Buendel')
    extra = make_product(shop.id, name='Beigabe')
    product_service.attach_product(extra.id, 3, bundle.id)
    storefront = storefront_service.create_storefront(
        f'plain-{bundle.item_number}', shop.id, sequence.id, closed=False
    )
    previous_id = site_service.get_site(gv_site.id).storefront_id
    update_site(gv_site.id, storefront_id=storefront.id)

    yield extra

    update_site(gv_site.id, storefront_id=previous_id)
    storefront_service.delete_storefront(storefront.id)
    db.session.execute(delete(DbAttachedProduct).filter_by(product_id=extra.id))
    db.session.commit()
    for product in bundle, extra:
        product_service.delete_product(product.id)


def test_order_form_posts_core_fields(
    make_sale_product, placed_orders, mail_config, buyer, client_of
):
    product = make_sale_product()
    client = client_of(buyer)

    main = _main(fetch(client, '/shop/order'))
    assert 'data-gv-subpage="shop"' in main
    assert re.search(r'<form action="/shop/order" method="post"', main)
    for name in ADDRESS:
        assert f'name="{name}"' in main
    select_tag = re.search(
        rf'<select [^>]*name="product_{product.id}"[^>]*>', main
    )
    assert select_tag and 'data-gv-quantity' in select_tag.group()
    assert 'data-gv-cents="3500"' in _row(main, product)

    response = client.post(
        '/shop/order', data=_form_data(product, 2), headers=SEC_FETCH_SITE
    )

    assert response.status_code == 302
    [order] = placed_orders()
    assert response.location.endswith(f'/shop/orders/{order.id}')
    assert [(item.product_id, item.quantity) for item in order.line_items] == [
        (product.id, 2)
    ]


def test_failed_order_marks_step(
    make_sale_product, placed_orders, buyer, client_of
):
    product = make_sale_product()
    client = client_of(buyer)

    response = client.post(
        '/shop/order',
        data=_form_data(product, 3, city=''),
        headers=SEC_FETCH_SITE,
    )

    assert response.status_code == 200
    main = _main(response.get_data(as_text=True))
    assert not placed_orders()
    assert 'form-control-block invalid' in _section(main, 'address')
    assert 'invalid' not in _section(main, 'quantity')
    assert '<option selected value="3">' in _row(main, product)


def test_unavailable_and_fixed_items(
    make_sale_product, buyer, client_of, request
):
    sold_out = make_sale_product(total_quantity=0)
    client = client_of(buyer)

    row = _row(_main(fetch(client, '/shop/order')), sold_out)
    assert 'currently not available' in row or 'nicht verfügbar' in row
    assert 'gv-qty' not in row
    assert 'data-gv-quantity' not in row

    # Attached products only show on a storefront without a catalog.
    extra = request.getfixturevalue('plain_storefront')
    main = _main(fetch(client, '/shop/order'))
    # The attachment is also orderable by itself; take its fixed row.
    [row] = [
        part
        for part in re.split(r'(?=<div class="gv-shop-row)', main)
        if f'data-gv-product="{extra.id}"' in part and 'data-gv-fixed' in part
    ]
    row = row.split('</section>')[0]
    assert 'data-gv-fixed="3"' in row
    assert '<b class="gv-shop-fixed">3 ×</b>' in row
    assert 'gv-qty' not in row
    assert f'name="product_{extra.id}"' not in row


def test_guest_sees_products_and_login(make_sale_product, make_client, gv_app):
    product = make_sale_product()
    client = make_client(gv_app)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'

    main = _main(fetch(client, '/shop/order'))

    assert product.name in _row(main, product)
    assert 'data-gv-shop="guest"' in main
    assert 'href="/authentication/log_in?next=/shop/order"' in main
    assert '<input type="number" min="0" max="10"' in _row(main, product)
    assert '<form' not in main


def test_guest_can_create_an_account(
    make_sale_product, make_client, gv_app, gv_site
):
    make_sale_product()
    client = make_client(gv_app)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    link = '<a class="gv-btn" href="/users/create">Konto erstellen</a>'

    main = _main(fetch(client, '/shop/order'))

    assert link in main
    assert main.index('Zum Anmelden') < main.index(link)

    allowed = site_service.get_site(gv_site.id).user_account_creation_enabled
    update_site(gv_site.id, user_account_creation_enabled=False)
    try:
        main = _main(fetch(client, '/shop/order'))
    finally:
        update_site(gv_site.id, user_account_creation_enabled=allowed)

    assert 'Konto erstellen' not in main
    assert 'Zum Anmelden' in main


def test_binding_button_text(
    make_sale_product, buyer, client_of, upcoming_party
):
    make_sale_product()

    main = _main(fetch(client_of(buyer), '/shop/order'))

    [submit] = re.findall(
        r'<(?:button|input)[^>]*type="submit"[^>]*>(.*?)</button>', main
    )
    assert submit == 'Jetzt kostenpflichtig bestellen'
    assert main.index('href="/agb"') < main.index('type="submit"')
    assert 'class="gv-admit"' in _section(main, 'quantity')
    assert 'Nur zu Besuch?' in _section(main, 'quantity')


def test_hostile_product_name_is_escaped(
    make_sale_product, buyer, client_of, make_client, gv_app
):
    make_sale_product(name='"><script>alert(1)</script>')
    guest = make_client(gv_app)

    for client in client_of(buyer), guest:
        main = _main(fetch(client, '/shop/order'))

        assert '<script>alert' not in main
        assert '"><script' not in main
        assert 'data-gv-name="&#34;&gt;&lt;script&gt;' in main


@pytest.mark.parametrize(
    ('language', 'locale', 'price'),
    [('de', 'de', '12,00 €'), ('en', 'en', '€12.00')],
)
def test_script_locale_matches_price_format(
    make_sale_product, buyer, client_of, language, locale, price
):
    make_sale_product(total_quantity=10, price=Money('12.00', EUR))
    client = client_of(buyer)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = language

    main = _main(fetch(client, '/shop/order'))

    assert f'data-gv-locale="{locale}"' in main
    assert f'<small>{price} pro ' in main.replace('\xa0', ' ')
