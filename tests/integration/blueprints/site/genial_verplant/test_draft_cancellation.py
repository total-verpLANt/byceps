"""
tests.integration.blueprints.site.genial_verplant.test_draft_cancellation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

import re

from moneyed import EUR, Money
import pytest
from sqlalchemy import delete

from byceps.database import db
from byceps.services.email import email_config_service
from byceps.services.party import party_setting_service
from byceps.services.shop.cancellation_request import (
    cancellation_request_service,
)
from byceps.services.shop.cancellation_request.dbmodels import (
    DbCancellationRequest,
)
from byceps.services.shop.order import order_command_service, order_service
from byceps.services.shop.order.dbmodels.order import DbLineItem, DbOrder
from byceps.services.shop.order.dbmodels.payment import DbPayment
from byceps.services.shop.order.log.dbmodels import DbOrderLogEntry
from byceps.services.shop.product import product_service

from tests.helpers.shop import create_orderer, place_order

from .conftest import SEC_FETCH_SITE
from .test_ticket_sale import (  # noqa: F401
    buyer,
    catalog,
    client_of,
    fetch,
    sale_brand,
    sale_shop,
    storefront,
)


SETTING = 'order_cancellation_requesting_enabled'
NAME = 'Pizzagutschein'
CHOICES = '/request_cancellation'

# (page, needs a paid order)
PAGES = [
    ('/cancel', False),
    (CHOICES, True),
    (f'{CHOICES}/donate_everything', True),
    ('/request_partial_refund', True),
    ('/request_full_refund', True),
]


@pytest.fixture
def returns_enabled(gv_party):
    previous = party_setting_service.find_setting_value(gv_party.id, SETTING)
    party_setting_service.create_or_update_setting(gv_party.id, SETTING, 'true')
    yield
    if previous is None:
        party_setting_service.remove_setting(gv_party.id, SETTING)
    else:
        party_setting_service.create_or_update_setting(
            gv_party.id, SETTING, previous
        )


@pytest.fixture
def mail_config(sale_brand):
    """Cancelling an order mails the buyer."""
    email_config_service.set_config(sale_brand.id, 'noreply@example.com')
    yield
    email_config_service.delete_config(sale_brand.id)


@pytest.fixture
def make_shop_order(sale_shop, storefront, make_product, make_user, buyer):
    """Place an order of the buyer for two plain products."""
    shop, _ = sale_shop
    created = []

    def _wrapper(*, paid=False, name=NAME):
        product = make_product(shop.id, name=name, price=Money('12.50', EUR))
        order = place_order(
            shop, storefront, create_orderer(buyer), [(product, 2)]
        )
        created.append((order, product))
        if paid:
            order_command_service.mark_order_as_paid(
                order.id, 'bank_transfer', make_user()
            ).unwrap()
        return order

    yield _wrapper
    for order, product in created:
        db.session.execute(delete(DbPayment).filter_by(order_id=order.id))
        db.session.execute(
            delete(DbCancellationRequest).filter_by(order_id=order.id)
        )
        db.session.execute(delete(DbOrderLogEntry).filter_by(order_id=order.id))
        db.session.execute(
            delete(DbLineItem).filter_by(order_number=order.order_number)
        )
        db.session.execute(delete(DbOrder).filter_by(id=order.id))
        db.session.commit()
        product_service.delete_product(product.id)


def _main(html):
    return html[html.index('<main') : html.index('</main>')]


def _url(order, page=''):
    return f'/shop/orders/{order.id}{page}'


def _form(main, action):
    found = re.search(
        rf'<form action="{action}" method="post">.*?</form>', main, re.DOTALL
    )
    assert found, main
    return found.group()


def _assert_layout(main):
    found = re.search(
        r'<div class="gv-split">\s*<section>(.*?)</section>'
        r'\s*<section class="gv-paper gv-order-summary">\s*<h2>Deine Bestellung</h2>'
        r'(.*?)</section>\s*</div>',
        main,
        re.DOTALL,
    )
    assert found, main
    content, summary = found.groups()
    assert '<form' not in summary
    return content, summary.replace('\xa0', ' ')


@pytest.mark.parametrize(('page', 'paid'), PAGES)
def test_pages_show_form_and_summary(
    returns_enabled, make_shop_order, buyer, client_of, page, paid
):
    order = make_shop_order(paid=paid)

    main = _main(fetch(client_of(buyer), _url(order, page)))

    _, summary = _assert_layout(main)
    assert f'<span>2 × {NAME}</span> <b>25,00 €</b>' in summary
    assert '<b>Gesamt</b> <strong>25,00 €</strong>' in summary
    assert 'style=' not in main
    assert '<table' not in main


def test_choices_lead_to_the_three_forms(
    returns_enabled, make_shop_order, buyer, client_of
):
    order = make_shop_order(paid=True)

    main = _main(fetch(client_of(buyer), _url(order, CHOICES)))

    content, _ = _assert_layout(main)
    rows = re.findall(
        r'<a class="gv-line" href="([^"]*)"><b>([^<]*)</b><svg', content
    )
    assert rows == [
        (
            _url(order, f'{CHOICES}/donate_everything'),
            'Den gesamten Bestellbetrag spenden',
        ),
        (
            _url(order, '/request_partial_refund'),
            'Einen Teil des Bestellbetrags spenden',
        ),
        (_url(order, '/request_full_refund'), 'Nichts spenden'),
    ]


@pytest.mark.parametrize(
    ('page', 'paid', 'target', 'names'),
    [
        ('/cancel', False, '/cancel', ['reason']),
        (f'{CHOICES}/donate_everything', True, CHOICES, []),
        (
            '/request_partial_refund',
            True,
            '/request_partial_refund',
            ['amount_donation', 'recipient_name', 'recipient_iban'],
        ),
        (
            '/request_full_refund',
            True,
            '/request_full_refund',
            ['recipient_name', 'recipient_iban'],
        ),
    ],
)
def test_forms_keep_fields_and_targets(
    returns_enabled,
    make_shop_order,
    buyer,
    client_of,
    page,
    paid,
    target,
    names,
):
    order = make_shop_order(paid=paid)

    main = _main(fetch(client_of(buyer), _url(order, page)))

    content, _ = _assert_layout(main)
    form = _form(content, _url(order, target))
    assert re.findall(r' name="([^"]*)"', form) == names
    assert len(re.findall(r'<button type="submit"', form)) == 1
    if 'amount_donation' in names:
        assert re.search(r'<input class="form-control gv-amount"', form)
    if 'recipient_iban' in names:
        assert '<div class="gv-refund-fields">' in form
        assert re.search(r'<form [^>]*>\s*<div class="main-body-box">', form)


@pytest.mark.parametrize(
    ('page', 'paid', 'data', 'kept'),
    [
        ('/cancel', False, {'reason': ''}, None),
        (
            '/request_partial_refund',
            True,
            {
                'amount_donation': '5',
                'recipient_name': 'Alex Muster',
                'recipient_iban': '',
            },
            'value="Alex Muster"',
        ),
        (
            '/request_full_refund',
            True,
            {'recipient_name': 'Alex Muster', 'recipient_iban': ''},
            'value="Alex Muster"',
        ),
    ],
)
def test_refused_input_shows_errors_in_the_layout(
    returns_enabled,
    make_shop_order,
    buyer,
    client_of,
    page,
    paid,
    data,
    kept,
):
    order = make_shop_order(paid=paid)

    response = client_of(buyer).post(
        _url(order, page), data=data, headers=SEC_FETCH_SITE
    )

    assert response.status_code == 200
    content, _ = _assert_layout(_main(response.get_data(as_text=True)))
    form = _form(content, _url(order, page))
    assert 'class="form-errors"' in form
    if kept:
        assert kept in form
    assert not order_service.get_order(order.id).is_canceled


def test_valid_reason_cancels_the_order(
    make_shop_order, mail_config, buyer, client_of
):
    order = make_shop_order()

    response = client_of(buyer).post(
        _url(order, '/cancel'),
        data={'reason': 'Ich kann leider nicht kommen.'},
        headers=SEC_FETCH_SITE,
    )

    assert response.status_code == 302
    assert response.location.endswith(_url(order))
    assert order_service.get_order(order.id).is_canceled


@pytest.mark.parametrize(('page', 'paid'), PAGES)
def test_hostile_product_name_is_escaped(
    returns_enabled, make_shop_order, buyer, client_of, page, paid
):
    order = make_shop_order(paid=paid, name='"><script>alert(1)</script>')

    main = _main(fetch(client_of(buyer), _url(order, page)))

    assert '<script>alert' not in main
    assert '&#34;&gt;&lt;script&gt;alert(1)' in main


def test_order_page_offers_return_until_requested(
    returns_enabled, sale_shop, make_shop_order, buyer, client_of
):
    order = make_shop_order(paid=True)
    client = client_of(buyer)
    link = f'href="{_url(order, CHOICES)}"'
    notice = 'Uhr eine Stornierung angefordert'

    main = _main(fetch(client, _url(order)))
    assert link in main
    assert notice not in main

    cancellation_request_service.create_request_for_full_refund(
        sale_shop[0].id,
        order.id,
        order.order_number,
        order.total_amount.amount,
        'Alex Muster',
        'DE02120300000000202051',
    )

    main = _main(fetch(client, _url(order)))
    assert link not in main
    assert notice in main
