"""Pull outbox: queue instead of POST, then let Viper poll and ack."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from pythonanywhere_bot.app import create_app
from pythonanywhere_bot.outbound import send
from tests.conftest import sample_message

ROOT = Path(__file__).resolve().parents[1]
OUTBOX_AUTH = {"Authorization": "Bearer outbox-token"}


@pytest.fixture
def client():
    return create_app().test_client()


def test_outbox_rejects_missing_wrong_and_inbox_token(client, monkeypatch) -> None:
    assert client.get("/outbox").status_code == 401
    assert client.get("/outbox", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/outbox", headers={"Authorization": "Bearer test-token"}).status_code == 401
    assert client.post("/outbox/ack", json={"ids": [1]}).status_code == 401
    wrong_ack = client.post(
        "/outbox/ack",
        json={"ids": [1]},
        headers={"Authorization": "Bearer wrong"},
    )
    assert wrong_ack.status_code == 401

    monkeypatch.setenv("OUTBOX_TOKEN", "")
    assert client.get("/outbox", headers=OUTBOX_AUTH).status_code == 401

    inbox = client.post(
        "/inbox",
        json=sample_message(type="status", text="ready"),
        headers=OUTBOX_AUTH,
    )
    assert inbox.status_code == 401


def test_send_in_outbox_mode_queues_and_does_not_post(fake_webhook, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("OUTBOUND_MODE", "outbox")
    result = send(sample_message(text="queued-hi"))
    assert result.ok is True
    assert result.queued is True
    assert fake_webhook.hits == []
    assert not (tmp_path / "outbox_failed.jsonl").exists()

    listed = _pending(client_from_env())
    assert [item["message"]["text"] for item in listed] == ["queued-hi"]
    assert isinstance(listed[0]["id"], int)


def test_get_outbox_is_oldest_first(client, monkeypatch) -> None:
    monkeypatch.setenv("OUTBOUND_MODE", "outbox")
    send(sample_message(text="first"))
    send(sample_message(text="second"))
    send(sample_message(text="third"))

    response = client.get("/outbox?limit=2", headers=OUTBOX_AUTH)
    assert response.status_code == 200
    messages = response.get_json()["messages"]
    assert [item["message"]["text"] for item in messages] == ["first", "second"]
    assert messages[0]["id"] < messages[1]["id"]


def test_ack_removes_pending_and_is_idempotent(client, monkeypatch) -> None:
    monkeypatch.setenv("OUTBOUND_MODE", "outbox")
    send(sample_message(text="one"))
    send(sample_message(text="two"))
    listed = client.get("/outbox", headers=OUTBOX_AUTH).get_json()["messages"]
    first_id = listed[0]["id"]

    unknown = client.post(
        "/outbox/ack",
        json={"ids": [999999, "nope"]},
        headers=OUTBOX_AUTH,
    )
    assert unknown.status_code == 200
    still = client.get("/outbox", headers=OUTBOX_AUTH).get_json()["messages"]
    assert [item["message"]["text"] for item in still] == ["one", "two"]

    acked = client.post("/outbox/ack", json={"ids": [first_id]}, headers=OUTBOX_AUTH)
    assert acked.status_code == 200
    assert acked.get_json() == {"ok": True}
    left = client.get("/outbox", headers=OUTBOX_AUTH).get_json()["messages"]
    assert [item["message"]["text"] for item in left] == ["two"]

    again = client.post(
        "/outbox/ack",
        json={"ids": [first_id, 999999]},
        headers=OUTBOX_AUTH,
    )
    assert again.status_code == 200
    left_again = client.get("/outbox", headers=OUTBOX_AUTH).get_json()["messages"]
    assert [item["message"]["text"] for item in left_again] == ["two"]


def test_inbox_ack_is_queued_not_posted(client, fake_webhook, monkeypatch) -> None:
    monkeypatch.setenv("OUTBOUND_MODE", "outbox")
    incoming = sample_message(text="hi")
    incoming["from"] = "grok"
    response = client.post(
        "/inbox",
        json=incoming,
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200
    assert fake_webhook.hits == []
    pending = client.get("/outbox", headers=OUTBOX_AUTH).get_json()["messages"]
    assert pending[0]["message"]["type"] == "status"
    assert pending[0]["message"]["text"] == "ack"
    assert pending[0]["message"]["to"] == "grok"


def test_poller_prints_messages_then_acks(monkeypatch) -> None:
    monkeypatch.setenv("OUTBOUND_MODE", "outbox")
    send(sample_message(text="first"))
    send(sample_message(text="second"))
    server, port = _serve()
    try:
        first = _poll(port, "outbox-token")
        assert first.returncode == 0, first.stderr
        lines = [line for line in first.stdout.splitlines() if line.strip()]
        assert [json.loads(line)["text"] for line in lines] == ["first", "second"]

        second = _poll(port, "outbox-token")
        assert second.returncode == 0, second.stderr
        assert second.stdout == ""
    finally:
        _stop(server)


def test_poller_auth_error_is_nonzero(monkeypatch) -> None:
    monkeypatch.setenv("OUTBOUND_MODE", "outbox")
    server, port = _serve()
    try:
        failed = _poll(port, "wrong-token")
        assert failed.returncode != 0
        assert failed.stdout == ""
        assert "HTTP 401" in failed.stderr
    finally:
        _stop(server)


def _pending(client) -> list[dict]:
    response = client.get("/outbox", headers=OUTBOX_AUTH)
    assert response.status_code == 200
    return response.get_json()["messages"]


def client_from_env():
    return create_app().test_client()


def _serve():
    server = make_server("127.0.0.1", 0, create_app())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def _stop(server) -> None:
    server.shutdown()
    server.server_close()


def _poll(port: int, token: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["BRIDGE_URL"] = f"http://127.0.0.1:{port}"
    env["OUTBOX_TOKEN"] = token
    return subprocess.run(
        [sys.executable, "-m", "pythonanywhere_bot.poll_outbox"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
