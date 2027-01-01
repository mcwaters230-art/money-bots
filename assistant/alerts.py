from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from assistant.prices import px
from swing_bot.webull_client import Snapshot


@dataclass(frozen=True)
class Alert:
    ticker: str
    kind: str
    level: Decimal

    @property
    def key(self) -> str:
        return f"{self.ticker}:{self.kind}:{self.level}"


def load_alerts(path: Path) -> list[Alert]:
    if not path.is_file():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise ValueError("alerts file must be a mapping")
    rows = raw.get("alerts") or []
    if not isinstance(rows, list):
        raise ValueError("alerts must be a list")
    alerts: list[Alert] = []
    for row in rows:
        parsed = _one(row)
        if parsed is not None:
            alerts.append(parsed)
    return alerts


def hits(alerts: list[Alert], snaps: dict[str, Snapshot]) -> list[tuple[Alert, str]]:
    found: list[tuple[Alert, str]] = []
    for alert in alerts:
        snap = snaps.get(alert.ticker)
        if snap is None or snap.last is None:
            continue
        text = _hit_text(alert, snap)
        if text:
            found.append((alert, text))
    return found


def file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return (int(info.st_mtime_ns), int(info.st_size))


def _one(row: Any) -> Alert | None:
    if not isinstance(row, dict):
        return None
    ticker = str(row.get("ticker") or "").strip().upper()
    if not ticker:
        return None
    kinds = [name for name in ("above", "below", "move_pct") if row.get(name) not in (None, "")]
    if len(kinds) != 1:
        return None
    kind = kinds[0]
    return Alert(ticker=ticker, kind=kind, level=Decimal(str(row[kind])))


def _hit_text(alert: Alert, snap: Snapshot) -> str | None:
    last = snap.last
    if last is None:
        return None
    ticker = alert.ticker.lower()
    if alert.kind == "above" and last >= alert.level:
        return f"{px(last)} {ticker} above {px(alert.level)}"
    if alert.kind == "below" and last <= alert.level:
        return f"{px(last)} {ticker} below {px(alert.level)}"
    if alert.kind == "move_pct":
        previous = snap.previous_close
        if previous is None or previous == 0:
            return None
        move = ((last - previous) / previous * Decimal("100")).quantize(Decimal("0.01"))
        if abs(move) >= alert.level:
            return f"{move}% {ticker} last {px(last)} vs {px(previous)}"
    return None
