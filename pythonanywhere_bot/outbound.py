"""Deliver one validated message.

``OUTBOUND_MODE=outbox`` (the default, and the free-plan path) appends the
message to ``logs/outbox.sqlite``. ``OUTBOUND_MODE=webhook`` POSTs it once,
with an 8 second timeout, and appends failures to ``logs/outbox_failed.jsonl``.
``requests`` follows the ``https_proxy`` PythonAnywhere already sets.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import requests

from pythonanywhere_bot.config import get_settings
from pythonanywhere_bot.messages import ValidationError, validate_message
from pythonanywhere_bot.outbox_db import enqueue
from pythonanywhere_bot.store import append_jsonl, lock

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 8.0


@dataclass(frozen=True)
class SendResult:
    ok: bool
    status_code: int | None = None
    error: str | None = None
    queued: bool = False


def send(
    message: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    record_failure: bool = True,
) -> SendResult:
    """Validate ``message``, then queue it or POST it.

    Invalid messages are not stored. Outbox mode does not open a network
    connection. Webhook mode is the previous POST behavior.
    """
    validate_message(message)
    settings = get_settings()
    if settings.outbound_mode == "outbox":
        enqueue(settings.outbox_db_path, message)
        logger.info("queued type=%s to=%s", message.get("type"), message.get("to"))
        return SendResult(ok=True, queued=True)
    if settings.outbound_mode != "webhook":
        return SendResult(ok=False, error="OUTBOUND_MODE must be outbox or webhook")
    if not settings.grok_webhook_key:
        return _fail(
            message,
            "GROK_WEBHOOK_KEY is not set",
            record_failure=record_failure,
            status_code=None,
        )

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.grok_webhook_key}",
    }
    try:
        response = requests.post(
            settings.grok_webhook_url,
            json=message,
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        return _fail(
            message,
            f"request failed: {exc.__class__.__name__}",
            record_failure=record_failure,
            status_code=None,
        )

    if response.status_code < 200 or response.status_code >= 300:
        return _fail(
            message,
            f"HTTP {response.status_code}",
            record_failure=record_failure,
            status_code=response.status_code,
        )
    return SendResult(ok=True, status_code=response.status_code)


def retry_failed() -> tuple[int, int]:
    """Resend every line in the failed outbox.

    Returns ``(sent, still_failed)``. Lines that still fail stay in the file.
    """
    settings = get_settings()
    path = settings.outbox_failed_path
    processing = path.with_name(path.name + ".retrying")

    with lock:
        if not path.exists() and not processing.exists():
            return 0, 0
        if path.exists() and processing.exists():
            leftover = processing.read_text(encoding="utf-8")
            if leftover and not leftover.endswith("\n"):
                leftover += "\n"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(leftover)
            processing.unlink()
        if not path.exists() and processing.exists():
            processing.rename(path)
        path.rename(processing)

    lines = [
        line
        for line in processing.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    sent = 0
    failed: list[str] = []
    for line in lines:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("dropping unreadable outbox line")
            continue
        if not isinstance(payload, dict):
            logger.warning("dropping non-object outbox line")
            continue
        try:
            result = send(payload, record_failure=False)
        except ValidationError:
            logger.warning("dropping invalid outbox line")
            continue
        if result.ok:
            sent += 1
        else:
            failed.append(line)

    with lock:
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(f"{line}\n" for line in failed)
        combined = body + current
        if combined:
            path.write_text(combined, encoding="utf-8")
        elif path.exists():
            path.unlink()
    processing.unlink(missing_ok=True)
    logger.info("retry_failed sent=%s still_failed=%s", sent, len(failed))
    return sent, len(failed)


def _fail(
    message: dict[str, Any],
    error: str,
    *,
    record_failure: bool,
    status_code: int | None,
) -> SendResult:
    settings = get_settings()
    if record_failure:
        append_jsonl(settings.outbox_failed_path, message)
        logger.warning(
            "webhook send failed (%s); appended %s",
            error,
            settings.outbox_failed_path,
        )
    else:
        logger.warning("webhook send failed (%s)", error)
    return SendResult(ok=False, status_code=status_code, error=error)
