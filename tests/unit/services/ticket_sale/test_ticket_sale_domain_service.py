"""
tests.unit.services.ticket_sale.test_ticket_sale_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from moneyed import EUR, Money
import pytest

from byceps.services.shop.product.models import Product, ProductType
from byceps.services.ticket_sale import ticket_sale_domain_service
from byceps.services.ticket_sale.models import PartyPhase, SaleState


NOW = datetime(2027, 1, 15, 12, 0)
PAST = NOW - timedelta(days=1)
LATER_PAST = NOW - timedelta(hours=1)
FUTURE = NOW + timedelta(days=1)
LATER_FUTURE = NOW + timedelta(days=2)

CATEGORY_ID = UUID('01890000-0000-7000-8000-000000000001')
FOREIGN_ID = UUID('01890000-0000-7000-8000-000000000002')


def _product(
    number: int = 1,
    *,
    type_=ProductType.ticket,
    type_params=None,
    start=None,
    end=None,
    quantity=10,
    archived=False,
) -> Product:
    if type_params is None:
        type_params = {'ticket_category_id': str(CATEGORY_ID)}

    return Product(
        id=UUID(int=number),
        shop_id='shop',
        item_number=f'A-{number}',
        type_=type_,
        type_params=type_params,
        name=f'Product {number}',
        price=Money('35.00', EUR),
        tax_rate=Decimal('0.19'),
        available_from=start,
        available_until=end,
        total_quantity=10,
        quantity=quantity,
        max_quantity_per_order=1,
        not_directly_orderable=False,
        separate_order_required=False,
        processing_required=True,
        archived=archived,
    )


_OPEN = _product()


# fmt: off
@pytest.mark.parametrize(
    ('products', 'expected_state', 'expected_number'),
    [
        ([], SaleState.none, None),
        ([_product(type_params={'ticket_category_id': str(FOREIGN_ID)})], SaleState.none, None),
        ([_product(type_params={})], SaleState.none, None),
        ([_product(type_=ProductType.ticket_bundle)], SaleState.none, None),
        ([_product(archived=True)], SaleState.none, None),
        ([_product(start=FUTURE)], SaleState.announced, 1),
        ([_OPEN], SaleState.open, 1),
        ([_OPEN, _OPEN], SaleState.open, 1),
        ([_product(start=NOW, end=FUTURE)], SaleState.open, 1),
        ([_product(start=PAST, end=NOW)], SaleState.closed, None),
        ([_product(quantity=0)], SaleState.sold_out, 1),
        ([_product(start=PAST, end=LATER_PAST)], SaleState.closed, None),
        ([_product(1), _product(2)], SaleState.none, None),
        ([_product(1, quantity=0), _product(2)], SaleState.open, 2),
        ([_product(1), _product(2, quantity=0)], SaleState.open, 1),
        ([_product(1, quantity=0), _product(2, quantity=0)], SaleState.sold_out, None),
        ([_product(1, quantity=0), _product(2, start=FUTURE)], SaleState.announced, 2),
        ([_product(1, start=FUTURE), _product(2, start=FUTURE)], SaleState.none, None),
        ([_product(1, start=LATER_FUTURE), _product(2, start=FUTURE)], SaleState.announced, 2),
        ([_product(1, end=PAST), _product(2, start=FUTURE)], SaleState.announced, 2),
        ([_product(1), _product(2, start=FUTURE)], SaleState.open, 1),
    ],
)
# fmt: on
def test_determine_sale(products, expected_state, expected_number):
    state, product = ticket_sale_domain_service.determine_sale(
        products, {CATEGORY_ID}, NOW
    )

    assert state == expected_state
    assert (product.id.int if product else None) == expected_number


STARTS_AT = datetime(2027, 4, 9, 16, 0)
ENDS_AT = datetime(2027, 4, 11, 12, 0)
SECOND = timedelta(seconds=1)


# fmt: off
@pytest.mark.parametrize(
    ('now', 'expected'),
    [
        (STARTS_AT - SECOND, PartyPhase.before),
        (STARTS_AT,          PartyPhase.running),
        (STARTS_AT + SECOND, PartyPhase.running),
        (ENDS_AT - SECOND,   PartyPhase.running),
        (ENDS_AT,            PartyPhase.running),
        (ENDS_AT + SECOND,   PartyPhase.over),
    ],
)
# fmt: on
def test_party_phase(now, expected):
    phase = ticket_sale_domain_service.determine_party_phase(
        STARTS_AT, ENDS_AT, now
    )

    assert phase == expected


# fmt: off
@pytest.mark.parametrize(
    ('product', 'expected'),
    [
        (_product(), True),
        (_product(type_=ProductType.ticket_bundle), True),
        (_product(type_=ProductType.other), False),
        (_product(type_=ProductType.ticket_bundle, type_params={'ticket_category_id': str(FOREIGN_ID)}), False),
    ],
)
# fmt: on
def test_is_party_ticket_order_product(product, expected):
    actual = ticket_sale_domain_service.is_party_ticket_order_product(
        product, {CATEGORY_ID}
    )

    assert actual == expected
