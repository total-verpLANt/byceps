"""
byceps.services.ticket_sale.ticket_sale_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Iterable, Set as AbstractSet
from datetime import datetime

from byceps.services.shop.product.models import Product, ProductType
from byceps.services.ticketing.models.ticket import TicketCategoryID

from .models import PartyPhase, SaleState


def is_party_ticket_product(
    product: Product, category_ids: AbstractSet[TicketCategoryID]
) -> bool:
    """Tell if the product creates single tickets of one of the categories."""
    return product.type_ == ProductType.ticket and _has_category(
        product, category_ids
    )


def is_party_ticket_order_product(
    product: Product, category_ids: AbstractSet[TicketCategoryID]
) -> bool:
    """Tell if ordering the product means ordering tickets, bundles included."""
    return product.type_ in (
        ProductType.ticket,
        ProductType.ticket_bundle,
    ) and _has_category(product, category_ids)


def _has_category(
    product: Product, category_ids: AbstractSet[TicketCategoryID]
) -> bool:
    return str(product.type_params.get('ticket_category_id')) in {
        str(category_id) for category_id in category_ids
    }


def determine_sale(
    products: Iterable[Product],
    category_ids: AbstractSet[TicketCategoryID],
    now: datetime,
) -> tuple[SaleState, Product | None]:
    """Return the sale state and its product; `now` must be naive UTC."""
    candidates = list(
        {
            product.id: product
            for product in products
            if not product.archived
            and is_party_ticket_product(product, category_ids)
        }.values()
    )
    if not candidates:
        return SaleState.none, None

    # Same boundaries as core: start inclusive, end exclusive.
    available = [
        product
        for product in candidates
        if (product.available_from is None or product.available_from <= now)
        and (product.available_until is None or now < product.available_until)
    ]
    buyable = [product for product in available if product.quantity >= 1]
    if len(buyable) > 1:
        return SaleState.none, None
    if buyable:
        return SaleState.open, buyable[0]

    # A known future sale start takes priority over a sold-out product.
    upcoming = [
        (product.available_from, product)
        for product in candidates
        if product.available_from is not None and product.available_from > now
    ]
    if upcoming:
        earliest = min(start for start, _ in upcoming)
        first = [product for start, product in upcoming if start == earliest]
        if len(first) > 1:
            return SaleState.none, None
        return SaleState.announced, first[0]

    if available:
        # Several products name no single price.
        return SaleState.sold_out, available[0] if len(available) == 1 else None

    return SaleState.closed, None


def determine_party_phase(
    starts_at: datetime, ends_at: datetime, now: datetime
) -> PartyPhase:
    """Return the party's phase; all arguments must be naive UTC."""
    if now < starts_at:
        return PartyPhase.before
    if now > ends_at:
        return PartyPhase.over
    return PartyPhase.running
