from __future__ import annotations

from decimal import Decimal, ROUND_DOWN

from swing_bot.models import Size

FRACTIONAL_MIN = Decimal("5")
CENT = Decimal("0.01")
SHARE = Decimal("0.00001")


def size_buy(price: Decimal, max_dollars: Decimal, fractional: bool) -> Size | str:
    if price <= 0 or max_dollars <= 0:
        return "no price"
    whole = int(max_dollars // price)
    if whole >= 1:
        quantity = Decimal(whole)
        cap = (max_dollars / quantity).quantize(CENT, rounding=ROUND_DOWN)
        market = price.quantize(CENT, rounding=ROUND_DOWN)
        limit = min(cap, market)
        if limit <= 0 or quantity * limit > max_dollars:
            return f"limit for {quantity} shares would exceed {max_dollars}"
        return Size(quantity, limit, "LIMIT", "QTY", None)
    if not fractional:
        return (
            f"one share costs {price} which is above {max_dollars} "
            "and fractional shares are not supported"
        )
    cash = max_dollars.quantize(CENT, rounding=ROUND_DOWN)
    if cash < FRACTIONAL_MIN:
        return f"fractional order minimum is {FRACTIONAL_MIN} dollars"
    # Webull only accepts an AMOUNT order below the price of one share.
    if cash >= price:
        return "fractional amount must be below the price of one share"
    quantity = (cash / price).quantize(SHARE, rounding=ROUND_DOWN)
    if quantity <= 0 or quantity > 1:
        return "fractional quantity is outside 0 to 1 share"
    reference = price.quantize(CENT, rounding=ROUND_DOWN)
    if reference <= 0:
        reference = price
    return Size(quantity, reference, "MARKET", "AMOUNT", cash)
