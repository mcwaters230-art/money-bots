from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone

from swing_bot.broker import BrokerError, WebullBroker, balance_summary, redact
from swing_bot.config import load_config, repo_paths
from swing_bot.cycle import run_cycle, run_forever, run_premarket

USAGE = """\
swing_bot commands:

  python -m swing_bot run
  python -m swing_bot once
  python -m swing_bot check
  python -m swing_bot premarket --dry-run

run stays up. It wakes at 09:00 ET, trades from 09:30 to the cash close,
then sleeps until the next trading day's 09:00.
once runs a single cycle. check reads the account list and balance.
premarket --dry-run logs the pre-market gap and reads the inbox, and does not place orders.
Credentials are WEBULL_APP_KEY and WEBULL_APP_SECRET.
"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.stderr.write(USAGE)
        return 2
    if args[0] in {"-h", "--help"}:
        sys.stdout.write(USAGE)
        return 0
    if args[0] == "check":
        return cmd_check()
    if args[0] == "once":
        return cmd_cycle(loop=False)
    if args[0] == "run":
        return cmd_cycle(loop=True)
    if args[0] == "premarket":
        return cmd_premarket()
    sys.stderr.write(USAGE)
    return 2


def cmd_check() -> int:
    pair = _credentials()
    if pair is None:
        return 1
    try:
        broker = WebullBroker(*pair)
        accounts = broker.accounts()
        if not accounts:
            sys.stdout.write("accounts=0\n")
            return 1
        summary = balance_summary(broker.balance(accounts[0].account_id))
    except Exception as exc:
        sys.stderr.write(redact(str(exc), pair) + "\n")
        return 1
    kinds = ",".join(account.account_type or "unknown" for account in accounts)
    sys.stdout.write(f"ok accounts={len(accounts)} type={kinds} {summary}\n")
    return 0


def cmd_cycle(*, loop: bool) -> int:
    try:
        config = load_config()
    except Exception as exc:
        sys.stderr.write(f"config: {exc}\n")
        return 1
    pair = _credentials()
    if pair is None:
        return 1
    try:
        broker = WebullBroker(*pair)
    except Exception as exc:
        sys.stderr.write(redact(str(exc), pair) + "\n")
        return 1
    paths = repo_paths()
    if not loop:
        try:
            run_cycle(config, broker, paths, datetime.now(timezone.utc))
        except BrokerError as exc:
            sys.stderr.write(redact(str(exc), pair) + "\n")
            return 1
        return 0
    run_forever(
        config,
        broker,
        paths,
        clock=lambda: datetime.now(timezone.utc),
        sleep=time.sleep,
    )
    return 0


def cmd_premarket() -> int:
    try:
        config = load_config()
    except Exception as exc:
        sys.stderr.write(f"config: {exc}\n")
        return 1
    pair = _credentials()
    if pair is None:
        return 1
    try:
        broker = WebullBroker(*pair)
        run_premarket(config, broker, repo_paths(), datetime.now(timezone.utc))
    except Exception as exc:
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
