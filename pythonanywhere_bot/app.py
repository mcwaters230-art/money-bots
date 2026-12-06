"""Flask inbox for messages posted by Grok Bots."""

from __future__ import annotations

import logging
from typing import Any

from flask import Flask, request

from pythonanywhere_bot import handler
from pythonanywhere_bot.auth import bearer_matches
from pythonanywhere_bot.config import get_settings
from pythonanywhere_bot.messages import ValidationError, validate_message
from pythonanywhere_bot.store import append_jsonl

logger = logging.getLogger(__name__)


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

    return application


app = create_app()


if __name__ == "__main__":
    # Local only. PythonAnywhere imports ``app`` and must not call app.run().
    import os

    from pythonanywhere_bot.logging_setup import configure_logging

    configure_logging()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8765")))
