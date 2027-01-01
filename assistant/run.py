from __future__ import annotations

import time
from datetime import datetime, timedelta

from typing import Callable, Protocol

from assistant.alerts import file_stamp, hits, load_alerts
from assistant.econ import events_in_window, fetch_week
from assistant.journal import format_stats, last_trading_day_of_week, load_rows, summarize, week_window
from assistant.logutil import log_event
from assistant.morning import morning_text
from assistant.notify import notify
from assistant.paths import Paths
from assistant.schedule import (
    ALERT_POLL_SECONDS,
    LOOP_SLEEP_SECONDS,
    alerts_due,
    journal_due,
    journal_key,
    morning_due,
    morning_key,
    morning_skip,
    weekly_due,
    weekly_key,
)
from assistant.state import load_state, mark, save_state, seen
from assistant.weekly import sunday_of, weekly_text
from swing_bot.calendar import as_ny
from swing_bot.config import load_config
from swing_bot.webull_client import Snapshot


class RuntimeMarket(Protocol):
    def snapshots(self, symbols: list[str], *, extended: bool = False) -> dict[str, Snapshot]: ...

    def daily_bars(self, symbols: list[str], count: int): ...

    def earnings(self, symbol: str): ...

    def position_symbols(self) -> list[str]: ...


def run_forever(
    paths: Paths,
    market: RuntimeMarket,
    *,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
    econ_fetch: Callable[[], list] | None = None,
    nasdaq=None,
    max_loops: int | None = None,
) -> None:
    loops = 0
    alerts = load_alerts(paths.alerts_path)
    alert_stamp = file_stamp(paths.alerts_path)
    last_alert_poll: datetime | None = None
    cached_events = None
    cached_events_at: datetime | None = None
    while max_loops is None or loops < max_loops:
        loops += 1
        now = clock()
        state = load_state(paths.state_path)
        try:
            cached_events, cached_events_at = _econ_cache(
                now, cached_events, cached_events_at, econ_fetch
            )
            _morning(paths, market, now, state, cached_events)
            _journal(paths, now, state)
            _weekly(paths, market, now, state, cached_events, nasdaq)
            stamp = file_stamp(paths.alerts_path)
            if stamp != alert_stamp:
                alerts = load_alerts(paths.alerts_path)
                alert_stamp = stamp
                log_event(paths.assistant_log, now, {"event": "alerts_reload"})
            if alerts_due(now) and _alert_poll_due(now, last_alert_poll):
                _alerts(paths, market, now, state, alerts)
                last_alert_poll = now
        except Exception as exc:
            log_event(
                paths.assistant_log,
                now,
                {"event": "error", "error": f"{exc.__class__.__name__}: {exc}"},
            )
        save_state(paths.state_path, state)
        if max_loops is not None and loops >= max_loops:
            break
        sleep(LOOP_SLEEP_SECONDS)


def run_once(paths: Paths, market: RuntimeMarket, now: datetime, econ_fetch=None, nasdaq=None) -> None:
    run_forever(
        paths,
        market,
        clock=lambda: now,
        sleep=lambda _seconds: None,
        econ_fetch=econ_fetch,
        nasdaq=nasdaq,
        max_loops=1,
    )


def _morning(paths, market, now, state, events) -> None:
    key = morning_key(now)
    sent = seen(state, "morning", key)
    if morning_skip(now, sent):
        mark(state, "morning", key, "skipped")
        log_event(paths.assistant_log, now, {"event": "morning_skip", "day": key})
        return
    if not morning_due(now, sent):
        return
    missing: list[str] = []
    day = as_ny(now).date()
    text = morning_text(market, now, events_in_window(events, day, day), missing)
    notify(paths.notify_log, text)
    mark(state, "morning", key, "sent")
    log_event(paths.assistant_log, now, {"event": "morning", "text": text})


def _journal(paths, now, state) -> None:
    key = journal_key(now)
    if key is None or not journal_due(now, seen(state, "journal", key)):
        return
    config = load_config(paths.swing_config)
    last = last_trading_day_of_week(as_ny(now).date())
    if last is None:
        return
    start, end = week_window(last)
    stats = summarize(load_rows(paths.orders_log), config, start, end)
    text = format_stats(stats)
    notify(paths.notify_log, text)
    mark(state, "journal", key, "sent")
    log_event(paths.assistant_log, now, {"event": "journal", "text": text})


def _weekly(paths, market, now, state, events, nasdaq=None) -> None:
    key = weekly_key(now)
    if not weekly_due(now, seen(state, "weekly", key)):
        return
    missing: list[str] = []
    symbols = _watchlist(paths, market, missing)
    sunday = sunday_of(as_ny(now).date())
    start, end = sunday + timedelta(days=1), sunday + timedelta(days=5)
    text = weekly_text(
        sunday,
        events_in_window(events, start, end),
        market,
        symbols,
        missing,
        nasdaq=nasdaq,
    )
    notify(paths.notify_log, text)
    mark(state, "weekly", key, "sent")
    log_event(paths.assistant_log, now, {"event": "weekly", "text": text})


def _alerts(paths, market, now, state, alerts) -> None:
    if not alerts:
        return
    symbols = sorted({alert.ticker for alert in alerts})
    try:
        snaps = market.snapshots(symbols, extended=False)
    except Exception as exc:
        log_event(paths.assistant_log, now, {"event": "alert_error", "error": str(exc)})
        return
    day = as_ny(now).date().isoformat()
    fired = dict(state.get("alerts") or {})
    today = set(fired.get(day) or [])
    for alert, text in hits(alerts, snaps):
        if alert.key in today:
            continue
        notify(paths.notify_log, text)
        today.add(alert.key)
        log_event(paths.assistant_log, now, {"event": "alert", "text": text})
    fired[day] = sorted(today)
    # Drop older days so the file stays small.
    state["alerts"] = {day: fired[day]}


def _watchlist(paths, market, missing: list[str]) -> list[str]:
    config = load_config(paths.swing_config)
    symbols = list(config.allowed_tickers) + list(config.sell_only_tickers)
    try:
        alerts = load_alerts(paths.alerts_path)
        symbols.extend(alert.ticker for alert in alerts)
    except Exception:
        missing.append("alerts file")
    try:
        symbols.extend(market.position_symbols())
    except Exception:
        missing.append("positions")
    return symbols


def _econ_cache(now, cached, cached_at, econ_fetch):
    if cached is not None and cached_at is not None and (now - cached_at) < timedelta(hours=1):
        return cached, cached_at
    try:
        return (econ_fetch or fetch_week)(), now
    except Exception:
        return None, now


def _alert_poll_due(now: datetime, last: datetime | None) -> bool:
    if last is None:
        return True
    return (now - last).total_seconds() >= ALERT_POLL_SECONDS
