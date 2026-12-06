"""Pull pending messages from the PythonAnywhere bridge.

Run this on Viper's Linux box, not on PythonAnywhere. It uses the standard
library only.

    BRIDGE_URL=https://YOURUSERNAME.pythonanywhere.com \\
    OUTBOX_TOKEN=... \\
    python -m pythonanywhere_bot.poll_outbox

Each pending message is printed as one JSON line on stdout. Those ids are
then acked. An empty outbox exits 0 with no output. The next run will print
a message again if this process dies after printing it and before the ack.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

TIMEOUT_SECONDS = 8


class PollError(Exception):
    """The bridge could not be reached."""


def main() -> int:
    bridge = os.environ.get("BRIDGE_URL", "").strip().rstrip("/")
    token = os.environ.get("OUTBOX_TOKEN", "").strip()
    if not bridge or not token:
        print("BRIDGE_URL and OUTBOX_TOKEN are required", file=sys.stderr)
        return 2

    try:
        status, raw = _request("GET", f"{bridge}/outbox", token)
    except PollError as exc:
        print(f"GET /outbox failed: {exc}", file=sys.stderr)
        return 1
    if status != 200:
        print(f"GET /outbox failed: HTTP {status}", file=sys.stderr)
        return 1

    messages = _messages(raw)
    if messages is None:
        print("GET /outbox failed: bad JSON", file=sys.stderr)
        return 1
    if not messages:
        return 0

    ids: list[Any] = []
    for item in messages:
        message = item["message"]
        sys.stdout.write(
            json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        )
        ids.append(item["id"])
    sys.stdout.flush()

    try:
        status, _raw = _request(
            "POST",
            f"{bridge}/outbox/ack",
            token,
            {"ids": ids},
        )
    except PollError as exc:
        print(f"POST /outbox/ack failed: {exc}", file=sys.stderr)
        return 1
    if status != 200:
        print(f"POST /outbox/ack failed: HTTP {status}", file=sys.stderr)
        return 1
    return 0


def _messages(raw: bytes) -> list[dict[str, Any]] | None:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return None
    parsed: list[dict[str, Any]] = []
    for item in messages:
        if (
            not isinstance(item, dict)
            or "id" not in item
            or not isinstance(item.get("message"), dict)
        ):
            return None
        parsed.append(item)
    return parsed


def _request(
    method: str,
    url: str,
    token: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, bytes]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        reason = exc.reason.__class__.__name__ if exc.reason else "URLError"
        raise PollError(reason) from exc


if __name__ == "__main__":
    raise SystemExit(main())
