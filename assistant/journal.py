"""Weekly trade journal from logs/orders.jsonl. Read-only."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from assistant.paths import Paths, repo_paths
from swing_bot.calendar import NY, as_ny, is_trading_day
from swing_bot.config import Config, load_config


@dataclass(frozen=True)
class ClosedTrade:
    symbol: str
    qty: Decimal
    fill_price: Decimal
    realized: Decimal
    exit_time: datetime
    entry_time: datetime | None
    dollars: Decimal


@dataclass(frozen=True)
class JournalStats:
    start: date
    end: date
    trades: int
    wins: int
    losses: int
    win_rate: Decimal
    realized: Decimal
    within_rules_pct: Decimal
    best_entry_hour: int | None


def load_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def week_window(day: date) -> tuple[date, date]:
    """Monday through the given day, clipped to that ISO week."""
    start = day - timedelta(days=day.weekday())
    return start, day


def last_trading_day_of_week(day: date) -> date | None:
    cursor = day
    monday = day - timedelta(days=day.weekday())
    while cursor >= monday:
        if is_trading_day(cursor):
            return cursor
        cursor -= timedelta(days=1)
    return None


def closed_trades(rows: list[dict], start: date, end: date) -> list[ClosedTrade]:
    entries: dict[str, list[tuple[datetime, Decimal, Decimal]]] = {}
    closed: list[ClosedTrade] = []
    for row in rows:
        if _truthy(row.get("dry_run")):
            continue
        when = _when(row.get("time"))
        if when is None:
            continue
        symbol = str(row.get("symbol") or "").upper()
        side = str(row.get("side") or "").upper()
        fill = _dec(row.get("fill_price"))
        qty = _dec(row.get("qty")) or Decimal("0")
        if not symbol or fill is None:
            continue
        if side == "BUY":
            entries.setdefault(symbol, []).append((when, fill, qty))
            continue
        realized = _dec(row.get("realized_pnl"))
        if side != "SELL" or realized is None:
            continue
        day = as_ny(when).date()
        if day < start or day > end:
            continue
        entry_time = None
        entry_price = fill
        stack = entries.get(symbol) or []
        if stack:
            entry_time, entry_price, _entry_qty = stack.pop(0)
        dollars = (qty * fill).quantize(Decimal("0.01"))
        if entry_price is not None:
            dollars = (qty * entry_price).quantize(Decimal("0.01"))
        closed.append(
            ClosedTrade(
                symbol=symbol,
                qty=qty,
                fill_price=fill,
                realized=realized,
                exit_time=when,
                entry_time=entry_time,
                dollars=dollars,
            )
        )
    return closed


def summarize(rows: list[dict], config: Config, start: date, end: date) -> JournalStats:
    trades = closed_trades(rows, start, end)
    wins = sum(1 for trade in trades if trade.realized > 0)
    losses = sum(1 for trade in trades if trade.realized < 0)
    realized = sum((trade.realized for trade in trades), Decimal("0"))
    rate = (Decimal(wins) / Decimal(len(trades)) * Decimal("100")) if trades else Decimal("0")
    ok = sum(1 for trade in trades if _within_rules(trade, config, rows, start, end))
    rules = (Decimal(ok) / Decimal(len(trades)) * Decimal("100")) if trades else Decimal("0")
    return JournalStats(
        start=start,
        end=end,
        trades=len(trades),
        wins=wins,
        losses=losses,
        win_rate=rate.quantize(Decimal("0.1")),
        realized=realized.quantize(Decimal("0.01")),
        within_rules_pct=rules.quantize(Decimal("0.1")),
        best_entry_hour=_best_hour(trades),
    )


def format_stats(stats: JournalStats) -> str:
    hour = "n/a" if stats.best_entry_hour is None else f"{stats.best_entry_hour:02d}:00 et"
    rules = "n/a" if stats.trades == 0 else f"{stats.within_rules_pct}%"
    return (
        f"{stats.trades} trades, {stats.wins} wins, {stats.losses} losses, "
        f"win rate {stats.win_rate}%, realized {stats.realized}, "
        f"rules {rules}, best entry hour {hour}"
    )


def report(paths: Paths, day: date | None = None) -> str:
    config = load_config(paths.swing_config)
    today = day or datetime.now(NY).date()
    start, end = week_window(today)
    stats = summarize(load_rows(paths.orders_log), config, start, end)
    return format_stats(stats)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in {"-h", "--help"}:
        sys.stdout.write("python -m assistant.journal\n")
        return 0
    sys.stdout.write(report(repo_paths()) + "\n")
    return 0


def _within_rules(
    trade: ClosedTrade, config: Config, rows: list[dict], start: date, end: date
) -> bool:
    allowed = set(config.allowed_tickers) | set(config.sell_only_tickers)
    if trade.symbol not in allowed:
        return False
    if trade.dollars > config.max_dollars_per_trade:
        return False
    day = as_ny(trade.entry_time or trade.exit_time).date()
    buys = 0
    for row in rows:
        if str(row.get("side") or "").upper() != "BUY":
            continue
        if str(row.get("reason") or "") == "fill":
            continue
        when = _when(row.get("time"))
        if when is None:
            continue
        if as_ny(when).date() == day:
            buys += 1
    return buys <= config.max_trades_per_day


def _best_hour(trades: list[ClosedTrade]) -> int | None:
    totals: dict[int, Decimal] = {}
    for trade in trades:
        stamp = trade.entry_time or trade.exit_time
        hour = as_ny(stamp).hour
        totals[hour] = totals.get(hour, Decimal("0")) + trade.realized
    if not totals:
        return None
    return max(totals, key=lambda hour: (totals[hour], -hour))


def _when(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=NY)
    return parsed


def _dec(value: object) -> Decimal | None:
    if value in (None, ""):
        return None
    return Decimal(str(value))


def _truthy(value: object) -> bool:
    return value is True or value == "true"


if __name__ == "__main__":
    raise SystemExit(main())
