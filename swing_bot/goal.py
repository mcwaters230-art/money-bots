"""Read-only progress line. Nothing in this module is an input to an order."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from swing_bot.journal import money


def goal_text(
    current: Decimal,
    start: Decimal,
    target: Decimal,
    today: date,
    target_date: date,
) -> str:
    span = target - start
    if span == 0:
        progress = Decimal("100") if current >= target else Decimal("0")
    else:
        progress = (current - start) / span * Decimal("100")
    days = (target_date - today).days
    if days < 0:
        days = 0
    if current > 0 and days > 0 and current < target:
        rate = (target / current) ** (Decimal(1) / Decimal(days)) - Decimal(1)
        need = f"{(rate * Decimal('100')).quantize(Decimal('0.01'))}%/day"
    elif current >= target:
        need = "0%/day"
    else:
        need = "n/a"
    shown = progress.quantize(Decimal("0.1"))
    return f"GOAL equity={money(current)} progress={shown}% days={days} need={need}"
