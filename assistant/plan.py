"""Print a trade checklist. This command never submits an order."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from typing import Protocol

from assistant.journal import load_rows
from assistant.paths import repo_paths
from swing_bot.calendar import NY, as_ny
from swing_bot.config import Config, load_config
from swing_bot.journal import entries_placed
from swing_bot.webull_client import Headline


class PlanMarket(Protocol):
    def headlines(self, symbol: str, limit: int = 5) -> list[Headline]: ...

    def position_symbols(self) -> list[str]: ...


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m assistant.plan")
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--side", required=True)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--stop", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--dollars", required=True)
    parser.add_argument("--time-limit", required=True)
    parser.add_argument("--reason", required=True)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    paths = repo_paths()
    config = load_config(paths.swing_config)
    market = _live_market()
    text = checklist(
        config,
        ticker=args.ticker,
        side=args.side,
        entry=Decimal(str(args.entry)),
        stop=Decimal(str(args.stop)),
        target=Decimal(str(args.target)),
        dollars=Decimal(str(args.dollars)),
        time_limit=args.time_limit,
        reason=args.reason,
        market=market,
        orders_path=paths.orders_log,
        now=datetime.now(NY),
        swing_paths=paths,
    )
    sys.stdout.write(text)
    return 0


def checklist(
    config: Config,
    *,
    ticker: str,
    side: str,
    entry: Decimal,
    stop: Decimal,
    target: Decimal,
    dollars: Decimal,
    time_limit: str,
    reason: str,
    market: PlanMarket | None,
    orders_path,
    now: datetime,
    swing_paths,
) -> str:
    symbol = ticker.strip().upper()
    direction = side.strip().lower()
    shares = (dollars / entry).quantize(Decimal("0.00001"), rounding=ROUND_DOWN) if entry > 0 else Decimal("0")
    risk = abs(entry - stop)
    reward = abs(target - entry)
    rr = (reward / risk).quantize(Decimal("0.01")) if risk > 0 else None
    headlines: list[str] = []
    positions: list[str] | None = None
    news_note = "news unavailable"
    if market is not None:
        try:
            headlines = [item.title for item in market.headlines(symbol)]
            news_note = ""
        except Exception:
            news_note = "news unavailable"
        try:
            positions = market.position_symbols()
        except Exception:
            positions = None
    day = as_ny(now).date()
    placed = entries_placed(_Orders(orders_path), day)
    realized = _day_realized(orders_path, day)
    checks = _checks(
        config,
        symbol=symbol,
        direction=direction,
        dollars=dollars,
        positions=positions,
        placed=placed,
        realized=realized,
    )
    verdict = "PASS" if all(ok for _name, ok, _detail in checks) else "FAIL"
    lines = [
        f"ticker {symbol}",
        f"direction {direction}",
        f"entry {entry}",
        f"stop {stop}",
        f"target {target}",
        f"size ${dollars} / {shares} shares",
        f"time limit {time_limit}",
        f"reason {reason}",
        f"risk/reward {rr if rr is not None else 'n/a'}",
    ]
    if headlines:
        lines.append("news:")
        lines.extend(f"  {title}" for title in headlines)
    elif news_note:
        lines.append(news_note)
    for name, ok, detail in checks:
        lines.append(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    lines.append(verdict)
    return "\n".join(lines) + "\n"


def _checks(
    config: Config,
    *,
    symbol: str,
    direction: str,
    dollars: Decimal,
    positions: list[str] | None,
    placed: int,
    realized: Decimal,
) -> list[tuple[str, bool, str]]:
    checks: list[tuple[str, bool, str]] = []
    checks.append(
        (
            "max_dollars_per_trade",
            dollars <= config.max_dollars_per_trade,
            f"{dollars} vs {config.max_dollars_per_trade}",
        )
    )
    if positions is None:
        checks.append(("max_open_positions", False, "positions unavailable"))
        held = 0
    else:
        held = len(positions)
        opening = symbol not in positions and direction == "buy"
        count = held + (1 if opening else 0)
        checks.append(
            (
                "max_open_positions",
                count <= config.max_open_positions,
                f"{held} open, would be {count} vs {config.max_open_positions}",
            )
        )
    checks.append(
        (
            "max_daily_loss",
            realized > -config.max_daily_loss,
            f"realized {realized} vs halt {config.max_daily_loss}",
        )
    )
    allowed = symbol in config.allowed_tickers or (
        direction == "sell" and symbol in config.sell_only_tickers
    )
    checks.append(("allowed_tickers", allowed, symbol.lower()))
    naked = direction in {"short", "sell_short"} or (
        direction == "sell" and positions is not None and symbol not in positions
    )
    checks.append(
        (
            "allow_naked_short_options",
            (not naked) or config.allow_naked_short_options,
            "naked short blocked" if naked else "not a naked short",
        )
    )
    opening_entry = direction == "buy"
    under_cap = (not opening_entry) or placed < config.max_trades_per_day
    checks.append(
        (
            "max_trades_per_day",
            under_cap,
            f"{placed} entries today vs {config.max_trades_per_day}",
        )
    )
    if direction not in {"buy", "sell"}:
        checks.append(("side", False, direction or "missing"))
    return checks


def _day_realized(path, day) -> Decimal:
    total = Decimal("0")
    for row in load_rows(path):
        if str(row.get("reason") or "") != "fill":
            continue
        realized = row.get("realized_pnl")
        if realized in (None, ""):
            continue
        stamp = row.get("time")
        if not isinstance(stamp, str):
            continue
        text = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            continue
        if as_ny(when).date() == day:
            total += Decimal(str(realized))
    return total


class _Orders:
    def __init__(self, orders_log) -> None:
        self.orders_log = orders_log


def _live_market() -> PlanMarket | None:
    import os

    from swing_bot.webull_client import ReadOnlyWebull

    key = os.environ.get("WEBULL_APP_KEY", "").strip()
    secret = os.environ.get("WEBULL_APP_SECRET", "").strip()
    if not key or not secret:
        return None
    return ReadOnlyWebull(key, secret)


if __name__ == "__main__":
    raise SystemExit(main())
