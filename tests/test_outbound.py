"""Outbound client against a local fake webhook. Never calls api2.cursor.sh."""

from __future__ import annotations

import json

import pytest

from pythonanywhere_bot.messages import ValidationError
from pythonanywhere_bot.outbound import retry_failed, send
from pythonanywhere_bot import outbound as outbound_module
from pythonanywhere_bot.send import main as send_main
from pythonanywhere_bot.heartbeat import main as heartbeat_main
from pythonanywhere_bot.retry_failed import main as retry_main
from tests.conftest import read_jsonl, sample_message


def test_send_posts_json_with_bearer_token(fake_webhook) -> None:
    message = sample_message()
    result = send(message)
    assert result.ok is True
    assert result.status_code == 200
    assert len(fake_webhook.hits) == 1
    hit = fake_webhook.hits[0]
    assert hit["path"] == "/webhook"
    assert hit["authorization"] == "Bearer test-key"
    assert hit["content_type"] == "application/json"
    assert json.loads(hit["body"]) == message


def test_http_error_is_saved_once(fake_webhook, tmp_path) -> None:
    fake_webhook.status = 500
    result = send(sample_message())
    assert result.ok is False
    assert result.status_code == 500
    assert len(fake_webhook.hits) == 1
    saved = read_jsonl(tmp_path / "outbox_failed.jsonl")
    assert saved == [sample_message()]


def test_timeout_is_a_single_try(fake_webhook, tmp_path) -> None:
    fake_webhook.delay = 1.0
    result = send(sample_message(), timeout=0.2)
    assert result.ok is False
    assert result.error is not None
    assert "request failed" in result.error
    assert len(fake_webhook.hits) == 1
    assert read_jsonl(tmp_path / "outbox_failed.jsonl") == [sample_message()]


def test_invalid_message_is_not_sent(fake_webhook, tmp_path) -> None:
    with pytest.raises(ValidationError):
        send(sample_message(type="nope"))
    assert fake_webhook.hits == []
    assert not (tmp_path / "outbox_failed.jsonl").exists()


def test_missing_key_does_not_call_the_network(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("GROK_WEBHOOK_KEY", "")
    called: list[int] = []

    def explode(*_args, **_kwargs):
        called.append(1)
        raise AssertionError("requests.post should not run without a key")

    monkeypatch.setattr(outbound_module.requests, "post", explode)
    result = send(sample_message())
    assert result.ok is False
    assert called == []
    assert "GROK_WEBHOOK_KEY" in (result.error or "")
    assert read_jsonl(tmp_path / "outbox_failed.jsonl") == [sample_message()]


def test_retry_failed_then_succeeds(fake_webhook, tmp_path) -> None:
    fake_webhook.status = 503
    assert send(sample_message()).ok is False
    sent, still = retry_failed()
    assert (sent, still) == (0, 1)
    assert len(fake_webhook.hits) == 2

    fake_webhook.status = 200
    sent, still = retry_failed()
    assert (sent, still) == (1, 0)
    assert not (tmp_path / "outbox_failed.jsonl").exists()
    assert len(fake_webhook.hits) == 3


def test_send_command(fake_webhook) -> None:
    code = send_main(["--to", "viper", "--type", "message", "--text", "hi"])
    assert code == 0
    body = json.loads(fake_webhook.hits[0]["body"])
    assert body["from"] == "pa-bot"
    assert body["to"] == "viper"
    assert body["type"] == "message"
    assert body["text"] == "hi"
    assert body["time"].endswith("Z")


def test_heartbeat_command(fake_webhook) -> None:
    code = heartbeat_main([])
    assert code == 0
    body = json.loads(fake_webhook.hits[0]["body"])
    assert body["type"] == "heartbeat"
    assert body["to"] == "viper"
    assert body["text"] == "alive"


def test_retry_drops_lines_that_can_never_send(tmp_path) -> None:
    path = tmp_path / "outbox_failed.jsonl"
    path.write_text('not-json\n{"nope": true}\n', encoding="utf-8")
    sent, still = retry_failed()
    assert (sent, still) == (0, 0)
    assert not path.exists()


def test_retry_command_reports_counts(fake_webhook, tmp_path) -> None:
    line = json.dumps(sample_message()) + "\n"
    (tmp_path / "outbox_failed.jsonl").write_text(line, encoding="utf-8")
    code = retry_main([])
    assert code == 0
    assert len(fake_webhook.hits) == 1
