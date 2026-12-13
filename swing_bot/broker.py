from __future__ import annotations

import logging
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Protocol

from swing_bot.bars import Bar, aggregate_minutes, completed_session_bars, parse_ohlcv
from swing_bot.calendar import NY, OPEN, as_ny, close_time
from swing_bot.models import Account, OrderIntent, Placement, Position, WorkingOrder

US_REGION = "us"
US_ENDPOINT = "api.webull.com"
OPEN_STATUSES = frozenset({"PENDING", "SUBMITTED", "PARTIAL_FILLED"})
# Production quotas from developer.webull.com/apis/docs/rate-limits/.
# Each gap stays under the quota so one retry still fits in the window.
INTERVALS = {
    "accounts": 3.1,  # 10/30s
    "balance": 1.1,  # 2/2s
    "positions": 1.1,  # 2/2s
    "open_orders": 1.1,  # 2/2s
    "order": 1.1,  # 2/2s
    "quotes": 0.21,  # snapshot 300/60s
    "bars": 0.21,  # historical bars 300/60s
    "place": 0.11,  # 600/60s
    "cancel": 0.11,  # 600/60s
}
BACKOFF_SECONDS = (1, 2, 4)


class BrokerError(Exception):
    pass


class Broker(Protocol):
    fractional_shares: bool

    def accounts(self) -> list[Account]: ...

    def balance(self, account_id: str) -> Any: ...

    def positions(self, account_id: str) -> list[Position]: ...

    def open_orders(self, account_id: str) -> list[WorkingOrder]: ...

    def quotes(self, symbols: list[str]) -> dict[str, Decimal]: ...

    def daily_closes(self, symbols: list[str], count: int) -> dict[str, list[Decimal]]: ...

    def session_bars(self, symbols: list[str], now: datetime) -> dict[str, list[Bar]]: ...

    def premarket_quotes(self, symbols: list[str]) -> dict[str, tuple[Decimal, Decimal | None]]: ...

    def place(self, account_id: str, intent: OrderIntent) -> Placement: ...

    def cancel(self, account_id: str, client_order_id: str) -> None: ...

    def order(self, account_id: str, client_order_id: str) -> WorkingOrder | None: ...


