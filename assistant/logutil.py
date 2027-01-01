from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def stamp(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log_event(path: Path, now: datetime, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"time": stamp(now), **row}, separators=(",", ":"), default=str) + "\n")
