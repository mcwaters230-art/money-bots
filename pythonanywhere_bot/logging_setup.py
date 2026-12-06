"""Log to stderr and to ``logs/bot.log``."""

from __future__ import annotations

import logging

from pythonanywhere_bot.config import get_settings


def configure_logging() -> None:
    """Attach handlers once. Later calls do nothing."""
    root = logging.getLogger()
    if root.handlers:
        return
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    file_handler = logging.FileHandler(settings.data_dir / "bot.log", encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(stream)
    root.addHandler(file_handler)
