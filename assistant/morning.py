from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from assistant.econ import EconEvent, events_on, format_event
from assistant.prices import px
from swing_bot.calendar import as_ny
from swing_bot.webull_client import DailyBar, Snapshot, prior_session_bar

INDEXES = ("SPY", "QQQ", "IWM")


class MorningMarket(Protocol):
    def snapshots(self, symbols: list[str], *, extended: bool = False) -> dict[str, Snapshot]: ...

    def daily_bars(self, symbols: list[str], count: int) -> dict[str, list[DailyBar]]: ...


def morning_text(
    market: MorningMarket,
    now: datetime,
    events: list[EconEvent] | None,
    missing: list[str],
) -> str:
    day = as_ny(now).date()
    lines: list[str] = []
    try:
        snaps = market.snapshots(list(INDEXES), extended=True)
    except Exception:
        snaps = {}
        missing.append("quotes")
    try:
        bars = market.daily_bars(list(INDEXES), 5)
    except Exception:
        bars = {}
        missing.append("prior day bars")
    for symbol in INDEXES:
        lines.append(_index_line(symbol, snaps.get(symbol), bars.get(symbol) or [], day))
    if events is None:
        lines.append("events: missing")
    else:
        today = events_on(events, day)
        if today:
            lines.append("events: " + "; ".join(format_event(event) for event in today))
        else:
            lines.append("events: none")
    if missing:
        lines.append("missing " + ", ".join(missing))
    return "\n".join(lines)


def _index_line(symbol: str, snap: Snapshot | None, bars: list[DailyBar], day: date) -> str:
    label = symbol.lower()
    last = None
    previous = None
    if snap is not None:
        last = snap.premarket_last or snap.last
        previous = snap.previous_close
    prior = prior_session_bar(bars, day)
    if previous is None and prior is not None:
        previous = prior.close
    gap = "n/a"
    if last is not None and previous not in (None, Decimal("0")):
        gap = f"{((last - previous) / previous * Decimal('100')).quantize(Decimal('0.01'))}%"
    high = "n/a" if prior is None else px(prior.high)
    low = "n/a" if prior is None else px(prior.low)
    return (
        f"{label} {gap} pre {px(last)} (close {px(previous)}) | "
        f"prior day hi {high} lo {low}"
    )
