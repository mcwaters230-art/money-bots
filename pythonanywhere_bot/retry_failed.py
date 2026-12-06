"""Retry the failed outbox: ``python -m pythonanywhere_bot.retry_failed``."""

from __future__ import annotations

import sys
from typing import Sequence

from pythonanywhere_bot.logging_setup import configure_logging
from pythonanywhere_bot.outbound import retry_failed


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging()
    args = sys.argv[1:] if argv is None else list(argv)
    if args:
        print("retry_failed takes no arguments", file=sys.stderr)
        return 2
    sent, still_failed = retry_failed()
    print(f"sent={sent} still_failed={still_failed}")
    return 0 if still_failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
