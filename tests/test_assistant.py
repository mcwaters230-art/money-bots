from __future__ import annotations

import ast
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from assistant.alerts import hits, load_alerts
from assistant.econ import EconEvent, events_between, events_in_window, events_on, load_official, merge_events
from assistant.weekly import weekly_text
from assistant.journal import format_stats, load_rows, summarize, week_window
from assistant.paths import Paths
from assistant.plan import checklist
from assistant.run import run_once
from assistant.schedule import alerts_due, journal_due, morning_due, morning_skip, weekly_due
from swing_bot.calendar import NY
from swing_bot.config import load_config
from swing_bot.webull_client import DailyBar, EarningsDate, Headline, Snapshot, parse_daily_bars, prior_session_bar
from tests.test_swing_bot import _read

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "fixtures" / "orders.jsonl"
FRIDAY = datetime(2026, 12, 11, 16, 20, tzinfo=NY)
MONDAY_MORNING = datetime(2026, 12, 7, 9, 5, tzinfo=NY)
MONDAY_OPEN = datetime(2026, 12, 7, 10, 0, tzinfo=NY)
SUNDAY = datetime(2026, 12, 6, 18, 5, tzinfo=NY)


def test_assistant_does_not_import_order_placing_code() -> None:
    forbidden = {"swing_bot.broker"}
    for path in (ROOT / "assistant").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert name not in forbidden, f"{path.name} imports {name}"
                assert not name.startswith("swing_bot.broker")


def test_schedule_windows_and_catch_up() -> None:
    assert morning_due(MONDAY_MORNING, False) is True
    assert morning_due(MONDAY_MORNING, True) is False
    assert morning_due(datetime(2026, 12, 7, 8, 59, tzinfo=NY), False) is False
    assert morning_skip(datetime(2026, 12, 7, 9, 30, tzinfo=NY), False) is True
    assert morning_due(datetime(2026, 12, 7, 9, 30, tzinfo=NY), False) is False
    assert morning_skip(datetime(2026, 12, 5, 10, 0, tzinfo=NY), False) is False

    assert alerts_due(MONDAY_OPEN) is True
    assert alerts_due(datetime(2026, 12, 7, 9, 29, tzinfo=NY)) is False
    assert alerts_due(datetime(2026, 12, 7, 16, 0, tzinfo=NY)) is False

    assert journal_due(datetime(2026, 12, 11, 16, 14, tzinfo=NY), False) is False
    assert journal_due(FRIDAY, False) is True
    assert journal_due(datetime(2026, 12, 12, 11, 0, tzinfo=NY), False) is True
    assert journal_due(FRIDAY, True) is False

    assert weekly_due(datetime(2026, 12, 6, 17, 59, tzinfo=NY), False) is False
    assert weekly_due(SUNDAY, False) is True
    assert weekly_due(datetime(2026, 12, 7, 8, 0, tzinfo=NY), False) is True
    assert weekly_due(datetime(2026, 12, 7, 9, 30, tzinfo=NY), False) is False


def test_journal_stats_from_sample_orders() -> None:
    config = load_config()
    rows = load_rows(SAMPLE)
    start, end = week_window(date(2026, 12, 7))
    stats = summarize(rows, config, start, end)
    assert stats.trades == 1
    assert stats.wins == 1
    assert stats.losses == 0
    assert stats.win_rate == Decimal("100.0")
    assert stats.realized == Decimal("3.77")
    assert stats.within_rules_pct == Decimal("100.0")
    text = format_stats(stats)
    assert text.startswith("1 trades, 1 wins, 0 losses")
    assert "realized 3.77" in text
    empty = summarize([], config, start, end)
    assert empty.trades == 0
    assert "rules n/a" in format_stats(empty)
    assert "rules 0.0%" not in format_stats(empty)


