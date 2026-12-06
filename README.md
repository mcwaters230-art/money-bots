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
