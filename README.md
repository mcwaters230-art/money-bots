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

The hard limits in `swing_bot/config.yaml` are clamped in code. A higher number in that file does not raise the cap. `live_trading` stays false until you set it to true. An empty `approved_signal_sources` list validates signals and does not send orders.

The shipped book is SPY. Webull's bar API (SDK 3.1.2) has 1-minute and 5-minute bars and no 3-minute timespan, so the bot requests regular-session 1-minute bars and builds candles aligned to 09:30 ET (09:30–09:33, 09:33–09:36, and so on). A candle that has not closed is ignored. It buys a fractional share when the 9-period EMA of those closes crosses above the session VWAP, and it sells on a 6 percent gain or when the 9 EMA is back below that VWAP, including a gap. `stop_loss_pct` and `max_hold_days` are left unset. The $50 daily-loss halt still cancels new buys. `max_trades_per_day` is 2: after two entry orders on an ET trading day, the bot places no more entries that day. Exits still go out. The strategy trades only after you add its source, `ema_vwap`, to `approved_signal_sources`.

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

`check` reads the account list and balance, prints one non-secret line, and exits non-zero with Webull's error text when the call fails. `once` runs one cycle. `run` stays up. At 09:00 ET it logs the pre-market gap and reads the inbox. From 09:30 to the cash close it wakes about 8 seconds after each 3-minute bar close. Sleeps are at most 60 seconds, so a paused host still catches the next bar. Each cycle appends the latest completed close, `ema9`, `vwap`, and signal to `logs/swing_bot.log`. At the close it writes the end-of-day summary, including one goal line, then sleeps until the next trading day's 09:00. Weekends and holidays sleep through. The holiday table covers 2026 through 2028. After that the session stays closed until the table is extended.

Drop a signal JSON file in `signals/inbox/`. The bot moves it to `signals/processed/` or `signals/rejected/` and appends the reason to `logs/swing_bot.log`. Orders go to `logs/orders.jsonl`. Filled trades and the end-of-day line go to `logs/notify_outbox.jsonl`.

## Trading assistant

`assistant/` is a read-only research and alerts process. It does not place, change, or cancel orders, and it does not move money. It reuses the Webull OpenAPI client setup from the swing bot, through `swing_bot/webull_client.py`, and never imports `swing_bot.broker`.

```bash
pip install -r swing_bot/requirements.txt
export WEBULL_APP_KEY=...
export WEBULL_APP_SECRET=...
python -m assistant run
python -m assistant.journal
python -m assistant.plan --ticker SPY --side buy --entry 500 --stop 495 --target 510 --dollars 50 --time-limit 1d --reason "ema cross"
```

`WEBULL_APP_KEY` and `WEBULL_APP_SECRET` come from the environment only. Token files stay in the SDK `conf/` directory, and SDK token logging stays off. `python -m assistant.journal` needs no credentials. The planner reads positions and news when credentials are set, and it only prints a checklist.

Messages go to `logs/notify_outbox.jsonl` as one JSON line `{"text": "..."}`. The host relay forwards each new line. The process logs to `logs/assistant.log` and remembers what it already sent in `logs/assistant_state.json`. Sleeps are at most 60 seconds, so a paused host can catch up. A morning note is skipped if the host wakes at or after 09:30 ET. The same note, journal, or Sunday calendar is not sent twice.

On trading days at 09:00 ET it posts SPY, QQQ, and IWM pre-market last versus the prior close, the prior-day high and low, and that day's major US economic events. From 09:30 to the cash close it polls snapshots about every 60 seconds for alerts in `assistant/alerts.yaml`. Each alert fires at most once per day. After the last trading day's 16:15 ET it posts the week's journal from `logs/orders.jsonl`. On Sunday at 18:00 ET it posts the coming week's major US releases and earnings dates for allowed tickers, current positions, and alert tickers. ETFs are skipped for earnings.

Economic events come first from `assistant/data/econ-calendar-2027.csv`, then from the public ForexFactory weekly JSON feed (`https://nfs.faireconomy.media/ff_calendar_thisweek.json`) for anything that file does not already list. Same-day matching releases are kept once. If the CSV is missing, or the date is outside 2027, the ForexFactory feed is used alone. Earnings come from Webull's earnings calendar, with Nasdaq's public earnings calendar as a fallback. If a source fails, the note still goes out and names what is missing.

Edit `assistant/alerts.yaml` to add alerts. The file reloads when it changes. The default list is empty. Example rows are in the file comments.

Tests use a fake broker:

```bash
pip install -r requirements-dev.txt
pytest
```
