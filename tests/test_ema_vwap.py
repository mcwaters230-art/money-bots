from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from swing_bot.bars import Bar, aggregate_minutes, completed_session_bars, parse_ohlcv
from swing_bot.broker import intraday_timespan
from swing_bot.calendar import session_wake
from swing_bot.config import Strategy, load_config
from swing_bot.cycle import run_cycle, run_forever
from swing_bot.journal import save_state
from swing_bot.strategy import ema_alpha, ema_series, evaluate, opposite_cross, price_exit, vwap_series
from tests.test_swing_bot import NY, FakeBroker, Paths, _empty, _position, _read, make_config

DAY = date(2026, 12, 7)
OPEN = datetime(2026, 12, 7, 9, 30, tzinfo=NY)
REGULAR_CLOSE = datetime(2026, 12, 7, 16, 0, tzinfo=NY).timetz().replace(tzinfo=None)


def test_webull_sdk_has_no_native_three_minute_bar() -> None:
    from webull.data.common.timespan import Timespan

    names = {item.name for item in Timespan}
    assert "M1" in names
    assert "M5" in names
    assert "M3" not in names
    assert intraday_timespan(Timespan) == "M1"

    class Native:
        class M1:
            name = "M1"

        class M3:
            name = "M3"

    assert intraday_timespan(Native) == "M3"


def test_one_minute_bars_aggregate_onto_the_0930_grid() -> None:
    minutes = [
        _minute(9, 29, "1"),
        _minute(9, 30, "10", high="11", low="9", volume="100"),
        _minute(9, 31, "11", high="12", low="10", volume="50"),
        _minute(9, 32, "9", high="11.5", low="8", volume="25"),
        _minute(9, 33, "20", volume="7"),
        _minute(9, 34, "21", volume="8"),
        _minute(16, 0, "99", volume="9"),
    ]
    early = aggregate_minutes(minutes, datetime(2026, 12, 7, 9, 32, 50, tzinfo=NY), DAY, REGULAR_CLOSE)
    assert early == []

    first = aggregate_minutes(minutes, datetime(2026, 12, 7, 9, 33, 8, tzinfo=NY), DAY, REGULAR_CLOSE)
    assert len(first) == 1
    assert first[0].start == OPEN
    assert first[0].open == Decimal("10")
    assert first[0].high == Decimal("12")
    assert first[0].low == Decimal("8")
    assert first[0].close == Decimal("9")
    assert first[0].volume == Decimal("175")

    both = aggregate_minutes(minutes, datetime(2026, 12, 7, 9, 36, 8, tzinfo=NY), DAY, REGULAR_CLOSE)
    assert [bar.start.strftime("%H:%M") for bar in both] == ["09:30", "09:33"]
    assert both[1].open == Decimal("20")
    assert both[1].close == Decimal("21")
    assert both[1].volume == Decimal("15")


def test_parser_reads_webull_minute_stamps_and_drops_the_open_candle() -> None:
    payload = {
        "result": [
            {
                "symbol": "SPY",
                "result": [
                    {
                        "time": "2026-12-07T14:30:00.000+0000",
                        "open": "10",
                        "high": "11",
                        "low": "9",
                        "close": "10.5",
                        "volume": "100",
                    },
                    {
                        "time": "2026-12-07T14:31:00.000+0000",
                        "open": "10.5",
                        "high": "10.5",
                        "low": "10.5",
                        "close": "10.5",
                        "volume": "10",
                    },
                    {
                        "time": "2026-12-07T14:32:00.000+0000",
                        "open": "10.5",
                        "high": "10.5",
                        "low": "10.5",
                        "close": "10.5",
                        "volume": "10",
                    },
                    {
                        "time": "2026-12-07T14:33:00.000+0000",
                        "open": "12",
                        "high": "12",
                        "low": "12",
                        "close": "12",
                        "volume": "4",
                    },
                ],
            }
        ]
    }
    parsed = parse_ohlcv(payload)["SPY"]
    done = aggregate_minutes(parsed, datetime(2026, 12, 7, 9, 33, 8, tzinfo=NY), DAY, REGULAR_CLOSE)
    assert len(done) == 1
    assert done[0].start == OPEN
    assert done[0].close == Decimal("10.5")
    assert done[0].volume == Decimal("120")