class WebullBroker:
    fractional_shares = True

    def __init__(self, app_key: str, app_secret: str) -> None:
        self._secrets = (app_key, app_secret)
        self._gate = RateGate(time.sleep, time.monotonic)
        try:
            self._trade, self._data, self._category, self._timespan = _connect(app_key, app_secret)
        except Exception as exc:
            raise BrokerError(redact(str(exc), self._secrets)) from None

    def accounts(self) -> list[Account]:
        return self._call("accounts", lambda: parse_accounts(_ok(self._trade.account_v2.get_account_list())))

    def balance(self, account_id: str) -> Any:
        return self._call("balance", lambda: _ok(self._trade.account_v2.get_account_balance(account_id)))

    def positions(self, account_id: str) -> list[Position]:
        return self._call(
            "positions",
            lambda: parse_positions(_ok(self._trade.account_v2.get_account_position(account_id))),
        )

    def open_orders(self, account_id: str) -> list[WorkingOrder]:
        def fetch() -> list[WorkingOrder]:
            found: list[WorkingOrder] = []
            page_key: str | None = None
            for page_number in range(5):
                if page_number:
                    self._gate.wait("open_orders")
                response = self._trade.order_v3.list_order_open(account_id, pagination_key=page_key)
                page, page_key = parse_order_page(_ok(response))
                found.extend(page)
                if not page_key:
                    break
            return [item for item in found if item.status in OPEN_STATUSES]

        return self._call("open_orders", fetch)

    def quotes(self, symbols: list[str]) -> dict[str, Decimal]:
        if not symbols:
            return {}
        return self._call(
            "quotes",
            lambda: parse_quotes(
                _ok(self._data.market_data.get_snapshot(symbols, self._category.US_STOCK.name))
            ),
        )

    def premarket_quotes(self, symbols: list[str]) -> dict[str, tuple[Decimal, Decimal | None]]:
        if not symbols:
            return {}
        return self._call(
            "quotes",
            lambda: parse_premarket(
                _ok(
                    self._data.market_data.get_snapshot(
                        symbols,
                        self._category.US_STOCK.name,
                        extend_hour_required=True,
                    )
                )
            ),
        )

    def daily_closes(self, symbols: list[str], count: int) -> dict[str, list[Decimal]]:
        if not symbols:
            return {}

        def fetch() -> dict[str, list[Decimal]]:
            response = self._data.market_data.get_batch_history_bar(
                symbols,
                self._category.US_STOCK.name,
                self._timespan.D.name,
                count + 5,
            )
            today = datetime.now(NY).date()
            parsed = parse_bars(_ok(response))
            closes: dict[str, list[Decimal]] = {}
            for symbol, bars in parsed.items():
                done = [close for bar_date, close in bars if bar_date is None or bar_date < today]
                closes[symbol] = done[-count:]
            return closes

        return self._call("bars", fetch)

    def session_bars(self, symbols: list[str], now: datetime) -> dict[str, list[Bar]]:
        """Completed 3-minute candles for today's regular session.

        SDK 3.1.2 Timespan has M1 and M5, not M3. When M3 is absent the call
        requests M1 bars from 09:30 ET and aggregates them. An in-progress
        candle is never returned.
        """
        if not symbols:
            return {}

        def fetch() -> dict[str, list[Bar]]:
            ny = as_ny(now)
            span = intraday_timespan(self._timespan)
            open_at = datetime.combine(ny.date(), OPEN, tzinfo=NY)
            response = self._data.market_data.get_batch_history_bar(
                symbols,
                self._category.US_STOCK.name,
                span,
                500 if span == "M1" else 160,
                start_time=int(open_at.timestamp() * 1000),
            )
            parsed = parse_ohlcv(_ok(response))
            session_close = close_time(ny.date())
            built: dict[str, list[Bar]] = {}
            for symbol in symbols:
                raw = parsed.get(symbol, [])
                if span == "M1":
                    built[symbol] = aggregate_minutes(raw, now, ny.date(), session_close, 3)
                else:
                    built[symbol] = completed_session_bars(raw, now, ny.date(), session_close, 3)
            return built

        return self._call("bars", fetch)

    def place(self, account_id: str, intent: OrderIntent) -> Placement:
        return self._call(
            "place",
            lambda: parse_placement(
                _ok(self._trade.order_v3.place_order(account_id, [order_payload(intent)])),
                intent.client_order_id,
            ),
        )

    def cancel(self, account_id: str, client_order_id: str) -> None:
        self._call("cancel", lambda: _ok(self._trade.order_v3.cancel_order(account_id, client_order_id)))

    def order(self, account_id: str, client_order_id: str) -> WorkingOrder | None:
        def fetch() -> WorkingOrder | None:
            response = self._trade.order_v3.get_order_detail(account_id, client_order_id)
            page, _page_key = parse_order_page(_ok(response))
            for item in page:
                if item.client_order_id == client_order_id:
                    return item
            return page[0] if page else None

        return self._call("order", fetch)

    def _call(self, bucket: str, fn: Callable[[], Any]) -> Any:
        return limited_call(fn, bucket=bucket, gate=self._gate, secrets=self._secrets)


def intraday_timespan(timespan_type: type) -> str:
    """Prefer a native 3-minute bar. SDK 3.1.2 has no M3, so the caller uses M1."""
    native = getattr(timespan_type, "M3", None)
    if native is not None:
        return str(native.name)
    minute = getattr(timespan_type, "M1", None)
    if minute is None:
        raise BrokerError("Webull timespan has neither M3 nor M1")
    return str(minute.name)


def order_payload(intent: OrderIntent) -> dict[str, str]:
    body: dict[str, str] = {
        "client_order_id": intent.client_order_id,
        "combo_type": "NORMAL",
        "symbol": intent.symbol,
        "instrument_type": "EQUITY",
        "market": "US",
        "order_type": intent.order_type,
        "side": intent.side,
        "time_in_force": "DAY",
        "support_trading_session": "CORE",
        "entrust_type": intent.entrust_type,
    }
    if intent.entrust_type == "AMOUNT":
        if intent.cash_amount is None:
            raise BrokerError("amount order is missing cash_amount")
        body["total_cash_amount"] = f"{intent.cash_amount.quantize(Decimal('0.01'))}"
    else:
        body["quantity"] = _num(intent.quantity)
    if intent.order_type == "LIMIT":
        body["limit_price"] = f"{intent.limit_price.quantize(Decimal('0.01'))}"
    return body


def parse_accounts(payload: Any) -> list[Account]:
    rows = _rows(payload, ("accounts", "data", "result"))
    accounts: list[Account] = []
    for row in rows:
        account_id = str(row.get("account_id") or "").strip()
        if not account_id:
            continue
        accounts.append(Account(account_id, str(row.get("account_type") or "")))
    return accounts


