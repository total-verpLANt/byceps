"""
byceps.services.ticket_sale.ticket_sale_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Read-only.
"""

from datetime import datetime

from byceps.services.party.models import Party
from byceps.services.shop.catalog import catalog_service
from byceps.services.shop.catalog.models import CatalogID
from byceps.services.shop.order import order_service
from byceps.services.shop.order.models.order import OrderID
from byceps.services.shop.product import product_service
from byceps.services.shop.product.models import Product
from byceps.services.shop.storefront import storefront_service
from byceps.services.shop.storefront.models import StorefrontID
from byceps.services.ticketing import ticket_category_service, ticket_service
from byceps.services.ticketing.models.ticket import TicketCategoryID
from byceps.services.user.models import UserID

from . import ticket_sale_domain_service
from .models import SaleState, TicketSale


def get_ticket_sale(
    party: Party,
    storefront_id: StorefrontID | None,
    user_id: UserID | None,
    now: datetime,
) -> TicketSale:
    """Return the ticket sale state of the party; `now` must be naive UTC."""
    category_ids = {
        category.id
        for category in ticket_category_service.get_categories_for_party(
            party.id
        )
    }

    storefront = (
        storefront_service.find_storefront(storefront_id)
        if storefront_id
        else None
    )

    state, product = SaleState.none, None
    if storefront and not storefront.closed and storefront.catalog:
        state, product = ticket_sale_domain_service.determine_sale(
            _get_catalog_products(storefront.catalog.id), category_ids, now
        )

    open_order_id = None
    has_ticket = False
    if user_id:
        if storefront:
            open_order_id = _find_open_order_id(
                user_id, storefront.id, category_ids
            )
        has_ticket = any(
            not ticket.revoked
            for ticket in ticket_service.get_tickets_related_to_user_for_party(
                user_id, party.id
            )
        )

    return TicketSale(
        state=state,
        phase=ticket_sale_domain_service.determine_party_phase(
            party.starts_at, party.ends_at, now
        ),
        price=product.price if product else None,
        starts_at=(
            product.available_from
            if product and state == SaleState.announced
            else None
        ),
        open_order_id=open_order_id,
        has_ticket=has_ticket,
    )


def _get_catalog_products(catalog_id: CatalogID) -> list[Product]:
    collections = catalog_service.get_product_collections_for_catalog(
        catalog_id,
        only_currently_available=False,
        only_directly_orderable=True,
        only_not_requiring_separate_order=True,
    )
    return [
        item.product for collection in collections for item in collection.items
    ]


def _find_open_order_id(
    user_id: UserID,
    storefront_id: StorefrontID,
    category_ids: set[TicketCategoryID],
) -> OrderID | None:
    """Return the newest open order with a ticket for one of the categories."""
    for item in order_service.get_orders_placed_by_user_for_storefront(
        user_id, storefront_id
    ):
        if not item.is_open:
            continue

        order = order_service.get_order(item.id)
        products = product_service.get_products(
            {line_item.product_id for line_item in order.line_items}
        )
        if any(
            ticket_sale_domain_service.is_party_ticket_order_product(
                product, category_ids
            )
            for product in products
        ):
            return order.id

    return None