def test_early_close_keeps_only_the_finished_bucket() -> None:
    early = datetime(2026, 12, 24, 13, 0).timetz().replace(tzinfo=None)
    minutes = [
        _on(date(2026, 12, 24), 12, 57, "5"),
        _on(date(2026, 12, 24), 12, 58, "6"),
        _on(date(2026, 12, 24), 12, 59, "7"),
        _on(date(2026, 12, 24), 13, 0, "8"),
    ]
    pending = aggregate_minutes(
        minutes, datetime(2026, 12, 24, 12, 57, 8, tzinfo=NY), date(2026, 12, 24), early
    )
    assert pending == []
    done = aggregate_minutes(
        minutes, datetime(2026, 12, 24, 13, 0, 8, tzinfo=NY), date(2026, 12, 24), early
    )
    assert len(done) == 1
    assert done[0].start == datetime(2026, 12, 24, 12, 57, tzinfo=NY)
    assert done[0].close == Decimal("7")
    assert done[0].volume == Decimal("30")


def test_native_three_minute_bars_drop_the_one_still_forming() -> None:
    bars = [
        _candle(0, "10"),
        _candle(1, "11"),
        _candle(2, "12"),
    ]
    done = completed_session_bars(bars, datetime(2026, 12, 7, 9, 36, 8, tzinfo=NY), DAY, REGULAR_CLOSE)
    assert [bar.close for bar in done] == [Decimal("10"), Decimal("11")]


def test_session_vwap_resets_each_day_and_skips_zero_volume() -> None:
    monday = [
        _candle(0, "2", high="3", low="1", volume="10"),
        _candle(1, "9", high="9", low="9", volume="0"),
        _candle(2, "4", volume="10"),
    ]
    vwaps = vwap_series(monday)
    assert vwaps[0] == Decimal("2")
    assert vwaps[1] == Decimal("2")
    assert vwaps[2] == Decimal("3")

    tuesday = Bar(
        datetime(2026, 12, 8, 9, 30, tzinfo=NY),
        Decimal("8"),
        Decimal("8"),
        Decimal("8"),
        Decimal("8"),
        Decimal("5"),
    )
    reset = vwap_series([*monday, tuesday])
    assert reset[-1] == Decimal("8")

    silent = vwap_series([_candle(0, "5", volume="0")])
    assert silent == [None]


def test_nine_ema_is_seeded_with_the_sma_and_uses_alpha_point_two() -> None:
    assert ema_alpha(9) == Decimal("0.2")
    closes = [Decimal(index) for index in range(1, 11)]
    series = ema_series(closes, 9)
    assert series[:8] == [None] * 8
    assert series[8] == Decimal("5")
    assert series[9] == Decimal("6")
    assert ema_series(closes[:8], 9) == [None] * 8


def test_bullish_cross_needs_a_completed_pair_after_the_seed() -> None:
    strategy = _strategy()
    warming = evaluate([_candle(index, "100") for index in range(8)], strategy)
    assert warming.signal == "warming"
    assert warming.ema is None

    seeded = evaluate([_candle(index, "100") for index in range(9)], strategy)
    assert seeded.ema == Decimal("100")
    assert seeded.vwap == Decimal("100")
    assert seeded.signal == "flat"

    crossed = evaluate(_rise(), strategy)
    assert crossed.signal == "cross_up"
    assert crossed.prev_ema <= crossed.prev_vwap
    assert crossed.ema > crossed.vwap


def test_opposite_cross_includes_a_gap_and_a_bar_that_is_already_below() -> None:
    strategy = _strategy(stop_loss_pct=None, max_hold_days=None)
    gap = evaluate([*_rise(), _candle(10, "50", volume="1")], strategy)
    assert gap.prev_ema >= gap.prev_vwap
    assert gap.ema < gap.vwap
    assert gap.signal == "cross_down"
    assert opposite_cross(gap) is True
    assert (
        price_exit(Decimal("100"), Decimal("100"), DAY, DAY, Decimal("6"), strategy) is None
    )

    stuck = evaluate([*_rise(), _candle(10, "50", volume="1"), _candle(11, "50", volume="1")], strategy)
    assert stuck.prev_ema < stuck.prev_vwap
    assert stuck.ema < stuck.vwap
    assert stuck.signal == "below"
    assert opposite_cross(stuck) is True


