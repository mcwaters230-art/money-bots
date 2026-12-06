"""Pluggable inbox handler.

Replace ``handle`` to plug in trading or restock behavior. The Flask app calls
``handler.handle(message)`` through this module, so either edit this function
or assign ``pythonanywhere_bot.handler.handle = your_function``. The function
receives one validated message dict.
"""

from __future__ import annotations

import logging
from typing import Any

from pythonanywhere_bot.config import get_settings
from pythonanywhere_bot.messages import ValidationError, build_message
from pythonanywhere_bot.outbound import send

logger = logging.getLogger(__name__)


def handle(message: dict[str, Any]) -> None:
    """Log the message and, for type ``message``, send a status ack."""
    logger.info(
        "inbox type=%s from=%s to=%s text=%s",
        message.get("type"),
        message.get("from"),
        message.get("to"),
        message.get("text"),
    )
    if message.get("type") != "message":
        return
    settings = get_settings()
    try:
        ack = build_message(
            from_bot=settings.bot_name,
            to=str(message.get("from", "")),
            type="status",
            text="ack",
            data={"received_type": "message"},
        )
    except ValidationError:
        logger.exception("could not build ack")
        return
    result = send(ack)
    if not result.ok:
        logger.warning("ack was not delivered: %s", result.error)
