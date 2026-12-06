"""Schema validation for outbound and inbound messages."""

from __future__ import annotations

import pytest

from pythonanywhere_bot.config import DEFAULT_OUTBOUND_MODE, DEFAULT_WEBHOOK_URL, get_settings
from pythonanywhere_bot.messages import (
    MAX_TEXT_LENGTH,
    ValidationError,
    build_message,
    validate_message,
)
from pythonanywhere_bot.outbound import DEFAULT_TIMEOUT_SECONDS
from tests.conftest import sample_message, signal_data


def test_documented_defaults() -> None:
    assert (
        DEFAULT_WEBHOOK_URL
        == "https://api2.cursor.sh/automations/webhook/599673ad-381f-5c56-b4b8-728ac1d49426"
    )
    assert DEFAULT_TIMEOUT_SECONDS == 8
    assert DEFAULT_OUTBOUND_MODE == "outbox"


def test_unset_mode_defaults_to_outbox(monkeypatch) -> None:
    monkeypatch.delenv("OUTBOUND_MODE", raising=False)
    assert get_settings().outbound_mode == "outbox"


def test_valid_message_keeps_field_names() -> None:
    message = validate_message(sample_message())
    assert set(message) == {"from", "to", "type", "text", "time"}
    assert message["to"] == "viper"


def test_missing_required_field() -> None:
    message = sample_message()
    del message["text"]
    with pytest.raises(ValidationError, match="text"):
        validate_message(message)


def test_type_must_be_known() -> None:
    with pytest.raises(ValidationError, match="type"):
        validate_message(sample_message(type="trade"))


def test_time_must_be_utc() -> None:
    with pytest.raises(ValidationError, match="UTC"):
        validate_message(sample_message(time="2026-12-06T23:00:00+01:00"))
    with pytest.raises(ValidationError, match="UTC"):
        validate_message(sample_message(time="2026-12-06T23:00:00"))
    validate_message(sample_message(time="2026-12-06T23:00:00+00:00"))


def test_data_must_be_object() -> None:
    with pytest.raises(ValidationError, match="data"):
        validate_message(sample_message(data=["nope"]))


def test_text_length_is_capped() -> None:
    with pytest.raises(ValidationError, match="500"):
        validate_message(sample_message(text="x" * (MAX_TEXT_LENGTH + 1)))


def test_signal_stock_allows_null_strike_and_expiry() -> None:
    message = validate_message(sample_message(type="signal", text="idea", data=signal_data()))
    assert message["data"]["instrument"] == "stock"


def test_signal_requires_data_fields() -> None:
    with pytest.raises(ValidationError, match="data"):
        validate_message(sample_message(type="signal", text="idea"))
    data = signal_data()
    del data["ticker"]
    with pytest.raises(ValidationError, match="ticker"):
        validate_message(sample_message(type="signal", text="idea", data=data))


def test_signal_option_requires_strike_and_expiry() -> None:
    data = signal_data(instrument="option", strike=None, expiry=None)
    with pytest.raises(ValidationError, match="strike"):
        validate_message(sample_message(type="signal", text="idea", data=data))
    data["strike"] = 200
    data["expiry"] = "2026-12-19"
    validate_message(sample_message(type="signal", text="idea", data=data))


def test_signal_rejects_bad_instrument_and_bool_numbers() -> None:
    with pytest.raises(ValidationError, match="instrument"):
        validate_message(
            sample_message(type="signal", text="idea", data=signal_data(instrument="future"))
        )
    with pytest.raises(ValidationError, match="confidence"):
        validate_message(
            sample_message(type="signal", text="idea", data=signal_data(confidence=True))
        )


def test_build_message_fills_from_and_time() -> None:
    message = build_message(to="viper", type="heartbeat", text="alive")
    assert message["from"] == "pa-bot"
    assert message["type"] == "heartbeat"
    assert message["time"].endswith("Z")
