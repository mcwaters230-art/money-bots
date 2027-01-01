from __future__ import annotations

from datetime import datetime, time, timedelta

from assistant.journal import last_trading_day_of_week
from swing_bot.calendar import NY, OPEN, as_ny, close_time, is_trading_day

PREMARKET = time(9, 0)
JOURNAL_AT = time(16, 15)
WEEKLY_AT = time(18, 0)
ALERT_POLL_SECONDS = 60
LOOP_SLEEP_SECONDS = 60


def morning_due(now: datetime, sent: bool) -> bool:
    ny = as_ny(now)
    if sent or not is_trading_day(ny.date()):
        return False
    current = ny.timetz().replace(tzinfo=None)
    return PREMARKET <= current < OPEN


def morning_skip(now: datetime, sent: bool) -> bool:
    """True when the host woke after the open and the note was never sent."""
    ny = as_ny(now)
    if sent or not is_trading_day(ny.date()):
        return False
    return ny.timetz().replace(tzinfo=None) >= OPEN


def journal_due(now: datetime, sent: bool) -> bool:
    if sent:
        return False
    ny = as_ny(now)
    last = last_trading_day_of_week(ny.date())
    if last is None:
        return False
    due_at = datetime.combine(last, JOURNAL_AT, tzinfo=NY)
    sunday = last + timedelta(days=(6 - last.weekday()))
    catch_until = datetime.combine(sunday, time(23, 59), tzinfo=NY)
    return due_at <= ny <= catch_until


def weekly_due(now: datetime, sent: bool) -> bool:
    if sent:
        return False
    ny = as_ny(now)
    sunday = ny.date() - timedelta(days=(ny.weekday() + 1) % 7)
    due_at = datetime.combine(sunday, WEEKLY_AT, tzinfo=NY)
    monday_open = datetime.combine(sunday + timedelta(days=1), OPEN, tzinfo=NY)
    return due_at <= ny < monday_open


def alerts_due(now: datetime) -> bool:
    ny = as_ny(now)
    if not is_trading_day(ny.date()):
        return False
    current = ny.timetz().replace(tzinfo=None)
    return OPEN <= current < close_time(ny.date())


def journal_key(now: datetime) -> str | None:
    last = last_trading_day_of_week(as_ny(now).date())
    return None if last is None else last.isoformat()


def weekly_key(now: datetime) -> str:
    ny = as_ny(now)
    sunday = ny.date() - timedelta(days=(ny.weekday() + 1) % 7)
    return sunday.isoformat()


def morning_key(now: datetime) -> str:
    return as_ny(now).date().isoformat()
