"""Append-only JSONL files for the inbox and the failed outbox."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

lock = threading.Lock()


def append_jsonl(path: Path, message: dict[str, Any]) -> None:
    """Append one JSON object as a single line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with lock:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def read_lines(path: Path) -> list[str]:
    """Return non-empty lines, or an empty list when the file is missing."""
    if not path.is_file():
        return []
    with lock:
        text = path.read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.strip()]
