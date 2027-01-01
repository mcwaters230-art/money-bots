"""Earnings dates. ETFs are skipped. Webull first, Nasdaq as a fallback."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date
from typing import Callable, Protocol

from swing_bot.webull_client import EarningsDate

ETFS = frozenset(
    {
        "SPY",
        "QQQ",
        "IWM",
        "DIA",
        "VTI",
        "VOO",
        "IVV",
        "VEA",
        "VWO",
        "TLT",
        "GLD",
        "SLV",
        "XLF",
        "XLK",
        "XLE",
        "ARKK",
        "SQQQ",
        "TQQQ",
        "UPRO",
        "SH",
        "PSQ",
    }
)
NASDAQ = "https://api.nasdaq.com/api/calendar/earnings?date={day}"
NASDAQ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


class EarningsSource(Protocol):
    def earnings(self, symbol: str) -> list[EarningsDate]: ...


def is_etf(symbol: str) -> bool:
    return symbol.upper() in ETFS


def week_earnings(
    symbols: list[str],
    start: date,
    end: date,
    source: EarningsSource | None,
    nasdaq: Callable[[date], list[EarningsDate]] | None = None,
) -> tuple[list[EarningsDate], list[str]]:
    wanted = [symbol.upper() for symbol in symbols if symbol and not is_etf(symbol)]
    found: list[EarningsDate] = []
    missing: list[str] = []
    nasdaq_cache: dict[date, list[EarningsDate]] | None = None
    for symbol in dict.fromkeys(wanted):
        rows: list[EarningsDate] = []
        error = False
        if source is not None:
            try:
                rows = [item for item in source.earnings(symbol) if start <= item.day <= end]
            except Exception:
                error = True
        if not rows:
            try:
                if nasdaq_cache is None:
                    nasdaq_cache = _nasdaq_week(start, end, nasdaq)
                rows = [
                    item
                    for day_rows in nasdaq_cache.values()
                    for item in day_rows
                    if item.symbol == symbol and start <= item.day <= end
                ]
            except Exception:
                if error or source is None:
                    missing.append(symbol)
                    continue
        found.extend(rows)
        if error and not rows:
            missing.append(symbol)
    found.sort(key=lambda item: (item.day, item.symbol))
    return found, missing


def fetch_nasdaq_day(day: date) -> list[EarningsDate]:
    request = urllib.request.Request(NASDAQ.format(day=day.isoformat()), headers=NASDAQ_HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"nasdaq earnings fetch failed: {exc}") from exc
    rows = (((payload or {}).get("data") or {}).get("rows") or []) if isinstance(payload, dict) else []
    found: list[EarningsDate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        found.append(
            EarningsDate(
                symbol=symbol,
                day=day,
                when=_nasdaq_when(str(row.get("time") or "")),
            )
        )
    return found


def _nasdaq_week(
    start: date,
    end: date,
    nasdaq: Callable[[date], list[EarningsDate]] | None,
) -> dict[date, list[EarningsDate]]:
    loader = nasdaq or fetch_nasdaq_day
    cache: dict[date, list[EarningsDate]] = {}
    day = start
    while day <= end:
        cache[day] = loader(day)
        day = date.fromordinal(day.toordinal() + 1)
    return cache


def _nasdaq_when(value: str) -> str:
    text = value.lower()
    if "pre" in text:
        return "pre"
    if "after" in text:
        return "after"
    return ""


def format_earnings(item: EarningsDate) -> str:
    extra = f" {item.when}" if item.when else ""
    return f"{item.day.isoformat()} {item.symbol.lower()}{extra}"
