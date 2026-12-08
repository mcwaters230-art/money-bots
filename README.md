# money-bots

Matthew's money bots: trading bots and restock bots.

This repo is where those bots live. The first piece is `pythonanywhere_bot/`, a small Python 3.12 bridge that runs on [PythonAnywhere](https://www.pythonanywhere.com/) and talks both ways with Grok Bots.

Matthew's PythonAnywhere account is on the free plan. Free accounts cannot reach `api2.cursor.sh`, so the bridge does not POST the Grok webhook. `OUTBOUND_MODE` defaults to `outbox`: `send`, `heartbeat`, and inbox acks are validated and stored in `logs/outbox.sqlite`. Viper's Linux box pulls them.

- **Out** — `python -m pythonanywhere_bot.send` queues a message. On Viper, `python -m pythonanywhere_bot.poll_outbox` prints each pending message as one JSON line and acks it.
- **In** — a Grok Bot posts a JSON message to `POST /inbox`.

`OUTBOUND_MODE=webhook` is the paid-account path that POSTs straight to the webhook. Setup for the free plan is in [pythonanywhere_bot/DEPLOY.md](pythonanywhere_bot/DEPLOY.md).

```bash
python -m pythonanywhere_bot.send --to viper --type message --text "hi"
python -m pythonanywhere_bot.heartbeat
```

On Viper's machine, not on PythonAnywhere:

```bash
BRIDGE_URL=https://YOURUSERNAME.pythonanywhere.com OUTBOX_TOKEN=... \
  python -m pythonanywhere_bot.poll_outbox
```

## Swing bot

`swing_bot/` trades a long-only US equity book on Webull. It runs on the Linux box from the repo root.

The hard limits in `swing_bot/config.yaml` are clamped in code. A higher number in that file does not raise the cap. `live_trading` stays false until you set it to true. An empty `approved_signal_sources` list validates signals and does not send orders. The SMA block is marked `DEFAULTS PENDING OWNER CONFIRMATION`. A built-in entry buys when price is above the 50-day average and within 1 percent of the 20-day average, once per ticker each day. It trades only after you add its source, `swing_sma`, to `approved_signal_sources`.

```bash
pip install -r swing_bot/requirements.txt
export WEBULL_APP_KEY=...
export WEBULL_APP_SECRET=...
python -m swing_bot check
python -m swing_bot once
python -m swing_bot run
python -m swing_bot premarket --dry-run
```

`sell_only_tickers` may be sold from the broker's average cost. The bot does not buy them. `goal` is a progress line on the end-of-day summary. It does not change an order.

`check` reads the account list and balance, prints one non-secret line, and exits non-zero with Webull's error text when the call fails. `once` runs one cycle. `run` stays up. At 09:00 ET it logs the pre-market gap and reads the inbox. From 09:30 to the cash close it trades. Then it sleeps until the next trading day's 09:00. Weekends and holidays sleep through. The holiday table covers 2026 through 2028. After that the session stays closed until the table is extended.

Drop a signal JSON file in `signals/inbox/`. The bot moves it to `signals/processed/` or `signals/rejected/` and appends the reason to `logs/swing_bot.log`. Orders go to `logs/orders.jsonl`. Filled trades and the end-of-day line go to `logs/notify_outbox.jsonl`.

Tests use a fake broker:

```bash
pip install -r requirements-dev.txt
pytest
```