def test_take_profit_is_six_percent_and_disabled_stops_do_not_fire() -> None:
    strategy = _strategy(stop_loss_pct=None, max_hold_days=None)
    assert price_exit(Decimal("105.99"), Decimal("100"), DAY, DAY, Decimal("6"), strategy) is None
    assert price_exit(Decimal("106"), Decimal("100"), DAY, DAY, Decimal("6"), strategy) == "take_profit"
    assert price_exit(Decimal("97"), Decimal("100"), DAY, DAY, Decimal("6"), strategy) is None
    aged = date(2026, 11, 1)
    assert price_exit(Decimal("100"), Decimal("100"), aged, DAY, Decimal("6"), strategy) is None

    armed = _strategy(stop_loss_pct=Decimal("3"), max_hold_days=10)
    assert price_exit(Decimal("97"), Decimal("100"), DAY, DAY, Decimal("6"), armed) == "stop_loss"


def test_cycle_logs_indicators_and_exits_on_matthew_rules(tmp_path: Path) -> None:
    above = _flat(10)
    broker = FakeBroker()
    broker.prices["SPY"] = Decimal("105.99")
    broker.bars["SPY"] = above
    broker.holdings.append(_position("SPY", Decimal("0.1"), Decimal("100"), Decimal("0")))
    paths = Paths(tmp_path)
    save_state(paths.state_path, {**_empty(), "opened": {"SPY": "2026-11-01"}})
    strategy = _strategy(stop_loss_pct=None, max_hold_days=None)
    run_cycle(
        make_config(
            live_trading=True,
            allowed_tickers=("SPY",),
            take_profit_pct=Decimal("6"),
            strategy=strategy,
            sell_only_tickers=("GNW",),
        ),
        broker,
        paths,
        datetime(2026, 12, 7, 10, 30, tzinfo=NY),
    )
    assert broker.placed == []
    logged = [row for row in _read(paths.decision_log) if row.get("event") == "indicator" and row["symbol"] == "SPY"]
    assert logged[-1]["signal"] == "flat"
    assert logged[-1]["close"] == "100.000000"
    assert Decimal(logged[-1]["ema9"]) == Decimal("100.000000")
    assert Decimal(logged[-1]["vwap"]) == Decimal("100.000000")

    broker.prices["SPY"] = Decimal("106")
    run_cycle(
        make_config(
            live_trading=True,
            allowed_tickers=("SPY",),
            take_profit_pct=Decimal("6"),
            strategy=strategy,
            sell_only_tickers=("GNW",),
        ),
        broker,
        paths,
        datetime(2026, 12, 7, 10, 33, tzinfo=NY),
    )
    assert broker.placed[-1].reason == "take_profit"
    assert broker.placed[-1].side == "SELL"

    gap_root = tmp_path / "gap"
    gap_broker = FakeBroker()
    gap_broker.prices["SPY"] = Decimal("100")
    gap_broker.bars["SPY"] = [*_rise(), _candle(10, "50", volume="1")]
    gap_broker.holdings.append(_position("SPY", Decimal("1"), Decimal("100"), Decimal("0")))
    gap_paths = Paths(gap_root)
    save_state(gap_paths.state_path, {**_empty(), "opened": {"SPY": "2026-12-07"}})
    run_cycle(
        make_config(
            live_trading=True,
            allowed_tickers=("SPY",),
            take_profit_pct=Decimal("6"),
            strategy=strategy,
            sell_only_tickers=("GNW",),
        ),
        gap_broker,
        gap_paths,
        datetime(2026, 12, 7, 11, 0, tzinfo=NY),
    )
    assert gap_broker.placed[-1].reason == "opposite_cross"

    stuck_root = tmp_path / "stuck"
    stuck_broker = FakeBroker()
    stuck_broker.prices["SPY"] = Decimal("100")
    stuck_broker.bars["SPY"] = [*_rise(), _candle(10, "50", volume="1"), _candle(11, "50", volume="1")]
    stuck_broker.holdings.append(_position("SPY", Decimal("1"), Decimal("100"), Decimal("0")))
    stuck_paths = Paths(stuck_root)
    save_state(stuck_paths.state_path, {**_empty(), "opened": {"SPY": "2026-12-07"}})
    run_cycle(
        make_config(
            live_trading=True,
            allowed_tickers=("SPY",),
            take_profit_pct=Decimal("6"),
            strategy=strategy,
            sell_only_tickers=("GNW",),
        ),
        stuck_broker,
        stuck_paths,
        datetime(2026, 12, 7, 11, 3, tzinfo=NY),
    )
    assert stuck_broker.placed[-1].reason == "opposite_cross"
    assert [row["signal"] for row in _read(stuck_paths.decision_log) if row.get("event") == "indicator"] == ["below"]


