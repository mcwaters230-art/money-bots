# Deploy the Grok bridge on PythonAnywhere

Matthew's account is on the **free** plan. Free accounts cannot POST to `api2.cursor.sh`, so this bridge does not try. Outbound messages are stored in `logs/outbox.sqlite`. Viper's Linux box pulls them. That is `OUTBOUND_MODE=outbox`, which is the default.

Checked against PythonAnywhere's docs on 6 December 2026. Replace `YOURUSERNAME` below with the name in your site URL, `https://YOURUSERNAME.pythonanywhere.com`.

## 1. Put the code on PythonAnywhere

Open the **Consoles** tab and start a **Bash** console. `github.com` is on the free allowlist, so cloning over HTTPS works ([external version control](https://help.pythonanywhere.com/pages/ExternalVCS/), [uploading files](https://help.pythonanywhere.com/pages/UploadingAndDownloadingFiles/)).

```bash
cd ~
git clone https://github.com/mcwaters230-art/money-bots.git
cd money-bots
```

If GitHub asks for a password, paste a GitHub personal access token, not your GitHub password.

## 2. Create a Python 3.12 virtualenv

Python 3.12 is on the **innit** system image. The older **haggis** image stops at 3.10. Check **Account → System image**. If you are on haggis, switch to innit before continuing. Switching does not delete files, but it can break other projects pinned to the old image. Source: [supported Python versions](https://help.pythonanywhere.com/pages/PythonVersions/).

On innit, `/usr/bin/python3.12` is a symlink. A virtualenv built from that symlink cannot install packages. Use `/usr/local/bin/python3.12`. Source: [What is a virtualenv?](https://help.pythonanywhere.com/pages/VirtualenvsExplained/)

```bash
mkvirtualenv money-bots --python=/usr/local/bin/python3.12
pip install -r /home/YOURUSERNAME/money-bots/requirements.txt
python -c "import sys; print(sys.version)"
```

You want `3.12.x`. The prompt shows `(money-bots)`. Later consoles need `workon money-bots`.

## 3. Create the .env

PythonAnywhere web apps do not see variables you `export` in Bash ([Flask on PythonAnywhere](https://help.pythonanywhere.com/pages/Flask/)). This bot reads `pythonanywhere_bot/.env` on each request.

```bash
cd /home/YOURUSERNAME/money-bots
cp pythonanywhere_bot/.env.example pythonanywhere_bot/.env
chmod 600 pythonanywhere_bot/.env
```

Generate two different tokens. Run this twice and use one result for each token:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Open the file (`nano pythonanywhere_bot/.env`) and set these four. Leave `GROK_WEBHOOK_KEY` blank.

| Name | What to put |
| --- | --- |
| `BOT_NAME` | Name in the `"from"` field. `pa-bot` is fine. |
| `INBOX_TOKEN` | First random token. Grok sends it as `Authorization: Bearer ...` on `POST /inbox`. |
| `OUTBOX_TOKEN` | Second random token. Viper sends it on `GET /outbox` and `POST /outbox/ack`. Do not reuse `INBOX_TOKEN`. |
| `OUTBOUND_MODE` | `outbox` |

Save (`Ctrl+O`, Enter, `Ctrl+X`). `.env` is gitignored. Do not commit it.

The queue file is `/home/YOURUSERNAME/money-bots/logs/outbox.sqlite`. Several web workers can write it at once; the bot uses SQLite transactions so they wait for each other. Do not delete that file while Viper still needs the messages in it.

## 4. Create the web app

Follow [Flask → Manual configuration](https://help.pythonanywhere.com/pages/Flask/) and [virtualenv for websites](https://help.pythonanywhere.com/pages/VirtualEnvForWebsites/).

1. Open the **Web** tab. **Add a new web app**.
2. Accept `YOURUSERNAME.pythonanywhere.com`.
3. Choose **Manual configuration**, then **Python 3.12**. If 3.12 is not listed, the account is not on innit.
4. In **Virtualenv**, enter `money-bots`. PythonAnywhere expands that to `/home/YOURUSERNAME/.virtualenvs/money-bots`.
5. Open the **WSGI configuration file**. Delete the template and paste this. The path is the repo root, the folder that contains `pythonanywhere_bot/`.

```python
import sys

project_home = "/home/YOURUSERNAME/money-bots"
if project_home not in sys.path:
    sys.path.insert(0, project_home)

from pythonanywhere_bot.wsgi import application
```

Do not add `application.run()` or `app.run()`. Calling `run()` at import time makes the site return 502 or 504.

6. Click the green **Reload** button.

## 5. Check the site, then queue a message

```bash
curl -sS https://YOURUSERNAME.pythonanywhere.com/health
```

Expected: `{"ok":true,"bot":"pa-bot"}`.

```bash
curl -sS -X POST https://YOURUSERNAME.pythonanywhere.com/inbox \
  -H "Authorization: Bearer PASTE_INBOX_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"from":"viper","to":"pa-bot","type":"status","text":"hello from setup","time":"2026-12-06T00:00:00Z"}'
```

Expected: `{"ok":true}`. A missing or wrong token returns 401 `{"ok":false,"error":"unauthorized"}`. The line is appended to `logs/inbox.jsonl`.

Give Grok this URL and `INBOX_TOKEN`:

`https://YOURUSERNAME.pythonanywhere.com/inbox`

A `type=message` inbox post is also answered with a status ack. In outbox mode that ack is queued for Viper, not posted to the webhook.

Queue an outbound message from a Bash console. This does not open a connection to the webhook:

```bash
cd /home/YOURUSERNAME/money-bots
workon money-bots
python -m pythonanywhere_bot.send --to viper --type message --text "hi"
```

Expected stdout: `queued`.

Viper (or you, as a check) reads the queue with the outbox token:

```bash
curl -sS -H "Authorization: Bearer PASTE_OUTBOX_TOKEN" \
  https://YOURUSERNAME.pythonanywhere.com/outbox
```

Pending messages come back oldest first, each with a stable `id`. `?limit=50` is the default. Ack the ids you have taken:

```bash
curl -sS -X POST https://YOURUSERNAME.pythonanywhere.com/outbox/ack \
  -H "Authorization: Bearer PASTE_OUTBOX_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"ids":[1]}'
```

Expected: `{"ok":true}`. A second ack of the same id, or of an id that was never issued, is also `{"ok":true}`. The next `GET /outbox` no longer includes delivered ids.

`.env` is read on each request. After you change Python code, reload the web app. Free web apps expire after about a month if you do not log in. Log in when PythonAnywhere emails you.

## 6. Heartbeat is manual

Free accounts created after 15 January 2026 (8 January 2026 on the EU system) do not get scheduled tasks. Paid accounts, and older free accounts, do. Sources: [scheduled tasks](https://help.pythonanywhere.com/pages/ScheduledTasks/), [free account features](https://help.pythonanywhere.com/pages/FreeAccountsFeatures/).

There is nothing to add on the **Tasks** tab for a new free account. When you want a heartbeat, open a Bash console and run:

```bash
cd /home/YOURUSERNAME/money-bots
workon money-bots
python -m pythonanywhere_bot.heartbeat
```

Expected: `heartbeat queued to viper`. Viper receives it on the next poll. The command does not need outbound internet.

## 7. Poll from Viper's Linux box

Run this on Viper's machine, not on PythonAnywhere. The script uses the Python standard library only. From a checkout of this repo:

```bash
cd /path/to/money-bots
export BRIDGE_URL=https://YOURUSERNAME.pythonanywhere.com
export OUTBOX_TOKEN=the-same-value-as-on-pythonanywhere
python3 -m pythonanywhere_bot.poll_outbox
```

Each pending message is one JSON line on stdout. The script then POSTs `/outbox/ack` for the ids it printed. If the outbox is empty, the process exits 0 and prints nothing. If the site or the token is wrong, it exits non-zero and writes one short line to stderr, such as `GET /outbox failed: HTTP 401`.

Up to 50 messages come back per poll. Run it again to take the rest. If the process is killed after it prints a line and before the ack, the next run prints that message again.

A cron entry on Viper can append the lines to a file. Keep the token out of the repo:

```bash
* * * * * cd /path/to/money-bots && . ./.poll-env && python3 -m pythonanywhere_bot.poll_outbox >> /path/to/from-pa.jsonl
```

`.poll-env` is a mode-600 file containing `BRIDGE_URL=...` and `OUTBOX_TOKEN=...`.

## Why the free plan cannot call the webhook

Free accounts send outbound HTTP(S) through the proxy `proxy.server:3128`, and only to hosts on a public allowlist. Anything else is **403 Forbidden** (often `Tunnel connection failed: 403 Forbidden`). Paid accounts skip that proxy. Sources:

- [403 Forbidden error](https://help.pythonanywhere.com/pages/403ForbiddenError/)
- [Allowlisted sites](https://www.pythonanywhere.com/whitelist/)
- [Requesting allowlist additions](https://help.pythonanywhere.com/pages/RequestingAllowlistAdditions/)

On 6 December 2026 the allowlist contained the exact host `cursor.com`. It did not contain `api2.cursor.sh`, `cursor.sh`, or `.cursor.sh`. A leading dot means the domain and its subdomains (staff confirmation for `.googleapis.com`: [forum thread](https://www.pythonanywhere.com/forums/topic/35381/)). `api2.cursor.sh` is a different domain, so the default webhook `https://api2.cursor.sh/automations/webhook/599673ad-381f-5c56-b4b8-728ac1d49426` is blocked. `requests` would use the proxy automatically, and the proxy would refuse it. The outbox path does not make that call.

Inbound still works, because Grok calls your PythonAnywhere site.

## Optional: webhook mode on a paid account

Set `OUTBOUND_MODE=webhook` and put `GROK_WEBHOOK_KEY` in the `.env`. Copy that key from the **PythonAnywhere bot inbox** routine panel in the Grok Bot app. Paste it only into the `.env` on PythonAnywhere.

`python -m pythonanywhere_bot.send` then POSTs once, with an 8 second timeout. It prints `sent` when the webhook returns a 2xx status. A failure appends the message to `logs/outbox_failed.jsonl`. `python -m pythonanywhere_bot.retry_failed` tries those lines once each.

A paid account can schedule that hourly. The task's working directory is not the repo, so the command changes directory first ([scheduled tasks](https://help.pythonanywhere.com/pages/ScheduledTasks/)):

```bash
cd /home/YOURUSERNAME/money-bots && /home/YOURUSERNAME/.virtualenvs/money-bots/bin/python -m pythonanywhere_bot.retry_failed ; cd /home/YOURUSERNAME/money-bots && /home/YOURUSERNAME/.virtualenvs/money-bots/bin/python -m pythonanywhere_bot.heartbeat
```

## Message fields

| Field | Required | Meaning |
| --- | --- | --- |
| `from` | yes | Sender. Outbound mail uses `BOT_NAME`. |
| `to` | yes | Other bot, usually `viper`. |
| `type` | yes | `message`, `signal`, `status`, `heartbeat`, or `error`. |
| `text` | yes | Short string, 500 characters or fewer. |
| `time` | yes | ISO 8601 UTC, such as `2026-12-06T23:00:00Z`. |
| `data` | only for `signal` | JSON object. |

A `signal` `data` object carries `source`, `ticker`, `side`, `instrument` (`stock` or `option`), `strike`, `expiry`, `entry`, `stop`, `target`, and `confidence`. For a stock, `strike` and `expiry` may be null. For an option, `strike` is a number and `expiry` is a non-empty string.

`GET /outbox` wraps each of those objects:

```json
{"ok":true,"messages":[{"id":1,"message":{"from":"pa-bot","to":"viper","type":"message","text":"hi","time":"2026-12-06T23:00:00Z"}}]}
```

To plug in trading or restock behavior, edit `handle` in `pythonanywhere_bot/handler.py`, or assign `pythonanywhere_bot.handler.handle = your_function`. Reload the web app after that change.

## When something fails

- **Web tab error log** shows import errors. The usual one is a WSGI path that points at `pythonanywhere_bot/` instead of `money-bots/`, or a virtualenv built from `/usr/bin/python3.12`.
- **`/health` works, `/inbox` is 401.** The header is missing, is not `Bearer <INBOX_TOKEN>`, or `INBOX_TOKEN` is empty. `OUTBOX_TOKEN` does not work on `/inbox`.
- **`/outbox` is 401.** Use `OUTBOX_TOKEN`, not `INBOX_TOKEN`.
- **`/inbox` is 400.** The JSON is missing a field, `type` is not one of the five names, or `time` is not UTC.
- **`send` prints `queued` but Viper sees nothing.** `OUTBOX_TOKEN` on Viper does not match the `.env`, or `BRIDGE_URL` has a path stuck on the end. It should be only `https://YOURUSERNAME.pythonanywhere.com`.
- **`send` prints `GROK_WEBHOOK_KEY is not set`.** `OUTBOUND_MODE` is `webhook`. On the free plan set it back to `outbox`.
- **`send` fails with 403.** That is webhook mode hitting the free-account allowlist. Use `outbox`.