def parse_positions(payload: Any) -> list[Position]:
    positions: list[Position] = []
    for row in _rows(payload, ("positions", "data", "result")):
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        quantity = _dec(row.get("quantity"))
        cost = _dec(row.get("cost_price"))
        last_raw = row.get("last_price")
        last = _dec(last_raw) if last_raw not in (None, "") else cost
        if row.get("unrealized_profit_loss") not in (None, ""):
            unrealized = _dec(row.get("unrealized_profit_loss"))
        else:
            unrealized = (last - cost) * quantity
        positions.append(
            Position(
                symbol=symbol,
                quantity=quantity,
                cost_price=cost,
                last_price=last,
                unrealized_pnl=unrealized,
                instrument=str(row.get("instrument_type") or "").upper(),
            )
        )
    return positions


def parse_order_page(payload: Any) -> tuple[list[WorkingOrder], str | None]:
    page_key = None
    rows: list[Any]
    if isinstance(payload, dict):
        raw_key = payload.get("pagination_key")
        page_key = str(raw_key) if raw_key else None
        if isinstance(payload.get("data"), list):
            rows = payload["data"]
        elif isinstance(payload.get("orders"), list) and "symbol" not in payload:
            rows = payload["orders"]
        elif "symbol" in payload or "status" in payload:
            rows = [payload]
        else:
            rows = []
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    orders: list[WorkingOrder] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        nested = row.get("orders")
        if isinstance(nested, list):
            for item in nested:
                parsed = _one_order(item)
                if parsed is not None:
                    orders.append(parsed)
            continue
        parsed = _one_order(row)
        if parsed is not None:
            orders.append(parsed)
    return orders, page_key


class RateGate:
    def __init__(self, sleep: Callable[[float], None], clock: Callable[[], float]) -> None:
        self.sleep = sleep
        self.clock = clock
        self._next: dict[str, float] = {}

    def wait(self, bucket: str) -> None:
        now = self.clock()
        delay = self._next.get(bucket, 0.0) - now
        if delay > 0:
            self.sleep(delay)
            now = self.clock()
        self._next[bucket] = now + INTERVALS[bucket]


def limited_call(fn: Callable[[], Any], *, bucket: str, gate: RateGate, secrets: tuple[str, ...] = ()) -> Any:
    for attempt in range(len(BACKOFF_SECONDS) + 1):
        gate.wait(bucket)
        try:
            return fn()
        except Exception as exc:
            message = redact(str(exc), secrets)
            if is_rate_limit(message) and attempt < len(BACKOFF_SECONDS):
                gate.sleep(BACKOFF_SECONDS[attempt])
                continue
            raise BrokerError(message) from None


def is_rate_limit(message: str) -> bool:
    text = message.upper()
    return "429" in text or "TOO_MANY_REQUESTS" in text


def parse_quotes(payload: Any) -> dict[str, Decimal]:
    quotes: dict[str, Decimal] = {}
    for row in _rows(payload, ("result", "data", "snapshots")):
        symbol = str(row.get("symbol") or "").upper()
        price = row.get("price")
        if symbol and price not in (None, ""):
            quotes[symbol] = Decimal(str(price))
    return quotes


def parse_premarket(payload: Any) -> dict[str, tuple[Decimal, Decimal | None]]:
    quotes: dict[str, tuple[Decimal, Decimal | None]] = {}
    for row in _rows(payload, ("result", "data", "snapshots")):
        symbol = str(row.get("symbol") or "").upper()
        price = _first_number(row, ("pre_market_price", "ext_price", "price"))
        if not symbol or price is None:
            continue
        previous = row.get("pre_close")
        quotes[symbol] = (
            price,
            Decimal(str(previous)) if previous not in (None, "") else None,
        )
    return quotes


def net_liquidation(payload: Any) -> Decimal | None:
    row = payload
    if isinstance(payload, dict):
        for key in ("data", "balance", "account"):
            if isinstance(payload.get(key), dict):
                row = payload[key]
                break
    if not isinstance(row, dict):
        return None
    value = _first_number(
        row,
        ("total_net_liquidation_value", "net_liquidation_value", "net_liquidation"),
    )
    if value is not None:
        return value
    assets = row.get("account_currency_assets")
    if isinstance(assets, list):
        for item in assets:
            if isinstance(item, dict):
                nested = _first_number(item, ("net_liquidation_value", "total_net_liquidation_value"))
                if nested is not None:
                    return nested
    return None


