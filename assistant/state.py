from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def empty_state() -> dict[str, Any]:
    return {
        "morning": {},
        "journal": {},
        "weekly": {},
        "alerts": {},
    }


def load_state(path: Path) -> dict[str, Any]:
    state = empty_state()
    if not path.is_file():
        return state
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return state
    if not isinstance(raw, dict):
        return state
    for key in state:
        value = raw.get(key)
        if isinstance(value, dict):
            state[key] = value
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def mark(state: dict[str, Any], bucket: str, key: str, value: str = "sent") -> None:
    current = dict(state.get(bucket) or {})
    current[key] = value
    state[bucket] = current


def seen(state: dict[str, Any], bucket: str, key: str) -> bool:
    current = state.get(bucket) or {}
    return isinstance(current, dict) and key in current
