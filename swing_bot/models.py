from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Account:
    account_id: str
    account_type: str


@dataclass(frozen=True)
class Position:
    symbol: str
    quantity: Decimal
    cost_price: Decimal
    last_price: Decimal
    unrealized_pnl: Decimal
    instrument: str


@dataclass(frozen=True)
class WorkingOrder:
    client_order_id: str
    order_id: str | None
    symbol: str
    side: str
    status: str
    quantity: Decimal
    filled_price: Decimal | None
    limit_price: Decimal | None
    filled_quantity: Decimal | None = None


@dataclass(frozen=True)
class OrderIntent:
    client_order_id: str
    symbol: str
    side: str
    quantity: Decimal
    limit_price: Decimal
    order_type: str
    entrust_type: str
    cash_amount: Decimal | None
    reason: str


@dataclass(frozen=True)
class Placement:
    client_order_id: str
    order_id: str | None
    status: str
    filled_price: Decimal | None
    filled_quantity: Decimal | None


@dataclass(frozen=True)
class Size:
    quantity: Decimal
    limit_price: Decimal
    order_type: str
    entrust_type: str
    cash_amount: Decimal | None
