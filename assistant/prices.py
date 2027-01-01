from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def px(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)}"
