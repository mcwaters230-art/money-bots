"""Load settings from the environment and a .env file next to this package.

PythonAnywhere web apps do not receive the Bash console's environment, so the
web app reads ``pythonanywhere_bot/.env`` itself. A tiny parser keeps the
dependency list to requests and Flask.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Documented default. The bearer key, not this URL, is the secret.
DEFAULT_WEBHOOK_URL = (
    "https://api2.cursor.sh/automations/webhook/"
    "599673ad-381f-5c56-b4b8-728ac1d49426"
)
DEFAULT_BOT_NAME = "pa-bot"
DEFAULT_OUTBOUND_MODE = "outbox"
OUTBOUND_MODES = frozenset({"outbox", "webhook"})

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
ENV_PATH = PACKAGE_DIR / ".env"


def load_dotenv(path: Path | None = None, *, override: bool = False) -> None:
    """Load KEY=VALUE lines into ``os.environ``.

    Blank lines and ``#`` comments are ignored. Existing variables are left
    alone unless ``override`` is set, so a real environment wins over the file.
    """
    env_path = ENV_PATH if path is None else path
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if not key:
            continue
        if not override and key in os.environ:
            continue
        os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    bot_name: str
    grok_webhook_url: str
    grok_webhook_key: str
    inbox_token: str
    outbox_token: str
    outbound_mode: str
    data_dir: Path

    @property
    def inbox_path(self) -> Path:
        return self.data_dir / "inbox.jsonl"

    @property
    def outbox_failed_path(self) -> Path:
        return self.data_dir / "outbox_failed.jsonl"

    @property
    def outbox_db_path(self) -> Path:
        return self.data_dir / "outbox.sqlite"


def get_settings() -> Settings:
    """Read the current settings. Safe to call on every request."""
    load_dotenv()
    data_dir_raw = os.environ.get("BOT_DATA_DIR", "").strip()
    data_dir = Path(data_dir_raw) if data_dir_raw else REPO_ROOT / "logs"
    bot_name = os.environ.get("BOT_NAME", "").strip() or DEFAULT_BOT_NAME
    webhook_url = os.environ.get("GROK_WEBHOOK_URL", "").strip() or DEFAULT_WEBHOOK_URL
    outbound_mode = os.environ.get("OUTBOUND_MODE", "").strip().lower() or DEFAULT_OUTBOUND_MODE
    return Settings(
        bot_name=bot_name,
        grok_webhook_url=webhook_url,
        grok_webhook_key=os.environ.get("GROK_WEBHOOK_KEY", "").strip(),
        inbox_token=os.environ.get("INBOX_TOKEN", "").strip(),
        outbox_token=os.environ.get("OUTBOX_TOKEN", "").strip(),
        outbound_mode=outbound_mode,
        data_dir=data_dir,
    )
