from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from swing_bot.bars import Bar
from swing_bot.calendar import as_ny, sessions_held
from swing_bot.config import Strategy


@dataclass(frozen=True)
class IndicatorView:
    close: Decimal | None
    ema: Decimal | None
    vwap: Decimal | None
    prev_ema: Decimal | None
    prev_vwap: Decimal | None
    signal: str
    bar_start: datetime | None


def ema_alpha(period: int) -> Decimal:
    return Decimal(2) / Decimal(period + 1)


def ema_series(closes: list[Decimal], period: int) -> list[Decimal | None]:
    """EMA seeded with the SMA of the first `period` closes. Earlier slots are empty."""
    values: list[Decimal | None] = [None] * len(closes)
    if period < 1 or len(closes) < period:
        return values
    alpha = ema_alpha(period)
    seed = sum(closes[:period], Decimal("0")) / Decimal(period)
    values[period - 1] = seed
    previous = seed
    one = Decimal("1")
    for index in range(period, len(closes)):
        previous = alpha * closes[index] + (one - alpha) * previous
        values[index] = previous
    return values


def vwap_series(bars: list[Bar]) -> list[Decimal | None]:
    """Session VWAP. A new NY date starts a fresh sum. Zero volume does not divide."""
    values: list[Decimal | None] = []
    cum_pv = Decimal("0")
    cum_volume = Decimal("0")
    day = None
    for bar in bars:
        bar_day = as_ny(bar.start).date()
        if bar_day != day:
            cum_pv = Decimal("0")
            cum_volume = Decimal("0")
            day = bar_day
        typical = (bar.high + bar.low + bar.close) / Decimal(3)
        volume = bar.volume if bar.volume > 0 else Decimal("0")
        cum_pv += typical * volume
        cum_volume += volume
        if cum_volume == 0:
            values.append(None)
        else:
            values.append(cum_pv / cum_volume)
    return values


def signal_state(
    prev_ema: Decimal | None,
    prev_vwap: Decimal | None,
    curr_ema: Decimal | None,
    curr_vwap: Decimal | None,
) -> str:
    if curr_ema is None or curr_vwap is None:
        return "warming"
    if (
        prev_ema is not None
        and prev_vwap is not None
        and prev_ema <= prev_vwap
        and curr_ema > curr_vwap
    ):
        return "cross_up"
    if (
        prev_ema is not None
        and prev_vwap is not None
        and prev_ema >= prev_vwap
        and curr_ema < curr_vwap
    ):
        return "cross_down"
    if curr_ema < curr_vwap:
        return "below"
    if curr_ema > curr_vwap:
        return "above"
    return "flat"


def evaluate(bars: list[Bar], strategy: Strategy) -> IndicatorView:
    session = _latest_session(bars)
    if not session:
        return IndicatorView(None, None, None, None, None, "warming", None)
    closes = [bar.close for bar in session]
    emas = ema_series(closes, strategy.ema_period)
    vwaps = vwap_series(session)
    previous = len(session) - 2
    prev_ema = emas[previous] if previous >= 0 else None
    prev_vwap = vwaps[previous] if previous >= 0 else None
    last = session[-1]
    return IndicatorView(
        last.close,
        emas[-1],
        vwaps[-1],
        prev_ema,
        prev_vwap,
        signal_state(prev_ema, prev_vwap, emas[-1], vwaps[-1]),
        last.start,
    )


def price_exit(
    price: Decimal,
    cost: Decimal,
    entry: date,
    today: date,
    take_profit_pct: Decimal,
    strategy: Strategy,
) -> str | None:
    if price <= 0 or cost <= 0:
        return None
    if strategy.stop_loss_pct is not None:
        stop_at = cost * (Decimal("1") - strategy.stop_loss_pct / Decimal("100"))
        if price <= stop_at:
            return "stop_loss"
    target = cost * (Decimal("1") + take_profit_pct / Decimal("100"))
    if price >= target:
        return "take_profit"
    if strategy.max_hold_days is not None and sessions_held(entry, today) >= strategy.max_hold_days:
        return "max_hold"
    return None


def opposite_cross(view: IndicatorView | None) -> bool:
    """True when the 9 EMA is below session VWAP, including a gap that skips the touch."""
    if view is None or view.ema is None or view.vwap is None:
        return False
    return view.ema < view.vwap


def _latest_session(bars: list[Bar]) -> list[Bar]:
    if not bars:
        return []
    ordered = sorted(bars, key=lambda bar: as_ny(bar.start))
    day = as_ny(ordered[-1].start).date()
    return [bar for bar in ordered if as_ny(bar.start).date() == day]
