"""Shared fixtures. Tests never use the real Grok webhook."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Point the bot at a temp directory and a closed local URL."""
    for name in (
        "BOT_NAME",
        "GROK_WEBHOOK_URL",
        "GROK_WEBHOOK_KEY",
        "INBOX_TOKEN",
        "OUTBOX_TOKEN",
        "OUTBOUND_MODE",
        "BRIDGE_URL",
        "BOT_DATA_DIR",
        "HEARTBEAT_TO",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BOT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOT_NAME", "pa-bot")
    monkeypatch.setenv("GROK_WEBHOOK_URL", "http://127.0.0.1:9/unused")
    monkeypatch.setenv("GROK_WEBHOOK_KEY", "test-key")
    monkeypatch.setenv("INBOX_TOKEN", "test-token")
    monkeypatch.setenv("OUTBOX_TOKEN", "outbox-token")
    # Existing webhook tests opt into POST. Production default is outbox.
    monkeypatch.setenv("OUTBOUND_MODE", "webhook")
    return tmp_path


def sample_message(**overrides: Any) -> dict[str, Any]:
    message: dict[str, Any] = {
        "from": "pa-bot",
        "to": "viper",
        "type": "message",
        "text": "hi",
        "time": "2026-12-06T23:00:00Z",
    }
    message.update(overrides)
    return message


def signal_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "source": "scan",
        "ticker": "AAPL",
        "side": "buy",
        "instrument": "stock",
        "strike": None,
        "expiry": None,
        "entry": 190.5,
        "stop": 185,
        "target": 200,
        "confidence": 0.7,
    }
    data.update(overrides)
    return data


class _WebhookHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        self.server.hits.append(  # type: ignore[attr-defined]
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "content_type": self.headers.get("Content-Type"),
                "body": body,
            }
        )
        delay = getattr(self.server, "delay", 0)
        if delay:
            time.sleep(delay)
        payload = b'{"ok":true}'
        status = getattr(self.server, "status", 200)
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def log_message(self, fmt: str, *args: Any) -> None:
        return


@pytest.fixture
def fake_webhook(monkeypatch: pytest.MonkeyPatch):
    """Local HTTP server standing in for the Grok webhook."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _WebhookHandler)
    server.daemon_threads = True  # type: ignore[attr-defined]
    server.hits = []  # type: ignore[attr-defined]
    server.status = 200  # type: ignore[attr-defined]
    server.delay = 0  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    url = f"http://{host}:{port}/webhook"
    monkeypatch.setenv("GROK_WEBHOOK_URL", url)
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def read_jsonl(path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows
