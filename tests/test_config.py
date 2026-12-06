"""The .env loader used because PythonAnywhere web apps have no shell env."""

from __future__ import annotations

import os

from pythonanywhere_bot.config import load_dotenv


def test_load_dotenv_parses_and_does_not_override(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# comment",
                "BOT_NAME=from-file",
                'GROK_WEBHOOK_KEY="secret-key"',
                "export INBOX_TOKEN='inbox-secret'",
                "NOT_A_PAIR",
                "",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BOT_NAME", "already")
    monkeypatch.delenv("GROK_WEBHOOK_KEY", raising=False)
    monkeypatch.delenv("INBOX_TOKEN", raising=False)

    load_dotenv(env_file)

    assert os.environ["BOT_NAME"] == "already"
    assert os.environ["GROK_WEBHOOK_KEY"] == "secret-key"
    assert os.environ["INBOX_TOKEN"] == "inbox-secret"
