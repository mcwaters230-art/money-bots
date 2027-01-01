"""Read-only Webull session helpers.

This module opens the SDK client the same way ``swing_bot.broker`` does, and
exposes market data plus account reads. It has no order, cancel, or transfer
calls. The assistant package imports this module and must not import
``swing_bot.broker``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from swing_bot.bars import parse_bar_time
from swing_bot.calendar import NY

US_REGION = "us"
US_ENDPOINT = "api.webull.com"
INTERVALS = {
    "accounts": 3.1,
    "positions": 1.1,
    "quotes": 0.21,
    "bars": 0.21,
    "news": 0.21,
    "fundamentals": 0.21,
}
BACKOFF_SECONDS = (1, 2, 4)


class MarketDataError(Exception):
    pass


@dataclass(frozen=True)
class Snapshot:
    symbol: str
    last: Decimal | None
    previous_close: Decimal | None
    high: Decimal | None
    low: Decimal | None
    premarket_last: Decimal | None


@dataclass(frozen=True)
class DailyBar:
    day: date | None
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True)
class Headline:
    title: str
    source: str
    published: str


@dataclass(frozen=True)
class EarningsDate:
    symbol: str
    day: date
    when: str


class ReadOnlyWebull:
    """Snapshots, bars, news, calendars, and position symbols. No trading methods."""

    def __init__(self, app_key: str, app_secret: str) -> None:
        self._secrets = (app_key, app_secret)
        self._gate = RateGate(time.sleep, time.monotonic)
        try:
            self._data, self._trade, self._category, self._timespan = _connect_readonly(
                app_key, app_secret
            )
        except Exception as exc:
            raise MarketDataError(redact(str(exc), self._secrets)) from None

    def snapshots(self, symbols: list[str], *, extended: bool = False) -> dict[str, Snapshot]:
        if not symbols:
            return {}
        return self._call(
            "quotes",
            lambda: parse_snapshots(
                _ok(
                    self._data.market_data.get_snapshot(
                        symbols,
                        self._category.US_STOCK.name,
                        extend_hour_required=extended,
                    )
                )
            ),
        )

    def daily_bars(self, symbols: list[str], count: int) -> dict[str, list[DailyBar]]:
        if not symbols:
            return {}

        def fetch() -> dict[str, list[DailyBar]]:
            response = self._data.market_data.get_batch_history_bar(
                symbols,
                self._category.US_STOCK.name,
                self._timespan.D.name,
                count + 5,
            )
            return parse_daily_bars(_ok(response))

        return self._call("bars", fetch)

    def headlines(self, symbol: str, limit: int = 5) -> list[Headline]:
        def fetch() -> list[Headline]:
            payload = _ok(self._data.news.get_stock_news(symbol, self._category.US_STOCK.name))
            return parse_headlines(payload)[:limit]

        return self._call("news", fetch)

    def earnings(self, symbol: str) -> list[EarningsDate]:
        def fetch() -> list[EarningsDate]:
            payload = _ok(
                self._data.fundamentals.get_earnings_calendar(symbol, self._category.US_STOCK.name)
            )
            return parse_earnings(payload, symbol)

        return self._call("fundamentals", fetch)

    def economic_events(self, start: date, end: date) -> list[dict[str, Any]]:
        def fetch() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            page_key: str | None = None
            for _ in range(8):
                payload = _ok(
                    self._data.fundamentals.get_economic_calendars(
                        region="US",
                        start_date=start.isoformat(),
                        end_date=end.isoformat(),
                        pagination_key=page_key,
                    )
                )
                rows, page_key = parse_economic_page(payload)
                found.extend(rows)
                if not page_key:
                    break
            return found

        return self._call("fundamentals", fetch)

    def position_symbols(self) -> list[str]:
        def fetch() -> list[str]:
            accounts = parse_account_ids(_ok(self._trade.account_v2.get_account_list()))
            if not accounts:
                return []
            payload = _ok(self._trade.account_v2.get_account_position(accounts[0]))
            return parse_position_symbols(payload)

        self._gate.wait("accounts")
        return self._call("positions", fetch)

    def _call(self, bucket: str, fn: Callable[[], Any]) -> Any:
        return limited_call(fn, bucket=bucket, gate=self._gate, secrets=self._secrets)


def connect_api(app_key: str, app_secret: str):
    """Build a silenced ApiClient. Token files stay in the SDK default ``conf/`` dir."""
    try:
        from webull.core.client import ApiClient
    except ImportError as exc:
        raise MarketDataError("install swing_bot/requirements.txt") from exc
    logging.getLogger("webull").setLevel(logging.CRITICAL)
    logging.getLogger("webull").propagate = False
    api = ApiClient(app_key, app_secret, US_REGION)
    api._stream_logger_set = True
    api._file_logger_set = True
    api.add_endpoint(US_REGION, US_ENDPOINT)
    return api


def _connect_readonly(app_key: str, app_secret: str):
    try:
        from webull.data.common.category import Category
        from webull.data.common.timespan import Timespan
        from webull.data.data_client import DataClient
        from webull.trade.trade_client import TradeClient
    except ImportError as exc:
        raise MarketDataError("install swing_bot/requirements.txt") from None
    api = connect_api(app_key, app_secret)
    # TradeClient is used only for account list and positions. Order methods are not wrapped.
    return DataClient(api), TradeClient(api), Category, Timespan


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


def limited_call(
    fn: Callable[[], Any], *, bucket: str, gate: RateGate, secrets: tuple[str, ...] = ()
) -> Any:
    for attempt in range(len(BACKOFF_SECONDS) + 1):
        gate.wait(bucket)
        try:
            return fn()
        except Exception as exc:
            message = redact(str(exc), secrets)
            if is_rate_limit(message) and attempt < len(BACKOFF_SECONDS):
                gate.sleep(BACKOFF_SECONDS[attempt])
                continue
            raise MarketDataError(message) from None
    raise MarketDataError("rate limited")


def is_rate_limit(message: str) -> bool:
    text = message.upper()
    return "429" in text or "TOO_MANY_REQUESTS" in text


def redact(text: str, secrets: tuple[str, ...]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "***")
    return redacted


def parse_snapshots(payload: Any) -> dict[str, Snapshot]:
    found: dict[str, Snapshot] = {}
    for row in _rows(payload, ("result", "data", "snapshots")):
        symbol = str(row.get("symbol") or "").upper()
        if not symbol:
            continue
        found[symbol] = Snapshot(
            symbol=symbol,
            last=_dec(row.get("price")),
            previous_close=_dec(row.get("pre_close")),
            high=_dec(row.get("high")),
            low=_dec(row.get("low")),
            premarket_last=_first_dec(row, ("pre_market_price", "extend_hour_last_price", "ext_price")),
        )
    return found


def parse_daily_bars(payload: Any) -> dict[str, list[DailyBar]]:
    """Parse Webull batch daily bars.

    The SDK payload is ``{"result": [{"symbol", "result": [bars]}]}``. Each bar
    has ``time``, ``open``, ``high``, ``low``, and ``close``. ``time`` is a UTC
    stamp such as ``2026-12-30T05:00:00.000+0000`` and identifies the trading
    date. Bars may arrive newest-first or oldest-first; the returned lists are
    sorted oldest to newest.
    """
    grouped: dict[str, list[DailyBar]] = {}
    rows = payload if isinstance(payload, list) else None
    if rows is None and isinstance(payload, dict):
        for key in ("result", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                rows = value
                break
    if not isinstance(rows, list):
        return grouped
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").upper()
        bars = row.get("result") if isinstance(row.get("result"), list) else row.get("bars")
        if not symbol or not isinstance(bars, list):
            continue
        parsed: list[DailyBar] = []
        for bar in bars:
            if not isinstance(bar, dict) or bar.get("close") in (None, ""):
                continue
            close = Decimal(str(bar["close"]))
            parsed.append(
                DailyBar(
                    day=_daily_bar_day(bar.get("time")),
                    open=_dec(bar.get("open")) or close,
                    high=_dec(bar.get("high")) or close,
                    low=_dec(bar.get("low")) or close,
                    close=close,
                )
            )
        parsed.sort(key=lambda item: item.day or date.min)
        grouped[symbol] = parsed
    return grouped


def parse_headlines(payload: Any) -> list[Headline]:
    rows: list[Any]
    if isinstance(payload, dict):
        raw = payload.get("data")
        rows = raw if isinstance(raw, list) else []
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    headlines: list[Headline] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        headlines.append(
            Headline(
                title=title,
                source=str(row.get("source") or "").strip(),
                published=str(row.get("publish_time") or "").strip(),
            )
        )
    return headlines


def parse_earnings(payload: Any, symbol: str) -> list[EarningsDate]:
    found: list[EarningsDate] = []
    for row in _rows(payload, ("data", "result", "earnings")):
        day = _bar_date(
            row.get("earnings_date")
            or row.get("report_date")
            or row.get("date")
            or row.get("expected_publish_date")
        )
        if day is None:
            continue
        when = str(row.get("time") or row.get("report_time") or row.get("hour") or "").strip()
        found.append(EarningsDate(symbol=symbol.upper(), day=day, when=when))
    return found


def parse_economic_page(payload: Any) -> tuple[list[dict[str, Any]], str | None]:
    page_key = None
    if isinstance(payload, dict):
        raw_key = payload.get("pagination_key")
        page_key = str(raw_key) if raw_key else None
    rows = _rows(payload, ("data", "result", "events"))
    return rows, page_key


def parse_account_ids(payload: Any) -> list[str]:
    ids: list[str] = []
    for row in _rows(payload, ("accounts", "data", "result")):
        account_id = str(row.get("account_id") or "").strip()
        if account_id:
            ids.append(account_id)
    return ids


def parse_position_symbols(payload: Any) -> list[str]:
    symbols: list[str] = []
    for row in _rows(payload, ("positions", "data", "result")):
        symbol = str(row.get("symbol") or "").strip().upper()
        quantity = _dec(row.get("quantity")) or Decimal("0")
        if symbol and quantity != 0:
            symbols.append(symbol)
    return symbols


def prior_session_bar(bars: list[DailyBar], today: date) -> DailyBar | None:
    """Latest completed daily bar strictly before ``today``.

    Webull may return newest-first. Undated bars are ignored so a missing
    timestamp cannot pick the wrong session. Today's partial bar is excluded.
    """
    done = [bar for bar in bars if bar.day is not None and bar.day < today]
    if not done:
        return None
    return max(done, key=lambda bar: bar.day)


def _ok(response: Any) -> Any:
    status = getattr(response, "status_code", None)
    if status != 200:
        detail = getattr(response, "text", "")
        raise MarketDataError(f"{status} {detail}".strip())
    try:
        return response.json()
    except Exception as exc:
        raise MarketDataError(getattr(response, "text", "") or str(exc)) from exc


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


def _bar_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.astimezone(NY).date() if value.tzinfo else value.date()
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _daily_bar_day(value: Any) -> date | None:
    """Trading date for a daily bar. Webull stamps these in UTC."""
    parsed = parse_bar_time(value)
    if parsed is not None:
        return parsed.astimezone(timezone.utc).date()
    return _bar_date(value)


def _dec(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    return Decimal(str(value))


def _first_dec(row: dict[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        parsed = _dec(row.get(key))
        if parsed is not None:
            return parsed
    return None