def test_cross_up_buys_spy_once_per_bar_and_can_buy_the_next_cross(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["SPY"] = Decimal("520")
    broker.bars["SPY"] = _spy_cross()
    config = make_config(
        live_trading=True,
        allowed_tickers=("SPY",),
        approved_signal_sources=("ema_vwap",),
        strategy=_strategy(stop_loss_pct=None, max_hold_days=None),
        sell_only_tickers=("GNW",),
    )
    paths = Paths(tmp_path)
    now = datetime(2026, 12, 7, 10, 0, 8, tzinfo=NY)
    run_cycle(config, broker, paths, now)
    run_cycle(config, broker, paths, now)
    buys = [intent for intent in broker.placed if intent.side == "BUY"]
    assert len(buys) == 1
    assert buys[0].symbol == "SPY"
    assert buys[0].entrust_type == "AMOUNT"
    assert buys[0].cash_amount == Decimal("50.00")
    assert buys[0].reason == "strategy:ema_vwap"

    broker.bars["SPY"] = [*_spy_cross(), _candle(10, "400", volume="1")]
    broker.prices["SPY"] = Decimal("400")
    run_cycle(config, broker, paths, datetime(2026, 12, 7, 10, 3, 8, tzinfo=NY))
    assert [intent.side for intent in broker.placed] == ["BUY", "SELL"]
    assert broker.placed[-1].reason == "opposite_cross"
    broker.bars["SPY"] = [*broker.bars["SPY"], _candle(11, "570", volume="1")]
    broker.prices["SPY"] = Decimal("570")
    run_cycle(config, broker, paths, datetime(2026, 12, 7, 10, 6, 8, tzinfo=NY))
    assert [intent.side for intent in broker.placed] == ["BUY", "SELL", "BUY"]


def test_strategy_config_accepts_null_stops_and_rejects_bad_values(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(_yaml(), encoding="utf-8")
    loaded = load_config(path)
    assert loaded.strategy.stop_loss_pct is None
    assert loaded.strategy.max_hold_days is None
    assert loaded.take_profit_pct == Decimal("6")
    assert loaded.allowed_tickers == ("SPY",)
    assert loaded.live_trading is False
    assert loaded.max_dollars_per_trade == Decimal("50")
    assert loaded.max_open_positions == 3
    assert loaded.max_daily_loss == Decimal("50")
    assert loaded.allow_naked_short_options is False

    path.write_text(_yaml(extra="  stop_loss_pct: null\n  max_hold_days: null\n"), encoding="utf-8")
    explicit = load_config(path)
    assert explicit.strategy.stop_loss_pct is None
    assert explicit.strategy.max_hold_days is None

    path.write_text(_yaml(take_profit="9", dollars="80", tickers="[SPY, TSLA]"), encoding="utf-8")
    clamped = load_config(path)
    assert clamped.take_profit_pct == Decimal("6")
    assert clamped.max_dollars_per_trade == Decimal("50")
    assert clamped.allowed_tickers == ("SPY",)

    path.write_text(_yaml(extra="  ema_period: 1\n"), encoding="utf-8")
    with pytest.raises(ValueError, match="EMA"):
        load_config(path)
    path.write_text(_yaml(extra="  stop_loss_pct: 0\n"), encoding="utf-8")
    with pytest.raises(ValueError, match="stop"):
        load_config(path)
    path.write_text(_yaml(extra="  max_hold_days: 0\n"), encoding="utf-8")
    with pytest.raises(ValueError, match="max hold"):
        load_config(path)
    path.write_text(_yaml(interval="15"), encoding="utf-8")
    with pytest.raises(ValueError, match="bar size"):
        load_config(path)


def test_session_wake_is_just_after_each_three_minute_close() -> None:
    assert session_wake(datetime(2026, 12, 7, 9, 30, tzinfo=NY), 3) == datetime(2026, 12, 7, 9, 33, 8, tzinfo=NY)
    assert session_wake(datetime(2026, 12, 7, 10, 30, tzinfo=NY), 3) == datetime(2026, 12, 7, 10, 30, 8, tzinfo=NY)
    assert session_wake(datetime(2026, 12, 7, 10, 30, 8, tzinfo=NY), 3) == datetime(2026, 12, 7, 10, 33, 8, tzinfo=NY)
    assert session_wake(datetime(2026, 12, 7, 15, 57, 8, tzinfo=NY), 3) == datetime(2026, 12, 7, 16, 0, tzinfo=NY)
    early = session_wake(datetime(2026, 12, 24, 12, 57, 8, tzinfo=NY), 3)
    assert early == datetime(2026, 12, 24, 13, 0, tzinfo=NY)


def test_session_sleep_stays_in_sixty_second_chunks(tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 10, 27, 9, tzinfo=NY)
    slept: list[float] = []

    def clock() -> datetime:
        return now

    def sleep(seconds: float) -> None:
        nonlocal now
        assert seconds <= 60
        slept.append(seconds)
        now += timedelta(seconds=seconds)

    run_forever(make_config(), FakeBroker(), Paths(tmp_path), clock=clock, sleep=sleep, max_loops=1)
    assert slept == [60, 60, 59]
    assert now == datetime(2026, 12, 7, 10, 30, 8, tzinfo=NY)


def test_pause_during_a_bar_sleep_still_runs_the_next_cycle(tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 10, 27, 9, tzinfo=NY)
    jumped = False

    def clock() -> datetime:
        return now

    def sleep(seconds: float) -> None:
        nonlocal now, jumped
        assert seconds <= 60
        if not jumped:
            now = datetime(2026, 12, 7, 10, 40, tzinfo=NY)
            jumped = True
        else:
            now += timedelta(seconds=seconds)

    broker = FakeBroker()
    for symbol in ("NVDA", "AAPL", "RTX", "LMT", "GNW"):
        broker.prices[symbol] = Decimal("10")
    run_forever(
        make_config(live_trading=True, sell_only_tickers=("GNW",)),
        broker,
        Paths(tmp_path),
        clock=clock,
        sleep=sleep,
        max_loops=2,
    )
    assert len(broker.quote_calls) >= 2
    assert jumped is True


def _minute(hour: int, minute: int, close: str, high: str | None = None, low: str | None = None, volume: str = "10") -> Bar:
    return _on(DAY, hour, minute, close, high, low, volume)


def _on(
    day: date,
    hour: int,
    minute: int,
    close: str,
    high: str | None = None,
    low: str | None = None,
    volume: str = "10",
) -> Bar:
    price = Decimal(close)
    return Bar(
        datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY),
        price,
        Decimal(high) if high is not None else price,
        Decimal(low) if low is not None else price,
        price,
        Decimal(volume),
    )


def _candle(index: int, close: str, high: str | None = None, low: str | None = None, volume: str = "100") -> Bar:
    price = Decimal(close)
    return Bar(
        OPEN + timedelta(minutes=3 * index),
        price,
        Decimal(high) if high is not None else price,
        Decimal(low) if low is not None else price,
        price,
        Decimal(volume),
    )


def _flat(count: int) -> list[Bar]:
    return [_candle(index, "100") for index in range(count)]


def _rise() -> list[Bar]:
    bars = _flat(9)
    bars.append(_candle(9, "110", volume="1"))
    return bars


def _spy_cross() -> list[Bar]:
    bars = [_candle(index, "500", volume="1000") for index in range(9)]
    bars.append(_candle(9, "520", volume="1"))
    return bars


def _strategy(**overrides) -> Strategy:
    values = {
        "ema_period": 9,
        "bar_minutes": 3,
        "check_interval_minutes": 3,
        "source": "ema_vwap",
        "stop_loss_pct": None,
        "max_hold_days": None,
    }
    values.update(overrides)
    return Strategy(**values)


def _yaml(extra: str = "", take_profit: str = "6", dollars: str = "50", tickers: str = "[SPY]", interval: str = "3") -> str:
    return f"""
max_dollars_per_trade: {dollars}
max_open_positions: 3
max_daily_loss: 50
max_trades_per_day: 2
take_profit_pct: {take_profit}
allowed_tickers: {tickers}
allow_naked_short_options: true
live_trading: false
approved_signal_sources: []
sell_only_tickers: [GNW]
strategy:
  ema_period: 9
  bar_minutes: 3
  check_interval_minutes: {interval}
  source: ema_vwap
{extra}
"""
