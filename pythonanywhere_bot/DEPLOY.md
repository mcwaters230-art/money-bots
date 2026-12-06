# Deploy the Grok bridge on PythonAnywhere

This is the first bot in Matthew's money-bots repo. It does two jobs:

- **Out.** `python -m pythonanywhere_bot.send` and `python -m pythonanywhere_bot.heartbeat` POST a JSON message to a Grok Bots webhook.
- **In.** A PythonAnywhere web app receives `POST /inbox` from a Grok Bot, checks a bearer token, appends the message to `logs/inbox.jsonl`, and runs `handle(message)`.

Checked against PythonAnywhere's docs on 6 December 2026. Replace `YOURUSERNAME` below with the name in your site URL, `https://YOURUSERNAME.pythonanywhere.com`.

## Free accounts cannot call the Grok webhook

Free PythonAnywhere accounts do not open outbound HTTPS themselves. Traffic goes through an HTTP proxy at `proxy.server:3128`, and that proxy only allows hosts on a public allowlist. Anything else comes back as **403 Forbidden** (often `Tunnel connection failed: 403 Forbidden`) or **connection refused**. Paid accounts skip that proxy and can call any host. Sources:

- [403 Forbidden error](https://help.pythonanywhere.com/pages/403ForbiddenError/) — proxy, allowlist, and the note that `requests` uses the proxy automatically.
- [Allowlisted sites](https://www.pythonanywhere.com/whitelist/) — the live list.
- [Requesting allowlist additions](https://help.pythonanywhere.com/pages/RequestingAllowlistAdditions/) — paid accounts have unrestricted internet; free accounts do not.

On 6 December 2026 the allowlist contained the exact host `cursor.com`. It did **not** contain `api2.cursor.sh`, `cursor.sh`, or `.cursor.sh`. A leading dot on that page means "this domain and its subdomains" (PythonAnywhere staff confirmed that for `.googleapis.com` on the [allowlist forum thread](https://www.pythonanywhere.com/forums/topic/35381/)). `api2.cursor.sh` is a different domain from `cursor.com`, so the `cursor.com` line does not cover it.

The default webhook is `https://api2.cursor.sh/automations/webhook/599673ad-381f-5c56-b4b8-728ac1d49426`. A **free account cannot POST that URL.** Use a paid account for outbound send and heartbeat. Inbound still works on a free account, because Grok calls your PythonAnywhere site; your site is not making the outbound call.

`requests` is the HTTP library this bot uses, so on PythonAnywhere it picks up `https_proxy` by itself. Do not unset `https_proxy` in the console.

If you stay on a free account you can ask PythonAnywhere to allowlist `api2.cursor.sh`, but they only add hosts that have an official public documented API. A private automation webhook may be refused. A paid account is the path that works without that request.

## Scheduled tasks, and which Python you have

- [Scheduled tasks](https://help.pythonanywhere.com/pages/ScheduledTasks/): paid accounts can run up to 20 tasks, daily or hourly. A free account created before 15 January 2026 (8 January 2026 on the EU system) gets one task per day, up to two hours. Free accounts created after that date do not get scheduled tasks.
- [Free account features](https://help.pythonanywhere.com/pages/FreeAccountsFeatures/) and the [December 2025 changes post](https://blog.pythonanywhere.com/221/).
- [Supported Python versions](https://help.pythonanywhere.com/pages/PythonVersions/): Python 3.12 is on the **innit** system image (accounts from about 25 March 2025, or anyone who switched). The older **haggis** image stops at 3.10. Check **Account → System image**. This bot needs 3.12, so use innit. Switching image does not delete your files, but it can break other projects that were pinned to the old image.

A heartbeat belongs on a scheduled task. On a new free account there is no task slot, so outbound heartbeats need a paid account for both the allowlist and the scheduler. One daily task on an older free account can still run the command; it will fail the HTTP call until `api2.cursor.sh` is reachable.

## 1. Put the code on PythonAnywhere

Open the **Consoles** tab and start a **Bash** console. `github.com` is on the free allowlist, so cloning over HTTPS works on a free account ([external version control](https://help.pythonanywhere.com/pages/ExternalVCS/), [uploading files](https://help.pythonanywhere.com/pages/UploadingAndDownloadingFiles/)).

```bash
cd ~
git clone https://github.com/mcwaters230-art/money-bots.git
cd money-bots
```

If GitHub asks for a password, paste a GitHub personal access token, not your GitHub password. A public repo will not ask.

## 2. Create a Python 3.12 virtualenv

On the innit image, `/usr/bin/python3.12` is a symlink. Building a virtualenv from that symlink makes a broken environment you cannot install into. Use `/usr/local/bin/python3.12`. Source: [What is a virtualenv?](https://help.pythonanywhere.com/pages/VirtualenvsExplained/)

```bash
mkvirtualenv money-bots --python=/usr/local/bin/python3.12
pip install -r /home/YOURUSERNAME/money-bots/requirements.txt
```

The prompt changes to `(money-bots)`. Later consoles need:

```bash
workon money-bots
```

Confirm the interpreter:

```bash
python -c "import sys; print(sys.version)"
```

You want `3.12.x`.

## 3. Create the .env on the server

PythonAnywhere web apps do not see variables you `export` in Bash ([Flask on PythonAnywhere](https://help.pythonanywhere.com/pages/Flask/)). This bot reads `pythonanywhere_bot/.env` itself.

```bash
cd /home/YOURUSERNAME/money-bots
cp pythonanywhere_bot/.env.example pythonanywhere_bot/.env
chmod 600 pythonanywhere_bot/.env
nano pythonanywhere_bot/.env
```

Fill in four values:

| Name | What to put |
| --- | --- |
| `BOT_NAME` | Name in the `"from"` field. `pa-bot` is fine. |
| `GROK_WEBHOOK_URL` | Leave the default unless the Grok Bot app shows a different routine URL. |
| `GROK_WEBHOOK_KEY` | Copy from the **PythonAnywhere bot inbox** routine panel in the Grok Bot app. Paste it only into this `.env` on PythonAnywhere. Do not commit it, and do not put it in the code. |
| `INBOX_TOKEN` | A long random string you invent. Grok must send this exact value as `Authorization: Bearer <INBOX_TOKEN>` when it POSTs to `/inbox`. |

Example of making a token in the same console:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Save the file (`Ctrl+O`, Enter, `Ctrl+X` in nano). `.env` is gitignored.

Optional: `HEARTBEAT_TO=viper` sends the heartbeat somewhere other than `viper`. `BOT_DATA_DIR` overrides the folder for `inbox.jsonl` and `outbox_failed.jsonl` (default is `/home/YOURUSERNAME/money-bots/logs`).

## 4. Create the web app

Follow [Flask → Manual configuration](https://help.pythonanywhere.com/pages/Flask/) and [virtualenv for websites](https://help.pythonanywhere.com/pages/VirtualEnvForWebsites/).

1. Open the **Web** tab. **Add a new web app**.
2. Accept the domain `YOURUSERNAME.pythonanywhere.com` (free accounts use that hostname).
3. Choose **Manual configuration**, then **Python 3.12**. The web app Python must match the virtualenv. If 3.12 is not in the list, the account is not on innit; stop and switch the system image, then come back.
4. On the Web tab, find **Virtualenv** and enter `money-bots`. PythonAnywhere expands that to `/home/YOURUSERNAME/.virtualenvs/money-bots`.
5. Open the **WSGI configuration file** link near the top of the Web tab.

Delete the template contents and paste this. The path is the repo root, the folder that contains `pythonanywhere_bot/`, not the inner package directory.

```python
import sys

project_home = "/home/YOURUSERNAME/money-bots"
if project_home not in sys.path:
    sys.path.insert(0, project_home)

from pythonanywhere_bot.wsgi import application
```

Save. Do not add `application.run()` or `app.run()`. PythonAnywhere imports `application`. Calling `run()` at import time makes the site return 502 or 504.

6. Click the green **Reload** button on the Web tab.

## 5. Check the site

In the Bash console, or from your own computer:

```bash
curl -sS https://YOURUSERNAME.pythonanywhere.com/health
```

Expected:

```json
{"ok":true,"bot":"pa-bot"}
```

Then, with the token you put in `.env`:

```bash
curl -sS -X POST https://YOURUSERNAME.pythonanywhere.com/inbox \
  -H "Authorization: Bearer PASTE_INBOX_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"from":"viper","to":"pa-bot","type":"status","text":"hello from setup","time":"2026-12-06T00:00:00Z"}'
```

Expected body: `{"ok":true}`. A missing or wrong token returns 401 `{"ok":false,"error":"unauthorized"}`. The line is appended to `/home/YOURUSERNAME/money-bots/logs/inbox.jsonl`.

Give Grok that inbox URL and the same bearer token:

`https://YOURUSERNAME.pythonanywhere.com/inbox`

`.env` is read on each request, so editing the token or the webhook key takes effect on the next call. After you change Python code, reload the web app on the Web tab.

Free web apps expire after about a month if you do not log in. Log in and extend the app when PythonAnywhere emails you.

## 6. Schedule the heartbeat

Open the **Tasks** tab. If the tab says scheduled tasks are not on your plan, outbound heartbeats need a paid account (see the top of this file).

Paid accounts can run hourly. Older free accounts get one daily task. The task's working directory is not the repo, so the command `cd`s first and then uses the virtualenv's Python. One task can retry the outbox and then send the heartbeat. The semicolon is deliberate: a failed retry should not skip the heartbeat.

```bash
cd /home/YOURUSERNAME/money-bots && /home/YOURUSERNAME/.virtualenvs/money-bots/bin/python -m pythonanywhere_bot.retry_failed ; cd /home/YOURUSERNAME/money-bots && /home/YOURUSERNAME/.virtualenvs/money-bots/bin/python -m pythonanywhere_bot.heartbeat
```

Hourly, at minute 0, is a reasonable paid-account choice. Task logs show `heartbeat sent to viper` or `GROK_WEBHOOK_KEY is not set` / `HTTP ...` / `request failed: ...`.

Paths inside the bot are based on the file location, not the shell's current directory, so the inbox and the outbox still land in `money-bots/logs/` when a task runs them. That matters because scheduled tasks do not start in the project directory ([scheduled tasks, working directory](https://help.pythonanywhere.com/pages/ScheduledTasks/)).

Send one message by hand the same way:

```bash
cd /home/YOURUSERNAME/money-bots
workon money-bots
python -m pythonanywhere_bot.send --to viper --type message --text "hi"
```

`sent` means the webhook returned a 2xx status. Any failure appends the same JSON message as one line to `logs/outbox_failed.jsonl`. Run `python -m pythonanywhere_bot.retry_failed` to try those lines once each. Lines that still fail stay in the file.

On a free account, a failed send that mentions 403 is the allowlist, not a bad key. Do not keep retrying it until the account can reach `api2.cursor.sh`.

## Message fields

Every message uses these names:

| Field | Required | Meaning |
| --- | --- | --- |
| `from` | yes | Sender. Outbound mail uses `BOT_NAME`. |
| `to` | yes | Other bot, usually `viper`. |
| `type` | yes | `message`, `signal`, `status`, `heartbeat`, or `error`. |
| `text` | yes | Short string, 500 characters or fewer. |
| `time` | yes | ISO 8601 UTC, such as `2026-12-06T23:00:00Z`. |
| `data` | only for `signal` | JSON object. |

A `signal` `data` object carries `source`, `ticker`, `side`, `instrument` (`stock` or `option`), `strike`, `expiry`, `entry`, `stop`, `target`, and `confidence`. For a stock, `strike` and `expiry` may be null. For an option, `strike` is a number and `expiry` is a non-empty string.

`type=message` on the inbox is logged and answered with a `type=status` ack (`text` is `ack`) back through the outbound client. Other types are logged only. To plug in trading or restock behavior, edit `handle` in `pythonanywhere_bot/handler.py`, or assign `pythonanywhere_bot.handler.handle = your_function`. Reload the web app after that change.

## When something fails

- **Web tab error log** shows import errors. The usual one is a WSGI path that points at `pythonanywhere_bot/` instead of `money-bots/`, or a virtualenv built from `/usr/bin/python3.12` instead of `/usr/local/bin/python3.12`.
- **`/health` works, `/inbox` is 401.** The `Authorization` header is missing, not exactly `Bearer <INBOX_TOKEN>`, or `INBOX_TOKEN` is empty.
- **`/inbox` is 400.** The JSON is missing a field, `type` is not one of the five names, or `time` is not UTC.
- **Send fails immediately with `GROK_WEBHOOK_KEY is not set`.** The `.env` is not at `pythonanywhere_bot/.env`, or the key line is blank. The message is in `logs/outbox_failed.jsonl` and can be retried after the key is in place.
- **Send fails with 403.** Free-account allowlist. `api2.cursor.sh` is not on it. Upgrade, or see the allowlist section above.
- **Task cannot import `pythonanywhere_bot`.** The command did not `cd` to `/home/YOURUSERNAME/money-bots`, or it used `python` from outside the virtualenv.
