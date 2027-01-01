"""US economic events from the 2027 official calendar, merged with ForexFactory."""

from __future__ import annotations

import csv
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable

from swing_bot.calendar import NY, as_ny

FEED = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
USER_AGENT = "money-bots-assistant/1.0"
OFFICIAL_CSV = Path(__file__).resolve().parent / "data" / "econ-calendar-2027.csv"
OFFICIAL_YEAR = 2027
FAMILIES = (
    ("jolts", ("jolts",)),
    ("claims", ("jobless", "unemployment claims", "initial claims")),
    ("payrolls", ("nonfarm", "non-farm", "payroll", "employment situation", "nfp")),
    ("cpi", ("cpi", "consumer price")),
    ("ppi", ("ppi", "producer price")),
    ("fomc", ("fomc", "federal funds", "fed interest")),
    ("gdp", ("gdp",)),
    ("pce", ("pce", "personal income", "personal outlays")),
    ("retail", ("retail sales",)),
    ("eci", ("employment cost", "eci")),
    ("durables", ("durable goods",)),
    ("housing", ("housing starts", "building permits")),
    ("ism", ("ism",)),
)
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
    all_day: bool = False


Fetch = Callable[[str], bytes]


def load_events(
    ff_events: list[EconEvent] | None,
    csv_path: Path | None = None,
) -> list[EconEvent] | None:
    """Official 2027 rows first, then ForexFactory events the CSV does not already cover.

    A missing CSV leaves the ForexFactory list unchanged. Dates outside 2027
    keep ForexFactory rows only. ``ff_events`` is None when the weekly feed failed.
    """
    official = load_official(csv_path)
    if not official:
        return ff_events
    if ff_events is None:
        return official
    return merge_events(official, ff_events)


def events_in_window(
    ff_events: list[EconEvent] | None,
    start: date,
    end: date,
    csv_path: Path | None = None,
) -> list[EconEvent] | None:
    """Events for a date window. Outside 2027, a failed feed stays missing."""
    official = load_official(csv_path)
    window_official = [
        event for event in official if start <= as_ny(event.when).date() <= end
    ]
    uses_csv = bool(official) and (start.year == OFFICIAL_YEAR or end.year == OFFICIAL_YEAR)
    if not uses_csv:
        return ff_events
    ff_window = []
    if ff_events is not None:
        ff_window = [
            event
            for event in ff_events
            if start <= as_ny(event.when).date() <= end
        ]
    elif not window_official:
        return None
    return merge_events(window_official, ff_window)


def load_official(csv_path: Path | None = None) -> list[EconEvent]:
    path = OFFICIAL_CSV if csv_path is None else csv_path
    if not path.is_file():
        return []
    events: list[EconEvent] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            parsed = _official_row(row)
            if parsed is not None:
                events.append(parsed)
    events.sort(key=lambda event: event.when)
    return events


def merge_events(official: list[EconEvent], ff_events: list[EconEvent]) -> list[EconEvent]:
    merged = list(official)
    for event in ff_events:
        day = as_ny(event.when).date()
        if day.year == OFFICIAL_YEAR and _covered(event, official):
            continue
        merged.append(event)
    merged.sort(key=lambda event: (event.when, event.title))
    return merged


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
    title = event.title.lower()
    if event.all_day:
        return f"all day {title}"
    local = as_ny(event.when)
    return f"{local.strftime('%H:%M')} {title}"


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


def _official_row(row: dict[str, str]) -> EconEvent | None:
    raw_day = str(row.get("date") or "").strip()
    title = str(row.get("event") or "").strip()
    if not title:
        return None
    try:
        day = date.fromisoformat(raw_day)
    except ValueError:
        return None
    if day.year != OFFICIAL_YEAR:
        return None
    clock, all_day = _parse_time(str(row.get("time_et") or ""))
    if clock is None:
        return None
    when = datetime.combine(day, clock, tzinfo=NY)
    return EconEvent(title=title, when=when, impact="High", all_day=all_day)


def _parse_time(value: str) -> tuple[time | None, bool]:
    text = value.strip()
    if not text or text.lower() == "not yet published":
        return None, False
    if text.lower() == "all day":
        return time(0, 0), True
    match = re.fullmatch(r"(\d{1,2}):(\d{2})\s*([AP]M)\s*ET", text, flags=re.IGNORECASE)
    if match is None:
        return None, False
    hour = int(match.group(1))
    minute = int(match.group(2))
    stamp = match.group(3).upper()
    if stamp == "PM" and hour != 12:
        hour += 12
    if stamp == "AM" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None, False
    return time(hour, minute), False


def _covered(event: EconEvent, official: list[EconEvent]) -> bool:
    day = as_ny(event.when).date()
    families = _families(event.title)
    if not families:
        return False
    for item in official:
        if as_ny(item.when).date() != day:
            continue
        if families & _families(item.title):
            return True
    return False


def _families(title: str) -> set[str]:
    text = title.lower()
    found: set[str] = set()
    for name, tokens in FAMILIES:
        if any(token in text for token in tokens):
            found.add(name)
    return found


def _download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except urllib.error.URLError as exc:
        raise RuntimeError(f"economic calendar fetch failed: {exc}") from exc
