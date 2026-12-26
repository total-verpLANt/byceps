"""
byceps.services.ticket_sale.blueprints.site.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Sequence
from datetime import datetime

from flask import g, request

from byceps.services.seating import seating_area_service
from byceps.services.ticket_sale import ticket_sale_service
from byceps.services.ticket_sale.models import TicketSale
from byceps.services.ticketing import ticket_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.util.framework.blueprint import create_blueprint


blueprint = create_blueprint('ticket_sale', __name__)


@blueprint.app_template_global()
def get_ticket_sale() -> TicketSale | None:
    """Return the ticket sale of the site's party for the current visitor."""
    if g.party is None:
        return None

    cache_key = 'byceps.ticket_sale'
    if cache_key not in request.environ:
        request.environ[cache_key] = ticket_sale_service.get_ticket_sale(
            g.party,
            g.site.storefront_id,
            g.user.id if g.user.authenticated else None,
            datetime.utcnow(),
        )
    return request.environ[cache_key]


@blueprint.app_template_global()
def has_seating_plan() -> bool:
    """Tell if `/seating/` shows a plan, which takes at least one area."""
    if g.party is None:
        return False

    cache_key = 'byceps.has_seating_plan'
    if cache_key not in request.environ:
        request.environ[cache_key] = (
            seating_area_service.count_areas_for_party(g.party.id) > 0
        )
    return request.environ[cache_key]


@blueprint.app_template_global()
def get_own_and_managed_tickets() -> Sequence[DbTicket]:
    """Return the tickets the current visitor owns or manages for the party."""
    if g.party is None or not g.user.authenticated:
        return []

    cache_key = 'byceps.own_and_managed_tickets'
    if cache_key not in request.environ:
        request.environ[cache_key] = [
            ticket
            for ticket in ticket_service.get_tickets_related_to_user_for_party(
                g.user.id, g.party.id
            )
            if not ticket.revoked
            and g.user.id
            in (
                ticket.owned_by_id,
                ticket.user_managed_by_id,
                ticket.seat_managed_by_id,
            )
        ]
    return request.environ[cache_key]
