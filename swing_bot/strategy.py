from __future__ import annotations

from datetime import date
from decimal import Decimal

from swing_bot.calendar import sessions_held
from swing_bot.config import Strategy


def entry_setup(closes: list[Decimal], price: Decimal, strategy: Strategy) -> bool:
    if price <= 0 or len(closes) < strategy.sma_slow:
        return False
    slow = _mean(closes[-strategy.sma_slow :])
    fast = _mean(closes[-strategy.sma_fast :])
    if slow <= 0 or fast <= 0 or price <= slow:
        return False
    gap = abs(price - fast) / fast * Decimal("100")
    return gap <= strategy.pullback_pct


def exit_reason(
    price: Decimal,
    cost: Decimal,
    entry: date,
    today: date,
    take_profit_pct: Decimal,
    strategy: Strategy,
) -> str | None:
    if price <= 0 or cost <= 0:
        return None
    stop_at = cost * (Decimal("1") - strategy.stop_loss_pct / Decimal("100"))
    if price <= stop_at:
        return "stop_loss"
    target = cost * (Decimal("1") + take_profit_pct / Decimal("100"))
    if price >= target:
        return "take_profit"
    if sessions_held(entry, today) >= strategy.max_hold_days:
        return "max_hold"
    return None


def _mean(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal("0")) / Decimal(len(values))
