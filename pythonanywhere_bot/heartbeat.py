"""Heartbeat: ``python -m pythonanywhere_bot.heartbeat``.

In the default outbox mode this queues ``type=heartbeat`` for Viper to pull.
Webhook mode POSTs it. ``HEARTBEAT_TO`` defaults to ``viper``. On a free
PythonAnywhere account, run it by hand. See DEPLOY.md.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Sequence

from pythonanywhere_bot.logging_setup import configure_logging
from pythonanywhere_bot.messages import ValidationError, build_message
from pythonanywhere_bot.outbound import send


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging()
    parser = argparse.ArgumentParser(prog="python -m pythonanywhere_bot.heartbeat")
    parser.add_argument(
        "--to",
        default=None,
        help="Destination bot. Defaults to HEARTBEAT_TO or viper.",
    )
    parser.add_argument("--text", default="alive")
    args = parser.parse_args(argv)
    destination = args.to or os.environ.get("HEARTBEAT_TO", "").strip() or "viper"

    try:
        message = build_message(to=destination, type="heartbeat", text=args.text)
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    result = send(message)
    if not result.ok:
        print(result.error or "heartbeat failed", file=sys.stderr)
        return 1
    verb = "queued" if result.queued else "sent"
    print(f"heartbeat {verb} to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
