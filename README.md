# money-bots

Matthew's money bots: trading bots and restock bots.

This repo is where those bots live. The first piece is `pythonanywhere_bot/`, a small Python 3.12 bridge that runs on [PythonAnywhere](https://www.pythonanywhere.com/) and talks both ways with Grok Bots:

- **Out** — the bridge posts a JSON message to a Grok Bot webhook.
- **In** — a Grok Bot posts a JSON message to the bridge's `/inbox` web app.

Free PythonAnywhere accounts cannot POST the Grok webhook: `api2.cursor.sh` is not on the free-account outbound allowlist. The deploy guide has the source links and the setup that avoids that.

Setup is in [pythonanywhere_bot/DEPLOY.md](pythonanywhere_bot/DEPLOY.md).

From a checkout, with dependencies installed:

```bash
python -m pythonanywhere_bot.send --to viper --type message --text "hi"
python -m pythonanywhere_bot.heartbeat
python -m pythonanywhere_bot.retry_failed
```
