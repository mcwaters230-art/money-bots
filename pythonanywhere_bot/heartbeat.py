"""Scheduled heartbeat: ``python -m pythonanywhere_bot.heartbeat``.

Sends ``type=heartbeat`` to ``HEARTBEAT_TO`` (default ``viper``). Point a
PythonAnywhere scheduled task at this module. See DEPLOY.md.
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
    print(f"heartbeat sent to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
