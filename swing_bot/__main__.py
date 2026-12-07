from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone

from swing_bot.broker import BrokerError, WebullBroker, balance_summary, redact
from swing_bot.calendar import next_delay_seconds
from swing_bot.config import load_config, repo_paths
from swing_bot.cycle import run_cycle

USAGE = """\
swing_bot commands:

  python -m swing_bot run
  python -m swing_bot once
  python -m swing_bot check

run loops on the strategy interval during the NYSE session.
once runs a single cycle. check reads the account list and balance.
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
    while True:
        now = datetime.now(timezone.utc)
        try:
            run_cycle(config, broker, paths, now)
        except BrokerError as exc:
            sys.stderr.write(redact(str(exc), pair) + "\n")
            if not loop:
                return 1
        if not loop:
            return 0
        time.sleep(next_delay_seconds(now, config.strategy.check_interval_minutes))


def _credentials() -> tuple[str, str] | None:
    key = os.environ.get("WEBULL_APP_KEY", "").strip()
    secret = os.environ.get("WEBULL_APP_SECRET", "").strip()
    if not key or not secret:
        sys.stderr.write("WEBULL_APP_KEY and WEBULL_APP_SECRET are required\n")
        return None
    return key, secret


if __name__ == "__main__":
    raise SystemExit(main())
