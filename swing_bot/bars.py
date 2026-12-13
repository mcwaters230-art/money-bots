from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from swing_bot.calendar import NY, OPEN, as_ny


@dataclass(frozen=True)
class Bar:
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


def parse_bar_time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _from_epoch(int(value))
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.isdigit():
        return _from_epoch(int(text))
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if len(text) >= 5 and text[-5] in "+-" and text[-4:].isdigit():
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def parse_ohlcv(payload: Any) -> dict[str, list[Bar]]:
    grouped: dict[str, list[Bar]] = {}
    rows = _top_rows(payload)
    for row in rows:
        symbol = str(row.get("symbol") or "").upper()
        nested = row.get("result") if isinstance(row.get("result"), list) else row.get("bars")
        if symbol and isinstance(nested, list):
            grouped[symbol] = [bar for item in nested if (bar := _one_bar(item)) is not None]
            continue
        if symbol and row.get("close") not in (None, ""):
            bar = _one_bar(row)
            if bar is not None:
                grouped.setdefault(symbol, []).append(bar)
    return grouped


def aggregate_minutes(
    minutes: list[Bar],
    now: datetime,
    session_day: date,
    session_close: time,
    bar_minutes: int = 3,
) -> list[Bar]:
    """Build completed candles aligned to 09:30 ET. An open bucket is left out."""
    now_ny = as_ny(now)
    open_at = datetime.combine(session_day, OPEN, tzinfo=NY)
    close_at = datetime.combine(session_day, session_close, tzinfo=NY)
    deduped: dict[datetime, Bar] = {}
    for bar in minutes:
        start = _floor_minute(bar.start)
        if start.date() != session_day or start < open_at or start >= close_at:
            continue
        deduped[start] = bar
    buckets: dict[datetime, list[tuple[datetime, Bar]]] = {}
    for start, bar in deduped.items():
        offset = int((start - open_at).total_seconds() // 60)
        bucket_index = offset // bar_minutes
        bucket_start = open_at + timedelta(minutes=bucket_index * bar_minutes)
        buckets.setdefault(bucket_start, []).append((start, bar))
    candles: list[Bar] = []
    for bucket_start in sorted(buckets):
        bucket_end = bucket_start + timedelta(minutes=bar_minutes)
        if now_ny < bucket_end:
            continue
        group = [bar for _, bar in sorted(buckets[bucket_start], key=lambda item: item[0])]
        candles.append(
            Bar(
                start=bucket_start,
                open=group[0].open,
                high=max(bar.high for bar in group),
                low=min(bar.low for bar in group),
                close=group[-1].close,
                volume=sum((bar.volume for bar in group), Decimal("0")),
            )
        )
    return candles


def completed_session_bars(
    bars: list[Bar],
    now: datetime,
    session_day: date,
    session_close: time,
    bar_minutes: int = 3,
) -> list[Bar]:
    """Keep native candles whose window has closed inside the regular session."""
    now_ny = as_ny(now)
    open_at = datetime.combine(session_day, OPEN, tzinfo=NY)
    close_at = datetime.combine(session_day, session_close, tzinfo=NY)
    kept: list[Bar] = []
    for bar in bars:
        start = _floor_minute(bar.start)
        end = start + timedelta(minutes=bar_minutes)
        if start.date() != session_day or start < open_at or start >= close_at:
            continue
        if now_ny < end:
            continue
        kept.append(Bar(start, bar.open, bar.high, bar.low, bar.close, bar.volume))
    kept.sort(key=lambda bar: bar.start)
    return kept


def _from_epoch(value: int) -> datetime:
    seconds = value / 1000 if abs(value) >= 10_000_000_000 else value
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _floor_minute(moment: datetime) -> datetime:
    ny = as_ny(moment)
    return ny.replace(second=0, microsecond=0)


def _top_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("result", "bars", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    if "symbol" in payload:
        return [payload]
    return []


def _one_bar(row: Any) -> Bar | None:
    if not isinstance(row, dict) or row.get("close") in (None, ""):
        return None
    start = parse_bar_time(row.get("time", row.get("timestamp", row.get("t"))))
    if start is None:
        return None
    close = Decimal(str(row["close"]))
    open_price = _price(row.get("open"), close)
    high = _price(row.get("high"), close)
    low = _price(row.get("low"), close)
    volume = _price(row.get("volume", row.get("vol")), Decimal("0"))
    return Bar(start, open_price, high, low, close, volume)


def _price(value: Any, default: Decimal) -> Decimal:
    if value in (None, ""):
        return default
    return Decimal(str(value))
