from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone

from assistant.paths import repo_paths
from assistant.run import run_forever
from swing_bot.webull_client import MarketDataError, ReadOnlyWebull, redact

USAGE = """\
assistant commands:

  python -m assistant run
  python -m assistant.journal
  python -m assistant.plan --ticker SPY --side buy --entry X --stop Y --target Z --dollars D --time-limit ... --reason "..."

run stays up. It posts a morning note, price alerts, a Friday journal, and a Sunday calendar.
Credentials are WEBULL_APP_KEY and WEBULL_APP_SECRET. This process does not place orders.
"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        sys.stdout.write(USAGE)
        return 0 if args else 2
    if args[0] == "run":
        return cmd_run()
    sys.stderr.write(USAGE)
    return 2


def cmd_run() -> int:
    pair = _credentials()
    if pair is None:
        return 1
    try:
        market = ReadOnlyWebull(*pair)
    except Exception as exc:
        sys.stderr.write(redact(str(exc), pair) + "\n")
        return 1
    try:
        run_forever(
            repo_paths(),
            market,
            clock=lambda: datetime.now(timezone.utc),
            sleep=time.sleep,
        )
    except MarketDataError as exc:
        sys.stderr.write(redact(str(exc), pair) + "\n")
        return 1
    return 0


def _credentials() -> tuple[str, str] | None:
    key = os.environ.get("WEBULL_APP_KEY", "").strip()
    secret = os.environ.get("WEBULL_APP_SECRET", "").strip()
    if not key or not secret:
        sys.stderr.write("WEBULL_APP_KEY and WEBULL_APP_SECRET are required\n")
        return None
    return key, secret


if __name__ == "__main__":
    raise SystemExit(main())
