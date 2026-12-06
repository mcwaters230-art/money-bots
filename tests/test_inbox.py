"""POST /inbox auth and GET /health."""

from __future__ import annotations

import json

import pytest

from pythonanywhere_bot.app import create_app
from pythonanywhere_bot import handler
from tests.conftest import read_jsonl, sample_message


@pytest.fixture
def client():
    return create_app().test_client()


def _auth(token: str = "test-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == '{"ok":true,"bot":"pa-bot"}\n'


def test_inbox_rejects_missing_token(client, tmp_path) -> None:
    response = client.post("/inbox", json=sample_message())
    assert response.status_code == 401
    assert response.get_json()["ok"] is False
    assert read_jsonl(tmp_path / "inbox.jsonl") == []


def test_inbox_rejects_wrong_token(client, tmp_path) -> None:
    response = client.post("/inbox", json=sample_message(), headers=_auth("wrong"))
    assert response.status_code == 401
    assert read_jsonl(tmp_path / "inbox.jsonl") == []


def test_inbox_rejects_when_token_unset(client, monkeypatch) -> None:
    monkeypatch.setenv("INBOX_TOKEN", "")
    response = client.post("/inbox", json=sample_message(), headers=_auth(""))
    assert response.status_code == 401


def test_inbox_accepts_right_token(client, tmp_path) -> None:
    message = sample_message(type="status", text="ready")
    response = client.post("/inbox", json=message, headers=_auth())
    assert response.status_code == 200
    assert response.get_json() == {"ok": True}
    assert read_jsonl(tmp_path / "inbox.jsonl") == [message]


def test_inbox_rejects_invalid_message(client, tmp_path) -> None:
    response = client.post(
        "/inbox",
        json=sample_message(type="nope"),
        headers=_auth(),
    )
    assert response.status_code == 400
    assert "type" in response.get_json()["error"]
    assert read_jsonl(tmp_path / "inbox.jsonl") == []


def test_message_is_acked_through_outbound_client(client, fake_webhook, tmp_path) -> None:
    incoming = sample_message(text="hi")
    incoming["from"] = "grok"
    response = client.post("/inbox", json=incoming, headers=_auth())
    assert response.status_code == 200
    stored = read_jsonl(tmp_path / "inbox.jsonl")
    assert stored[0]["from"] == "grok"
    assert len(fake_webhook.hits) == 1
    ack = json.loads(fake_webhook.hits[0]["body"])
    assert ack["from"] == "pa-bot"
    assert ack["to"] == "grok"
    assert ack["type"] == "status"
    assert ack["text"] == "ack"
    assert fake_webhook.hits[0]["authorization"] == "Bearer test-key"


def test_handle_is_pluggable(client, monkeypatch, tmp_path) -> None:
    seen: list[dict] = []
    monkeypatch.setattr(handler, "handle", seen.append)
    message = sample_message(type="status", text="ping")
    response = client.post("/inbox", json=message, headers=_auth())
    assert response.status_code == 200
    assert seen == [message]