def _first_number(row: dict[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return Decimal(str(value))
    return None


def parse_bars(payload: Any) -> dict[str, list[tuple[date | None, Decimal]]]:
    grouped: dict[str, list[tuple[date | None, Decimal]]] = {}
    rows = payload.get("result") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return grouped
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").upper()
        bars = row.get("result") if isinstance(row.get("result"), list) else row.get("bars")
        if not symbol or not isinstance(bars, list):
            continue
        parsed: list[tuple[date | None, Decimal]] = []
        for bar in bars:
            if not isinstance(bar, dict) or bar.get("close") in (None, ""):
                continue
            parsed.append((_bar_date(bar.get("time")), Decimal(str(bar["close"]))))
        grouped[symbol] = parsed
    return grouped


def parse_placement(payload: Any, client_order_id: str) -> Placement:
    row = _placement_row(payload)
    filled_qty = row.get("filled_quantity")
    filled_price = row.get("filled_price")
    order_id = row.get("order_id")
    return Placement(
        client_order_id=str(row.get("client_order_id") or client_order_id),
        order_id=str(order_id) if order_id else None,
        status=str(row.get("status") or "SUBMITTED"),
        filled_price=Decimal(str(filled_price)) if filled_price not in (None, "") else None,
        filled_quantity=Decimal(str(filled_qty)) if filled_qty not in (None, "") else None,
    )


def balance_summary(payload: Any) -> str:
    row = payload
    if isinstance(payload, dict):
        for key in ("data", "balance", "account"):
            if isinstance(payload.get(key), dict):
                row = payload[key]
                break
    if not isinstance(row, dict):
        return "balance=ok"
    wanted = (
        "buying_power",
        "cash_balance",
        "total_cash",
        "total_net_liquidation_value",
        "net_liquidation",
        "total_asset",
        "total_market_value",
    )
    parts = [
        f"{key}={row[key]}"
        for key in wanted
        if key in row and not isinstance(row[key], (dict, list))
    ]
    return " ".join(parts) if parts else "balance=ok"


def redact(text: str, secrets: tuple[str, ...]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "***")
    return redacted


def _connect(app_key: str, app_secret: str):
    try:
        from webull.core.client import ApiClient
        from webull.data.common.category import Category
        from webull.data.common.timespan import Timespan
        from webull.data.data_client import DataClient
        from webull.trade.trade_client import TradeClient
    except ImportError as exc:
        raise BrokerError("install swing_bot/requirements.txt") from exc
    logging.getLogger("webull").setLevel(logging.CRITICAL)
    logging.getLogger("webull").propagate = False
    api = ApiClient(app_key, app_secret, US_REGION)
    # The SDK would otherwise log to stdout and write webull_*_sdk.log, including token lines.
    api._stream_logger_set = True
    api._file_logger_set = True
    api.add_endpoint(US_REGION, US_ENDPOINT)
    return TradeClient(api), DataClient(api), Category, Timespan


def _ok(response: Any) -> Any:
    status = getattr(response, "status_code", None)
    if status != 200:
        detail = getattr(response, "text", "")
        raise BrokerError(f"{status} {detail}".strip())
    try:
        return response.json()
    except Exception as exc:
        raise BrokerError(getattr(response, "text", "") or str(exc)) from exc


def _rows(payload: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
        if "account_id" in payload or "symbol" in payload:
            return [payload]
    return []


def _one_order(row: Any) -> WorkingOrder | None:
    if not isinstance(row, dict):
        return None
    symbol = str(row.get("symbol") or "").upper()
    client_order_id = str(row.get("client_order_id") or "")
    if not symbol or not client_order_id:
        return None
    order_id = row.get("order_id")
    filled = row.get("filled_price")
    limit = row.get("limit_price")
    filled_qty = row.get("filled_quantity")
    quantity = row.get("total_quantity", row.get("quantity"))
    return WorkingOrder(
        client_order_id=client_order_id,
        order_id=str(order_id) if order_id else None,
        symbol=symbol,
        side=str(row.get("side") or "").upper(),
        status=str(row.get("status") or "").upper(),
        quantity=_dec(quantity),
        filled_price=Decimal(str(filled)) if filled not in (None, "") else None,
        limit_price=Decimal(str(limit)) if limit not in (None, "") else None,
        filled_quantity=Decimal(str(filled_qty)) if filled_qty not in (None, "") else None,
    )


def _placement_row(payload: Any) -> dict[str, Any]:
    if isinstance(payload, list):
        return payload[0] if payload and isinstance(payload[0], dict) else {}
    if not isinstance(payload, dict):
        return {}
    for key in ("orders", "data"):
        nested = payload.get(key)
        if isinstance(nested, list) and nested:
            first = nested[0]
            if isinstance(first, dict) and isinstance(first.get("orders"), list) and first["orders"]:
                inner = first["orders"][0]
                return inner if isinstance(inner, dict) else {}
            if isinstance(first, dict):
                return first
    return payload


def _bar_date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _dec(value: Any, default: str | None = "0") -> Decimal:
    if value is None or value == "":
        if default is None:
            raise BrokerError("missing number")
        return Decimal(default)
    return Decimal(str(value))


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
