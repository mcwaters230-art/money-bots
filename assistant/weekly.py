from __future__ import annotations

from datetime import date, timedelta

from assistant.earnings import EarningsSource, format_earnings, week_earnings
from assistant.econ import EconEvent, events_between, format_event, week_bounds
from swing_bot.calendar import as_ny


def coming_week(sunday: date) -> tuple[date, date]:
    return week_bounds(sunday)


def weekly_text(
    sunday: date,
    events: list[EconEvent] | None,
    earnings_source: EarningsSource | None,
    symbols: list[str],
    missing: list[str],
    nasdaq=None,
) -> str:
    start, end = coming_week(sunday)
    parts = [f"week {start.isoformat()} to {end.isoformat()}"]
    if events is None:
        missing.append("econ calendar")
        parts.append("econ missing")
    else:
        week = events_between(events, start, end)
        if week:
            bits = [
                f"{as_ny(event.when).strftime('%a %H:%M')} {event.title.lower()}"
                for event in week
            ]
            parts.append("econ " + "; ".join(bits))
        else:
            parts.append("no major us econ events")
    rows, earn_missing = week_earnings(symbols, start, end, earnings_source, nasdaq=nasdaq)
    if rows:
        parts.append("earnings " + "; ".join(format_earnings(item) for item in rows))
    elif any(symbol for symbol in symbols if symbol):
        parts.append("no earnings dates for watchlist stocks")
    if earn_missing:
        missing.append("earnings " + ",".join(sorted(set(earn_missing))))
    if missing:
        parts.append("missing " + ", ".join(missing))
    return "; ".join(parts)


def sunday_of(day: date) -> date:
    return day - timedelta(days=(day.weekday() + 1) % 7)
