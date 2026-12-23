"""
byceps.services.ticket_sale.models
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from enum import auto, Enum

from moneyed import Money

from byceps.services.shop.order.models.order import OrderID


class SaleState(Enum):
    none = auto()
    announced = auto()
    open = auto()
    sold_out = auto()
    closed = auto()


class PartyPhase(Enum):
    before = auto()
    running = auto()
    over = auto()


@dataclass(frozen=True, kw_only=True)
class TicketSale:
    state: SaleState
    phase: PartyPhase
    price: Money | None = None  # announced, open, sold_out only
    starts_at: datetime | None = None  # announced only, naive UTC
    open_order_id: OrderID | None = None
    has_ticket: bool = False
