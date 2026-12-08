from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
CONFIG_PATH = PACKAGE_DIR / "config.yaml"

CEILING_DOLLARS = Decimal("50")
CEILING_POSITIONS = 3
CEILING_DAILY_LOSS = Decimal("50")
CEILING_TAKE_PROFIT = Decimal("3")
CEILING_TICKERS = frozenset({"NVDA", "AAPL", "RTX", "LMT"})


@dataclass(frozen=True)
class Strategy:
    sma_slow: int
    sma_fast: int
    pullback_pct: Decimal
    stop_loss_pct: Decimal
    max_hold_days: int
    check_interval_minutes: int
    source: str

    def __post_init__(self) -> None:
        if self.sma_slow < 2 or self.sma_fast < 2 or self.sma_fast > self.sma_slow:
            raise ValueError("strategy SMA windows are invalid")
        if self.pullback_pct < 0 or self.stop_loss_pct <= 0:
            raise ValueError("strategy percents are invalid")
        if self.max_hold_days < 1 or self.check_interval_minutes < 1:
            raise ValueError("strategy days and interval must be at least 1")
        if not self.source.strip():
            raise ValueError("strategy source is empty")


@dataclass(frozen=True)
class Goal:
    target_equity: Decimal
    start_date: date
    target_date: date


@dataclass(frozen=True)
class Config:
    max_dollars_per_trade: Decimal
    max_open_positions: int
    max_daily_loss: Decimal
    take_profit_pct: Decimal
    allowed_tickers: tuple[str, ...]
    allow_naked_short_options: bool
    live_trading: bool
    approved_signal_sources: tuple[str, ...]
    strategy: Strategy
    sell_only_tickers: tuple[str, ...] = ()
    goal: Goal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "max_dollars_per_trade",
            _clamp_money(self.max_dollars_per_trade, CEILING_DOLLARS),
        )
        object.__setattr__(
            self,
            "max_open_positions",
            max(0, min(int(self.max_open_positions), CEILING_POSITIONS)),
        )
        object.__setattr__(
            self,
            "max_daily_loss",
            _clamp_money(self.max_daily_loss, CEILING_DAILY_LOSS),
        )
        object.__setattr__(
            self,
            "take_profit_pct",
            min(Decimal(self.take_profit_pct), CEILING_TAKE_PROFIT),
        )
        tickers = tuple(ticker for ticker in self.allowed_tickers if ticker in CEILING_TICKERS)
        object.__setattr__(self, "allowed_tickers", tickers)
        object.__setattr__(self, "allow_naked_short_options", False)


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def inbox(self) -> Path:
        return self.root / "signals" / "inbox"

    @property
    def processed(self) -> Path:
        return self.root / "signals" / "processed"

    @property
    def rejected(self) -> Path:
        return self.root / "signals" / "rejected"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def decision_log(self) -> Path:
        return self.logs / "swing_bot.log"

    @property
    def orders_log(self) -> Path:
        return self.logs / "orders.jsonl"

    @property
    def notify_log(self) -> Path:
        return self.logs / "notify_outbox.jsonl"

    @property
    def state_path(self) -> Path:
        return self.logs / "swing_state.json"

    @property
    def dry_state_path(self) -> Path:
        return self.logs / "swing_state.dry.json"


def repo_paths() -> Paths:
    return Paths(REPO_ROOT)


def load_config(path: Path | None = None) -> Config:
    config_path = CONFIG_PATH if path is None else path
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config root must be a mapping")
    strategy_raw = raw.get("strategy")
    if not isinstance(strategy_raw, dict):
        raise ValueError("strategy must be a mapping")
    tickers = raw.get("allowed_tickers")
    sources = raw.get("approved_signal_sources")
    if not isinstance(tickers, list) or not isinstance(sources, list):
        raise ValueError("allowed_tickers and approved_signal_sources must be lists")
    strategy = Strategy(
        sma_slow=int(strategy_raw["sma_slow"]),
        sma_fast=int(strategy_raw["sma_fast"]),
        pullback_pct=Decimal(str(strategy_raw["pullback_pct"])),
        stop_loss_pct=Decimal(str(strategy_raw["stop_loss_pct"])),
        max_hold_days=int(strategy_raw["max_hold_days"]),
        check_interval_minutes=int(strategy_raw["check_interval_minutes"]),
        source=str(strategy_raw["source"]).strip(),
    )
    return Config(
        max_dollars_per_trade=Decimal(str(raw["max_dollars_per_trade"])),
        max_open_positions=int(raw["max_open_positions"]),
        max_daily_loss=Decimal(str(raw["max_daily_loss"])),
        take_profit_pct=Decimal(str(raw["take_profit_pct"])),
        allowed_tickers=tuple(str(ticker).strip().upper() for ticker in tickers),
        allow_naked_short_options=bool(raw["allow_naked_short_options"]),
        live_trading=bool(raw["live_trading"]),
        approved_signal_sources=tuple(str(source).strip() for source in sources if str(source).strip()),
        strategy=strategy,
        sell_only_tickers=tuple(
            str(ticker).strip().upper() for ticker in (raw.get("sell_only_tickers") or [])
        ),
        goal=_goal(raw.get("goal")),
    )


def _goal(raw: object) -> Goal | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("goal must be a mapping")
    return Goal(
        target_equity=Decimal(str(raw["target_equity"])),
        start_date=date.fromisoformat(str(raw["start_date"])),
        target_date=date.fromisoformat(str(raw["target_date"])),
    )


def _clamp_money(value: Decimal, ceiling: Decimal) -> Decimal:
    return max(Decimal("0"), min(Decimal(value), ceiling))
