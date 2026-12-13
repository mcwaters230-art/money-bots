from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
CALENDAR_FIRST = date(2026, 1, 1)
CALENDAR_LAST = date(2028, 12, 31)

HOLIDAYS = frozenset(
    {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
        date(2028, 1, 17),
        date(2028, 2, 21),
        date(2028, 4, 14),
        date(2028, 5, 29),
        date(2028, 6, 19),
        date(2028, 7, 4),
        date(2028, 9, 4),
        date(2028, 11, 23),
        date(2028, 12, 25),
    }
)

EARLY_CLOSE = {
    date(2026, 11, 27): time(13, 0),
    date(2026, 12, 24): time(13, 0),
    date(2027, 11, 26): time(13, 0),
    date(2028, 7, 3): time(13, 0),
    date(2028, 11, 24): time(13, 0),
}


def as_ny(now: datetime) -> datetime:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(NY)


def covered(day: date) -> bool:
    return CALENDAR_FIRST <= day <= CALENDAR_LAST


def is_trading_day(day: date) -> bool:
    return covered(day) and day.weekday() < 5 and day not in HOLIDAYS


def calendar_gap(day: date) -> str | None:
    if covered(day):
        return None
    return (
        f"NYSE calendar covers {CALENDAR_FIRST.isoformat()} through {CALENDAR_LAST.isoformat()}"
    )


def close_time(day: date) -> time:
    return EARLY_CLOSE.get(day, REGULAR_CLOSE)


def in_session(now: datetime) -> bool:
    ny = as_ny(now)
    if not is_trading_day(ny.date()):
        return False
    current = ny.timetz().replace(tzinfo=None)
    return OPEN <= current < close_time(ny.date())


def sessions_held(entry: date, today: date) -> int:
    if today <= entry:
        return 0
    count = 0
    day = entry + timedelta(days=1)
    while day <= today:
        if is_trading_day(day):
            count += 1
        day += timedelta(days=1)
    return count


PREMARKET = time(9, 0)
# Wake a few seconds after each 3-minute boundary so the candle is closed.
BAR_CLOSE_LAG_SECONDS = 8


def plan(now: datetime) -> tuple[str, datetime]:
    """What `run` should do now, and when it should wake if it is not in the session.

    The session wake time is the cash close. The loop itself sleeps until
    just after the next 3-minute bar close, in chunks of at most 60s.
    """
    ny = as_ny(now)
    day = ny.date()
    current = ny.timetz().replace(tzinfo=None)
    if is_trading_day(day):
        if current < PREMARKET:
            return "sleep", datetime.combine(day, PREMARKET, tzinfo=NY)
        if current < OPEN:
            return "premarket", datetime.combine(day, OPEN, tzinfo=NY)
        close_at = datetime.combine(day, close_time(day), tzinfo=NY)
        if current < close_time(day):
            return "session", close_at
        return "after_close", _next_premarket(ny)
    return "sleep", _next_premarket(ny)


def _next_premarket(ny: datetime) -> datetime:
    day = ny.date()
    for _ in range(14):
        if is_trading_day(day):
            start = datetime.combine(day, PREMARKET, tzinfo=NY)
            if start > ny:
                return start
        day += timedelta(days=1)
    return ny + timedelta(days=1)


def session_wake(now: datetime, bar_minutes: int, lag_seconds: float = BAR_CLOSE_LAG_SECONDS) -> datetime:
    """Next in-session wake, aligned just after a bar close. The cash close caps it.

    Boundaries are 09:33, 09:36, ... ET. The wake is ``lag_seconds`` after the
    boundary (8s, inside the 5–10s window). A wake that would land after the
    cash close is the close itself, so the end-of-day summary still runs.
    """
    ny = as_ny(now)
    open_at = datetime.combine(ny.date(), OPEN, tzinfo=NY)
    close_at = datetime.combine(ny.date(), close_time(ny.date()), tzinfo=NY)
    bar_seconds = max(1, bar_minutes) * 60
    elapsed = (ny - open_at).total_seconds()
    k = math.floor((elapsed - lag_seconds) / bar_seconds) + 1
    if k < 1:
        k = 1
    wake = open_at + timedelta(seconds=k * bar_seconds + lag_seconds)
    if wake >= close_at:
        return close_at
    return wake


def next_delay_seconds(now: datetime, interval_minutes: int) -> float:
    ny = as_ny(now)
    if in_session(now):
        close_at = datetime.combine(ny.date(), close_time(ny.date()), tzinfo=NY)
        upcoming = ny + timedelta(minutes=interval_minutes)
        if upcoming > close_at:
            return max(1.0, (close_at - ny).total_seconds())
        return float(interval_minutes * 60)
    opened = _next_open(ny)
    return max(1.0, (opened - ny).total_seconds())


def _next_open(ny: datetime) -> datetime:
    day = ny.date()
    for _ in range(10):
        if is_trading_day(day):
            start = datetime.combine(day, OPEN, tzinfo=NY)
            if start > ny:
                return start
        day += timedelta(days=1)
    return ny + timedelta(days=1)
