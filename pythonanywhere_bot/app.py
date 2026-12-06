"""Flask inbox and pull outbox for the Grok bridge."""

from __future__ import annotations

import logging
from typing import Any

from flask import Flask, request

from pythonanywhere_bot import handler
from pythonanywhere_bot.auth import bearer_matches
from pythonanywhere_bot.config import get_settings
from pythonanywhere_bot.messages import ValidationError, validate_message
from pythonanywhere_bot.outbox_db import ack, list_pending
from pythonanywhere_bot.store import append_jsonl

logger = logging.getLogger(__name__)

DEFAULT_OUTBOX_LIMIT = 50
MAX_OUTBOX_LIMIT = 500


def create_app() -> Flask:
    """Build the WSGI app. Settings are read on each request."""
    application = Flask(__name__)
    application.json.sort_keys = False

    @application.get("/health")
    def health() -> tuple[dict[str, Any], int]:
        settings = get_settings()
        return {"ok": True, "bot": settings.bot_name}, 200

    @application.post("/inbox")
    def inbox() -> tuple[dict[str, Any], int]:
        settings = get_settings()
        if not bearer_matches(request.headers.get("Authorization"), settings.inbox_token):
            return {"ok": False, "error": "unauthorized"}, 401

        payload = request.get_json(force=False, silent=True)
        try:
            message = validate_message(payload)
        except ValidationError as exc:
            return {"ok": False, "error": str(exc)}, 400

        append_jsonl(settings.inbox_path, message)
        try:
            handler.handle(message)
        except Exception:
            logger.exception("inbox handler failed")
            return {"ok": False, "error": "handler failed"}, 500
        return {"ok": True}, 200

    @application.get("/outbox")
    def outbox_list() -> tuple[dict[str, Any], int]:
        settings = get_settings()
        if not bearer_matches(request.headers.get("Authorization"), settings.outbox_token):
            return {"ok": False, "error": "unauthorized"}, 401
        limit = _outbox_limit(request.args.get("limit"))
        if limit is None:
            return {"ok": False, "error": "limit must be a positive integer"}, 400
        return {"ok": True, "messages": list_pending(settings.outbox_db_path, limit)}, 200

    @application.post("/outbox/ack")
    def outbox_ack() -> tuple[dict[str, Any], int]:
        settings = get_settings()
        if not bearer_matches(request.headers.get("Authorization"), settings.outbox_token):
            return {"ok": False, "error": "unauthorized"}, 401
        payload = request.get_json(force=False, silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("ids"), list):
            return {"ok": False, "error": "body must be an object with an ids list"}, 400
        ids = [parsed for item in payload["ids"] if (parsed := _message_id(item)) is not None]
        ack(settings.outbox_db_path, ids)
        return {"ok": True}, 200

    return application


def _outbox_limit(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return DEFAULT_OUTBOX_LIMIT
    if not raw.isdigit():
        return None
    value = int(raw)
    if value < 1:
        return None
    return min(value, MAX_OUTBOX_LIMIT)


def _message_id(value: Any) -> int | None:
    """Positive int ids. Anything else is treated as an unknown id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return int(value)
    return None


app = create_app()


if __name__ == "__main__":
    # Local only. PythonAnywhere imports ``app`` and must not call app.run().
    import os

    from pythonanywhere_bot.logging_setup import configure_logging

    configure_logging()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8765")))
