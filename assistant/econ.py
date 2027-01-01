"""US economic events from the public ForexFactory weekly JSON feed."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable

from swing_bot.calendar import NY, as_ny

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
USER_AGENT = "money-bots-assistant/1.0"
MAJOR = (
    "cpi",
    "ppi",
    "fomc",
    "non-farm",
    "nonfarm",
    "nfp",
    "unemployment claims",
    "jobless",
    "payroll",
    "gdp",
    "pce",
    "retail sales",
    "interest rate",
    "fed chair",
    "powell",
    "ism",
    "jolts",
    "unemployment rate",
    "average hourly",
    "employment cost",
)


@dataclass(frozen=True)
class EconEvent:
    title: str
    when: datetime
    impact: str


Fetch = Callable[[str], bytes]


def fetch_week(fetch: Fetch | None = None) -> list[EconEvent]:
    raw = (fetch or _download)(FEED)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError("economic calendar is not a list")
    events: list[EconEvent] = []
    for row in payload:
        parsed = _one(row)
        if parsed is not None:
            events.append(parsed)
    return events


def events_on(events: list[EconEvent], day: date) -> list[EconEvent]:
    return [event for event in events if as_ny(event.when).date() == day and _major(event)]


def events_between(events: list[EconEvent], start: date, end: date) -> list[EconEvent]:
    found = []
    for event in events:
        day = as_ny(event.when).date()
        if start <= day <= end and _major(event):
            found.append(event)
    return found


def format_event(event: EconEvent) -> str:
    local = as_ny(event.when)
    return f"{local.strftime('%H:%M')} {event.title.lower()}"


def week_bounds(sunday: date) -> tuple[date, date]:
    """Coming cash week after a Sunday: Monday through Friday."""
    monday = sunday + timedelta(days=1)
    friday = sunday + timedelta(days=5)
    return monday, friday


def _major(event: EconEvent) -> bool:
    title = event.title.lower()
    if event.impact.lower() == "high":
        return True
    return any(token in title for token in MAJOR)


def _one(row: Any) -> EconEvent | None:
    if not isinstance(row, dict):
        return None
    if str(row.get("country") or "").upper() != "USD":
        return None
    title = str(row.get("title") or "").strip()
    stamp = str(row.get("date") or "").strip()
    if not title or not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=NY)
    return EconEvent(title=title, when=when, impact=str(row.get("impact") or ""))


def _download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except urllib.error.URLError as exc:
        raise RuntimeError(f"economic calendar fetch failed: {exc}") from exc
