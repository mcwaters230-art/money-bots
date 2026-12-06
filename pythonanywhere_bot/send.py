"""Send one message: ``python -m pythonanywhere_bot.send``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from pythonanywhere_bot.logging_setup import configure_logging
from pythonanywhere_bot.messages import MESSAGE_TYPES, ValidationError, build_message
from pythonanywhere_bot.outbound import send


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging()
    parser = argparse.ArgumentParser(prog="python -m pythonanywhere_bot.send")
    parser.add_argument("--to", required=True, help="Destination bot name, such as viper")
    parser.add_argument("--type", required=True, choices=sorted(MESSAGE_TYPES))
    parser.add_argument("--text", required=True)
    parser.add_argument("--data", help="JSON object. Required when type is signal.")
    args = parser.parse_args(argv)

    data: dict[str, Any] | None = None
    if args.data:
        try:
            parsed = json.loads(args.data)
        except json.JSONDecodeError as exc:
            print(f"--data is not valid JSON: {exc}", file=sys.stderr)
            return 2
        if not isinstance(parsed, dict):
            print("--data must be a JSON object", file=sys.stderr)
            return 2
        data = parsed
    elif args.type == "signal":
        parser.error("--data is required when --type is signal")

    try:
        message = build_message(to=args.to, type=args.type, text=args.text, data=data)
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    result = send(message)
    if not result.ok:
        print(result.error or "send failed", file=sys.stderr)
        return 1
    print("queued" if result.queued else "sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
