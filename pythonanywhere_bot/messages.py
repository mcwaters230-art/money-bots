"""Validate the JSON messages shared by the webhook and the inbox."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

MESSAGE_TYPES: frozenset[str] = frozenset(
    {"message", "signal", "status", "heartbeat", "error"}
)
INSTRUMENTS: frozenset[str] = frozenset({"stock", "option"})
SIGNAL_FIELDS: tuple[str, ...] = (
    "source",
    "ticker",
    "side",
    "instrument",
    "strike",
    "expiry",
    "entry",
    "stop",
    "target",
    "confidence",
)
REQUIRED_FIELDS: tuple[str, ...] = ("from", "to", "type", "text", "time")
MAX_TEXT_LENGTH = 500


class ValidationError(ValueError):
    """A message does not match the bridge schema."""


def utc_now_iso() -> str:
    """Current time as UTC ISO 8601 with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_message(message: Any) -> dict[str, Any]:
    """Return ``message`` if it matches the schema, otherwise raise."""
    if not isinstance(message, dict):
        raise ValidationError("message must be a JSON object")

    for field in REQUIRED_FIELDS:
        if field not in message:
            raise ValidationError(f"missing required field {field}")

    _require_text(message["from"], "from")
    _require_text(message["to"], "to")
    message_type = message["type"]
    if message_type not in MESSAGE_TYPES:
        allowed = ", ".join(sorted(MESSAGE_TYPES))
        raise ValidationError(f"type must be one of: {allowed}")
    _require_text(message["text"], "text")
    if len(message["text"]) > MAX_TEXT_LENGTH:
        raise ValidationError(f"text must be {MAX_TEXT_LENGTH} characters or fewer")
    _require_utc(message["time"])

    data = message.get("data", None)
    if "data" in message and data is not None and not isinstance(data, dict):
        raise ValidationError("data must be a JSON object")

    if message_type == "signal":
        if not isinstance(data, dict):
            raise ValidationError("signal messages require a data object")
        _validate_signal_data(data)

    try:
        json.dumps(message, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError("message is not JSON serializable") from exc

    return message


def build_message(
    *,
    to: str,
    type: str,
    text: str,
    data: dict[str, Any] | None = None,
    from_bot: str | None = None,
    time: str | None = None,
) -> dict[str, Any]:
    """Build a validated outbound message. ``from`` defaults to ``BOT_NAME``."""
    if from_bot is None:
        from pythonanywhere_bot.config import get_settings

        from_bot = get_settings().bot_name
    message: dict[str, Any] = {
        "from": from_bot,
        "to": to,
        "type": type,
        "text": text,
        "time": time or utc_now_iso(),
    }
    if data is not None:
        message["data"] = data
    return validate_message(message)


def _require_text(value: Any, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")


def _require_utc(value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("time must be an ISO 8601 UTC timestamp")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError("time must be an ISO 8601 UTC timestamp") from exc
    offset = parsed.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        raise ValidationError("time must be UTC")


def _require_number(value: Any, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field} must be a number")


def _validate_signal_data(data: dict[str, Any]) -> None:
    missing = [field for field in SIGNAL_FIELDS if field not in data]
    if missing:
        names = ", ".join(missing)
        raise ValidationError(f"signal data missing {names}")

    for field in ("source", "ticker", "side"):
        _require_text(data[field], field)

    instrument = data["instrument"]
    if instrument not in INSTRUMENTS:
        raise ValidationError("instrument must be stock or option")

    _require_number(data["entry"], "entry")
    _require_number(data["stop"], "stop")
    _require_number(data["target"], "target")
    _require_number(data["confidence"], "confidence")

    if instrument == "option":
        _require_number(data["strike"], "strike")
        _require_text(data["expiry"], "expiry")
        return

    strike = data["strike"]
    if strike is not None:
        _require_number(strike, "strike")
    expiry = data["expiry"]
    if expiry is not None and not isinstance(expiry, str):
        raise ValidationError("expiry must be a string or null")
