from __future__ import annotations

import json
from pathlib import Path


def notify(path: Path, text: str) -> None:
    message = text.strip()
    if not message:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"text": message}, separators=(",", ":")) + "\n")