def test_alerts_fire_once_per_day_and_reload(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.alerts_path.write_text(
        "alerts:\n  - ticker: SPY\n    above: 100\n  - ticker: QQQ\n    move_pct: 1.0\n",
        encoding="utf-8",
    )
    market = FakeMarket()
    market.snaps["SPY"] = Snapshot("SPY", Decimal("101"), Decimal("100"), None, None, None)
    market.snaps["QQQ"] = Snapshot("QQQ", Decimal("100.4"), Decimal("100"), None, None, None)
    run_once(paths, market, MONDAY_OPEN, econ_fetch=lambda: [], nasdaq=lambda _day: [])
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert notes == ["101.00 spy above 100.00"]

    run_once(paths, market, MONDAY_OPEN.replace(minute=1), econ_fetch=lambda: [], nasdaq=lambda _day: [])
    assert [row["text"] for row in _read(paths.notify_log)] == ["101.00 spy above 100.00"]

    paths.alerts_path.write_text(
        "alerts:\n  - ticker: IWM\n    below: 50\n",
        encoding="utf-8",
    )
    market.snaps["IWM"] = Snapshot("IWM", Decimal("49"), Decimal("50"), None, None, None)
    run_once(paths, market, MONDAY_OPEN.replace(minute=2), econ_fetch=lambda: [], nasdaq=lambda _day: [])
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert notes[-1] == "49.00 iwm below 50.00"

    loaded = load_alerts(paths.alerts_path)
    assert hits(loaded, market.snaps)[0][1] == "49.00 iwm below 50.00"


def test_morning_note_sends_once_and_skips_after_the_open(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    market = FakeMarket()
    for symbol, last, prev in (("SPY", "101", "100"), ("QQQ", "202", "200"), ("IWM", "50", "50")):
        market.snaps[symbol] = Snapshot(
            symbol, Decimal(last), Decimal(prev), None, None, Decimal(last)
        )
        market.bars[symbol] = [
            DailyBar(date(2026, 12, 4), Decimal("99"), Decimal("102.126"), Decimal("98.5"), Decimal(prev)),
            DailyBar(date(2026, 12, 7), Decimal(prev), Decimal("103"), Decimal("100"), Decimal(last)),
        ]
    events = [
        EconEvent("CPI m/m", datetime(2026, 12, 7, 8, 30, tzinfo=NY), "High"),
    ]
    run_once(paths, market, MONDAY_MORNING, econ_fetch=lambda: events, nasdaq=lambda _day: [])
    notes = [row["text"] for row in _read(paths.notify_log)]
    morning = [note for note in notes if "spy" in note and "cpi" in note]
    assert len(morning) == 1
    assert "spy 1.00% pre 101.00 (close 100.00) | prior day hi 102.13 lo 98.50" in morning[0]
    assert "events: 08:30 cpi m/m" in morning[0]
    run_once(paths, market, MONDAY_MORNING.replace(minute=10), econ_fetch=lambda: events, nasdaq=lambda _day: [])
    morning_again = [
        note
        for note in _read(paths.notify_log)
        if "events: 08:30 cpi m/m" in note["text"] and "spy 1.00%" in note["text"]
    ]
    assert len(morning_again) == 1

    late = _paths(tmp_path / "late")
    run_once(late, market, datetime(2026, 12, 7, 9, 45, tzinfo=NY), econ_fetch=lambda: events, nasdaq=lambda _day: [])
    assert _read(late.notify_log) == []
    state = json.loads(late.state_path.read_text(encoding="utf-8"))
    assert state["morning"]["2026-12-07"] == "skipped"


def test_weekly_journal_posts_after_friday_close(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.orders_log.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    run_once(paths, FakeMarket(), FRIDAY, econ_fetch=lambda: [], nasdaq=lambda _day: [])
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert len(notes) == 1
    assert "1 trades" in notes[0]
    assert "3.77" in notes[0]
    run_once(paths, FakeMarket(), FRIDAY.replace(minute=40), econ_fetch=lambda: [], nasdaq=lambda _day: [])
    assert len(_read(paths.notify_log)) == 1


def test_weekly_calendar_sends_on_sunday_and_notes_missing_sources(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    market = FakeMarket()
    market.positions = ["AAPL"]
    market.earnings_rows["AAPL"] = [EarningsDate("AAPL", date(2026, 12, 9), "after")]
    events = [EconEvent("FOMC Meeting Minutes", datetime(2026, 12, 9, 14, 0, tzinfo=NY), "High")]
    run_once(paths, market, SUNDAY, econ_fetch=lambda: events, nasdaq=lambda _day: [])
    notes = [row["text"] for row in _read(paths.notify_log)]
    weekly = [note for note in notes if note.startswith("week ")]
    assert len(weekly) == 1
    assert "fomc meeting minutes" in weekly[0]
    assert "aapl" in weekly[0]
    assert "spy" not in weekly[0]

    broken = _paths(tmp_path / "broken")
    run_once(
        broken,
        FakeMarket(),
        SUNDAY,
        econ_fetch=lambda: (_ for _ in ()).throw(RuntimeError("down")),
        nasdaq=lambda _day: [],
    )
    text = " ".join(row["text"] for row in _read(broken.notify_log))
    assert "missing" in text
    assert "econ" in text


def test_planner_pass_and_fail_including_max_trades_per_day(tmp_path: Path) -> None:
    config = load_config()
    paths = _paths(tmp_path)
    market = FakeMarket()
    market.positions = []
    market.news["SPY"] = [Headline("spy headline", "test", "")]
    text = checklist(
        config,
        ticker="SPY",
        side="buy",
        entry=Decimal("100"),
        stop=Decimal("99"),
        target=Decimal("102"),
        dollars=Decimal("50"),
        time_limit="1d",
        reason="ema cross",
        market=market,
        orders_path=paths.orders_log,
        now=MONDAY_OPEN,
        swing_paths=paths,
    )
    assert "PASS max_dollars_per_trade" in text
    assert "PASS max_trades_per_day" in text
    assert "spy headline" in text
    assert text.strip().endswith("PASS")

    over = checklist(
        config,
        ticker="SPY",
        side="buy",
        entry=Decimal("100"),
        stop=Decimal("99"),
        target=Decimal("102"),
        dollars=Decimal("80"),
        time_limit="1d",
        reason="too big",
        market=market,
        orders_path=paths.orders_log,
        now=MONDAY_OPEN,
        swing_paths=paths,
    )
    assert "FAIL max_dollars_per_trade" in over
    assert over.strip().endswith("FAIL")

    paths.orders_log.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "time": "2026-12-07T15:00:00Z",
                        "reason": "strategy:ema_vwap",
                        "symbol": "SPY",
                        "side": "BUY",
                        "qty": "1",
                    }
                ),
                json.dumps(
                    {
                        "time": "2026-12-07T16:00:00Z",
                        "reason": "signal:scan",
                        "symbol": "SPY",
                        "side": "BUY",
                        "qty": "1",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    capped = checklist(
        config,
        ticker="SPY",
        side="buy",
        entry=Decimal("100"),
        stop=Decimal("99"),
        target=Decimal("102"),
        dollars=Decimal("40"),
        time_limit="1d",
        reason="third",
        market=market,
        orders_path=paths.orders_log,
        now=MONDAY_OPEN,
        swing_paths=paths,
    )
    assert "FAIL max_trades_per_day" in capped
    assert capped.strip().endswith("FAIL")

    blocked = checklist(
        config,
        ticker="MSFT",
        side="buy",
        entry=Decimal("100"),
        stop=Decimal("99"),
        target=Decimal("102"),
        dollars=Decimal("40"),
        time_limit="1d",
        reason="off list",
        market=market,
        orders_path=tmp_path / "empty.jsonl",
        now=MONDAY_OPEN,
        swing_paths=paths,
    )
    assert "FAIL allowed_tickers" in blocked


def test_prior_day_bar_uses_the_latest_completed_session_when_bars_are_newest_first() -> None:
    payload = {
        "result": [
            {
                "symbol": "SPY",
                "instrument_id": "913243251",
                "result": [
                    {
                        "time": "2026-12-31T05:00:00.000+0000",
                        "open": "728.10",
                        "high": "730.40",
                        "low": "721.80",
                        "close": "722.43",
                        "volume": "1000",
                    },
                    {
                        "time": "2026-12-30T05:00:00.000+0000",
                        "open": "727.00",
                        "high": "731.20",
                        "low": "725.10",
                        "close": "729.61",
                        "volume": "2000",
                    },
                    {
                        "time": "2026-12-16T05:00:00.000+0000",
                        "open": "710.00",
                        "high": "716.90315",
                        "low": "702.569872",
                        "close": "712.40",
                        "volume": "3000",
                    },
                ],
            }
        ]
    }
    bars = parse_daily_bars(payload)["SPY"]
    assert [bar.day.isoformat() for bar in bars] == ["2026-12-16", "2026-12-30", "2026-12-31"]
    prior = prior_session_bar(bars, date(2026, 12, 31))
    assert prior is not None
    assert prior.day == date(2026, 12, 30)
    assert prior.high == Decimal("731.20")
    assert prior.low == Decimal("725.10")
    assert prior.close == Decimal("729.61")
    # The old last-item pick would have taken the oldest bar, whose high is below the prior close.
    assert bars[0].high < Decimal("729.61")


def test_official_calendar_merges_with_forexfactory_and_covers_jan_4_week() -> None:
    official = load_official()
    assert official
    ff = [
        EconEvent("JOLTS Job Openings", datetime(2027, 1, 5, 10, 0, tzinfo=NY), "High"),
        EconEvent("ISM Manufacturing PMI", datetime(2027, 1, 5, 10, 0, tzinfo=NY), "Medium"),
        EconEvent("Unemployment Claims", datetime(2027, 1, 7, 8, 30, tzinfo=NY), "Low"),
        EconEvent("CPI m/m", datetime(2026, 12, 10, 8, 30, tzinfo=NY), "High"),
    ]
    merged = merge_events(official, ff)
    jan5 = [event.title for event in events_on(merged, date(2027, 1, 5))]
    assert any("jolts" in title.lower() for title in jan5)
    assert "JOLTS Job Openings" not in jan5
    assert "ISM Manufacturing PMI" in jan5
    jan7 = [event.title.lower() for event in events_on(merged, date(2027, 1, 7))]
    assert any("jobless" in title for title in jan7)
    assert "unemployment claims" not in jan7
    assert any(event.title == "CPI m/m" for event in merged)

    week = events_in_window([], date(2027, 1, 4), date(2027, 1, 8))
    assert week is not None
    titles = " ".join(event.title.lower() for event in events_between(week, date(2027, 1, 4), date(2027, 1, 8)))
    assert "jolts" in titles
    assert "jobless" in titles
    assert "employment situation" in titles or "payroll" in titles

    text = weekly_text(
        date(2027, 1, 3),
        week,
        None,
        [],
        [],
        nasdaq=lambda _day: [],
    )
    assert "no major us econ events" not in text
    assert "10:00 jolts" in text
    assert "08:30 weekly jobless claims" in text
    assert "08:30 employment situation" in text
    assert "https://" not in text

    outside = events_in_window(ff, date(2026, 12, 7), date(2026, 12, 11))
    assert outside == ff
    assert events_in_window(ff, date(2027, 1, 4), date(2027, 1, 8), csv_path=ROOT / "missing.csv") == ff

    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as raw:
        paths = _paths(Path(raw))
        run_once(
            paths,
            FakeMarket(),
            datetime(2027, 1, 3, 18, 5, tzinfo=NY),
            econ_fetch=lambda: [],
            nasdaq=lambda _day: [],
        )
        notes = [row["text"] for row in _read(paths.notify_log)]
        weekly = [note for note in notes if note.startswith("week 2027-01-04")]
        assert len(weekly) == 1
        assert "jolts" in weekly[0]
        assert "jobless claims" in weekly[0]
        assert "employment situation" in weekly[0]
        assert "no major us econ events" not in weekly[0]


def test_econ_filter_keeps_major_usd_events() -> None:
    events = [
        EconEvent("CPI m/m", datetime(2026, 12, 7, 8, 30, tzinfo=NY), "High"),
        EconEvent("Bank Holiday", datetime(2026, 12, 7, 8, 0, tzinfo=NY), "Holiday"),
    ]
    kept = events_on(events, date(2026, 12, 7))
    assert [event.title for event in kept] == ["CPI m/m"]


def _paths(root: Path) -> Paths:
    paths = Paths(root)
    paths.logs.mkdir(parents=True, exist_ok=True)
    (root / "assistant").mkdir(parents=True, exist_ok=True)
    (root / "swing_bot").mkdir(parents=True, exist_ok=True)
    paths.alerts_path.write_text("alerts: []\n", encoding="utf-8")
    paths.swing_config.write_text((ROOT / "swing_bot" / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    return paths


class FakeMarket:
    def __init__(self) -> None:
        self.snaps: dict[str, Snapshot] = {}
        self.bars: dict[str, list[DailyBar]] = {}
        self.news: dict[str, list[Headline]] = {}
        self.earnings_rows: dict[str, list[EarningsDate]] = {}
        self.positions: list[str] = []

    def snapshots(self, symbols: list[str], *, extended: bool = False) -> dict[str, Snapshot]:
        return {symbol: self.snaps[symbol] for symbol in symbols if symbol in self.snaps}

    def daily_bars(self, symbols: list[str], count: int) -> dict[str, list[DailyBar]]:
        return {symbol: list(self.bars.get(symbol, []))[-count:] for symbol in symbols}

    def headlines(self, symbol: str, limit: int = 5) -> list[Headline]:
        return list(self.news.get(symbol, []))[:limit]

    def earnings(self, symbol: str) -> list[EarningsDate]:
        return list(self.earnings_rows.get(symbol, []))

    def position_symbols(self) -> list[str]:
        return list(self.positions)
