"""Usage note for ``python -m pythonanywhere_bot``."""

from __future__ import annotations

import sys

USAGE = """\
pythonanywhere_bot commands:

  python -m pythonanywhere_bot.send --to viper --type message --text "hi"
  python -m pythonanywhere_bot.heartbeat
  python -m pythonanywhere_bot.retry_failed
  python -m pythonanywhere_bot.poll_outbox

poll_outbox runs on Viper's Linux box. It needs BRIDGE_URL and OUTBOX_TOKEN.
The web app is pythonanywhere_bot.wsgi:application.
See pythonanywhere_bot/DEPLOY.md.
"""


def main() -> int:
    sys.stdout.write(USAGE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
