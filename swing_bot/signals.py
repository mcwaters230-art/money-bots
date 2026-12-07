from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from swing_bot.config import Config


@dataclass(frozen=True)
class Accepted:
    source: str
    ticker: str

FIELDS = (
    "source",
    "ticker",
    "side",
    "instrument",
    "strike",
    "expiry",
    "entry",
    "stop",
    "target",
    "confidence",
    "time",
)


def load_signal(path: Path) -> dict | str:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "invalid json"
    if not isinstance(raw, dict):
        return "signal is not an object"
    missing = [name for name in FIELDS if name not in raw]
    if missing:
        return "missing " + ", ".join(missing)
    return raw


def screen_signal(raw: dict, config: Config) -> Accepted | str:
    instrument = str(raw["instrument"]).strip().lower()
    if instrument != "stock":
        return "option" if instrument == "option" else f"instrument {instrument}"
    side = str(raw["side"]).strip().lower()
    if side == "short":
        return "short"
    if side != "buy":
        return side or "not a buy"
    ticker = str(raw["ticker"]).strip().upper()
    if ticker not in config.allowed_tickers and ticker not in config.sell_only_tickers:
        return "ticker not allowed"
    source = str(raw["source"]).strip()
    if not source:
        return "missing source"
    for name in ("entry", "stop", "target", "confidence"):
        try:
            Decimal(str(raw[name]))
        except Exception:
            return f"bad {name}"
    if raw["time"] is None or not str(raw["time"]).strip():
        return "missing time"
    return Accepted(source, ticker)


def move_signal(path: Path, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / path.name
    if dest.exists():
        dest = directory / f"{path.stem}-{path.stat().st_mtime_ns}{path.suffix}"
    path.replace(dest)
