from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from zoneinfo import ZoneInfo

from swing_bot.broker import (
    BrokerError,
    balance_summary,
    order_payload,
    parse_bars,
    parse_order_page,
    parse_positions,
    redact,
)
from swing_bot.calendar import in_session, sessions_held
from swing_bot.config import (
    CEILING_DOLLARS,
    CONFIG_PATH,
    Config,
    Paths,
    Strategy,
    load_config,
)
from swing_bot.cycle import run_cycle
from swing_bot.journal import entries_placed
from swing_bot.journal import save_state
from swing_bot.models import Account, OrderIntent, Placement, Position, Size, WorkingOrder
from swing_bot.sizing import size_buy
from swing_bot.__main__ import main

NY = ZoneInfo("America/New_York")
MONDAY = datetime(2026, 12, 7, 10, 30, tzinfo=NY)


def test_shipped_config_keeps_the_owner_ceilings() -> None:
    config = load_config(CONFIG_PATH)
    assert config.max_dollars_per_trade == Decimal("50")
    assert config.max_open_positions == 3
    assert config.max_daily_loss == Decimal("50")
    assert config.max_trades_per_day == 2
    assert config.take_profit_pct == Decimal("6")
    assert config.allowed_tickers == ("SPY",)
    assert config.allow_naked_short_options is False
    assert config.live_trading is False
    assert config.approved_signal_sources == ()
    assert config.sell_only_tickers == ("GNW",)
    assert config.goal is not None
    assert config.goal.target_equity == Decimal("25000")
    assert config.goal.start_date.isoformat() == "2026-12-07"
    assert config.goal.target_date.isoformat() == "2027-03-07"
    assert config.strategy.ema_period == 9
    assert config.strategy.bar_minutes == 3
    assert config.strategy.check_interval_minutes == 3
    assert config.strategy.source == "ema_vwap"
    assert config.strategy.stop_loss_pct is None
    assert config.strategy.max_hold_days is None


def test_config_cannot_raise_hard_ceilings() -> None:
    config = make_config(
        max_dollars_per_trade=Decimal("500"),
        max_open_positions=9,
        max_daily_loss=Decimal("500"),
        max_trades_per_day=9,
        take_profit_pct=Decimal("10"),
        allowed_tickers=("NVDA", "TSLA"),
        allow_naked_short_options=True,
    )
    assert config.max_dollars_per_trade == CEILING_DOLLARS
    assert config.max_open_positions == 3
    assert config.max_daily_loss == Decimal("50")
    assert config.max_trades_per_day == 2
    assert config.take_profit_pct == Decimal("6")
    assert config.allowed_tickers == ("NVDA",)
    assert config.allow_naked_short_options is False


def test_sizing_uses_the_largest_legal_quantity_under_the_cap() -> None:
    two = size_buy(Decimal("19"), Decimal("50"), True)
    assert isinstance(two, Size)
    assert two.quantity == Decimal("2")
    assert two.quantity * two.limit_price <= Decimal("50")

    five = size_buy(Decimal("10"), Decimal("50"), True)
    assert isinstance(five, Size) and five.quantity == Decimal("5")
    assert five.quantity * five.limit_price <= Decimal("50")

    one = size_buy(Decimal("40"), Decimal("50"), True)
    assert isinstance(one, Size) and one.quantity == Decimal("1")
    assert one.order_type == "LIMIT"

    fractional = size_buy(Decimal("200"), Decimal("50"), True)
    assert isinstance(fractional, Size)
    assert fractional.entrust_type == "AMOUNT"
    assert fractional.cash_amount == Decimal("50.00")
    assert fractional.quantity <= Decimal("1")
    assert fractional.cash_amount < Decimal("200")

    why = size_buy(Decimal("200"), Decimal("50"), False)
    assert isinstance(why, str) and "fractional" in why

    clamped = make_config(max_dollars_per_trade=Decimal("80"))
    capped = size_buy(Decimal("10"), clamped.max_dollars_per_trade, True)
    assert isinstance(capped, Size) and capped.quantity == Decimal("5")


def test_calendar_closes_weekends_holidays_and_early_sessions() -> None:
    assert in_session(MONDAY) is True
    assert in_session(datetime(2026, 12, 7, 16, 0, tzinfo=NY)) is False
    assert in_session(datetime(2026, 12, 5, 10, 30, tzinfo=NY)) is False
    assert in_session(datetime(2026, 7, 3, 10, 30, tzinfo=NY)) is False
    assert in_session(datetime(2026, 12, 24, 10, 30, tzinfo=NY)) is True
    assert in_session(datetime(2026, 12, 24, 13, 0, tzinfo=NY)) is False
    assert in_session(datetime(2029, 1, 2, 10, 30, tzinfo=NY)) is False


def test_order_payload_matches_the_equity_order_shape() -> None:
    limit = OrderIntent(
        "a" * 32, "AAPL", "BUY", Decimal("1"), Decimal("40.00"), "LIMIT", "QTY", None, "signal"
    )
    body = order_payload(limit)
    assert body["instrument_type"] == "EQUITY"
    assert body["market"] == "US"
    assert body["quantity"] == "1"
    assert body["limit_price"] == "40.00"
    assert "total_cash_amount" not in body

    amount = OrderIntent(
        "b" * 32,
        "LMT",
        "BUY",
        Decimal("0.25"),
        Decimal("200"),
        "MARKET",
        "AMOUNT",
        Decimal("50.00"),
        "signal",
    )
    cash = order_payload(amount)
    assert cash["entrust_type"] == "AMOUNT"
    assert cash["total_cash_amount"] == "50.00"
    assert cash["order_type"] == "MARKET"
    assert "quantity" not in cash
    assert "limit_price" not in cash


def test_parsers_read_the_documented_payloads() -> None:
    positions = parse_positions(
        [
            {
                "symbol": "AAPL",
                "quantity": "1",
                "cost_price": "100",
                "last_price": "103",
                "unrealized_profit_loss": "3",
                "instrument_type": "EQUITY",
            }
        ]
    )
    assert positions[0].unrealized_pnl == Decimal("3")
    bars = parse_bars(
        {
            "result": [
                {
                    "symbol": "NVDA",
                    "result": [
                        {"close": "100", "time": "2026-12-04T00:00:00.000+0000"},
                        {"close": "101", "time": "2026-12-07T14:00:00.000+0000"},
                    ],
                }
            ]
        }
    )
    assert bars["NVDA"][0] == (date(2026, 12, 4), Decimal("100"))
    orders, page = parse_order_page(
        {
            "pagination_key": "next",
            "data": [
                {
                    "client_order_id": "parent",
                    "orders": [
                        {
                            "client_order_id": "child",
                            "order_id": "oid",
                            "symbol": "RTX",
                            "side": "BUY",
                            "status": "FILLED",
                            "total_quantity": "1",
                            "filled_quantity": "1",
                            "filled_price": "11.0",
                        }
                    ],
                }
            ],
        }
    )
    assert page == "next"
    assert orders[0].symbol == "RTX"
    assert orders[0].status == "FILLED"
    assert orders[0].filled_quantity == Decimal("1")
    assert orders[0].quantity == Decimal("1")


def test_rejects_option_short_and_disallowed_ticker(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["AAPL"] = Decimal("20")
    _signal(tmp_path, "option.json", instrument="option")
    _signal(tmp_path, "short.json", side="short")
    _signal(tmp_path, "sell.json", side="sell")
    _signal(tmp_path, "other.json", ticker="MSFT")
    run_cycle(make_config(), broker, Paths(tmp_path), MONDAY)
    rejected = {path.name for path in (tmp_path / "signals" / "rejected").glob("*.json")}
    assert rejected == {"option.json", "short.json", "sell.json", "other.json"}
    assert broker.placed == []
    reasons = " ".join(str(row.get("reason", "")) for row in _read(tmp_path / "logs" / "swing_bot.log"))
    assert "option" in reasons
    assert "short" in reasons
    assert "sell" in reasons
    assert "ticker not allowed" in reasons
    assert _read(tmp_path / "logs" / "notify_outbox.jsonl") == []


def test_unapproved_source_is_validated_and_not_traded(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["AAPL"] = Decimal("20")
    _signal(tmp_path, "a.json", source="scan")
    run_cycle(make_config(), broker, Paths(tmp_path), MONDAY)
    assert list((tmp_path / "signals" / "processed").glob("*.json"))
    assert broker.placed == []
    assert _read(tmp_path / "logs" / "orders.jsonl") == []
    rows = [row for row in _read(tmp_path / "logs" / "swing_bot.log") if row.get("event") == "signal"]
    assert rows[0]["reason"] == "source not approved"
    assert _read(tmp_path / "logs" / "notify_outbox.jsonl") == []


def test_dry_run_logs_the_order_without_sending_it(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["AAPL"] = Decimal("19")
    _signal(tmp_path, "a.json", source="scan")
    config = make_config(approved_signal_sources=("scan",))
    run_cycle(config, broker, Paths(tmp_path), MONDAY)
    assert broker.placed == []
    order = _read(tmp_path / "logs" / "orders.jsonl")[0]
    assert order["dry_run"] is True
    assert order["symbol"] == "AAPL"
    assert order["side"] == "BUY"
    assert order["qty"] == "2"
    assert Decimal(order["qty"]) * Decimal(order["limit_price"]) <= Decimal("50")
    assert order["order_id"] is None
    assert order["fill_price"] is None
    assert set(order) >= {"reason", "qty", "limit_price", "order_id", "fill_price", "realized_pnl"}
    assert _read(tmp_path / "logs" / "notify_outbox.jsonl") == []


def test_per_trade_cap_and_one_entry_per_day(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["NVDA"] = Decimal("10")
    _signal(tmp_path, "a.json", ticker="NVDA", source="scan")
    _signal(tmp_path, "b.json", ticker="NVDA", source="scan")
    config = make_config(
        max_dollars_per_trade=Decimal("500"),
        live_trading=True,
        approved_signal_sources=("scan",),
    )
    run_cycle(config, broker, Paths(tmp_path), MONDAY)
    assert len(broker.placed) == 1
    intent = broker.placed[0]
    assert intent.quantity == Decimal("5")
    assert intent.quantity * intent.limit_price <= Decimal("50")
    reasons = [row.get("reason") for row in _read(tmp_path / "logs" / "swing_bot.log")]
    assert "already entered today" in reasons


def test_max_trades_per_day_blocks_a_third_entry_and_still_allows_exits(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices.update({"NVDA": Decimal("10"), "AAPL": Decimal("10"), "RTX": Decimal("10")})
    _signal(tmp_path, "a.json", ticker="NVDA", source="scan")
    _signal(tmp_path, "b.json", ticker="AAPL", source="scan")
    config = make_config(live_trading=True, approved_signal_sources=("scan",))
    run_cycle(config, broker, Paths(tmp_path), MONDAY)
    assert [intent.symbol for intent in broker.placed] == ["NVDA", "AAPL"]
    assert entries_placed(Paths(tmp_path), MONDAY.date()) == 2

    _signal(tmp_path, "c.json", ticker="RTX", source="scan")
    run_cycle(config, broker, Paths(tmp_path), MONDAY.replace(hour=11))
    assert [intent.symbol for intent in broker.placed] == ["NVDA", "AAPL"]
    assert "max trades per day" in _reasons(tmp_path)

    broker.prices["NVDA"] = Decimal("10.60")
    broker.holdings[0] = _position("NVDA", Decimal("1"), Decimal("10"), Decimal("0.60"))
    run_cycle(make_config(live_trading=True, take_profit_pct=Decimal("6")), broker, Paths(tmp_path), MONDAY.replace(hour=12))
    sells = [intent for intent in broker.placed if intent.side == "SELL"]
    assert [(intent.symbol, intent.reason) for intent in sells] == [("NVDA", "take_profit")]


def test_max_trades_per_day_must_be_a_positive_integer(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        "\n".join(
            [
                "max_dollars_per_trade: 50",
                "max_open_positions: 3",
                "max_daily_loss: 50",
                "max_trades_per_day: 0",
                "take_profit_pct: 6",
                "allowed_tickers: [SPY]",
                "allow_naked_short_options: false",
                "live_trading: false",
                "approved_signal_sources: []",
                "strategy:",
                "  ema_period: 9",
                "  bar_minutes: 3",
                "  check_interval_minutes: 3",
                "  source: ema_vwap",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    try:
        load_config(path)
    except ValueError as exc:
        assert "max_trades_per_day" in str(exc)
    else:
        raise AssertionError("expected validation error")


def test_max_open_positions_blocks_a_new_entry(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["LMT"] = Decimal("20")
    for symbol in ("NVDA", "AAPL", "RTX"):
        broker.holdings.append(_position(symbol, Decimal("1"), Decimal("20"), Decimal("0")))
        broker.prices[symbol] = Decimal("20")
    save_state(
        Paths(tmp_path).state_path,
        {**_empty(), "opened": {"NVDA": "2026-12-07", "AAPL": "2026-12-07", "RTX": "2026-12-07"}},
    )
    _signal(tmp_path, "a.json", ticker="LMT", source="scan")
    run_cycle(
        make_config(live_trading=True, approved_signal_sources=("scan",)),
        broker,
        Paths(tmp_path),
        MONDAY,
    )
    assert broker.placed == []
    assert "max open positions" in _reasons(tmp_path)


def test_daily_loss_halts_cancels_entries_and_lasts_until_the_next_session(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices.update({"NVDA": Decimal("40"), "AAPL": Decimal("20"), "RTX": Decimal("20")})
    broker.holdings.append(_position("NVDA", Decimal("1"), Decimal("40"), Decimal("-20")))
    broker.orders.append(
        WorkingOrder("buy-rtx", "oid", "RTX", "BUY", "SUBMITTED", Decimal("1"), None, Decimal("20"))
    )
    broker.orders.append(
        WorkingOrder("manual-msft", "m", "MSFT", "BUY", "SUBMITTED", Decimal("1"), None, Decimal("10"))
    )
    _signal(tmp_path, "a.json", ticker="AAPL", source="scan")
    paths = Paths(tmp_path)
    save_state(
        paths.state_path,
        {
            **_empty(),
            "realized": {"2026-12-07": "-30"},
            "opened": {"NVDA": "2026-12-01"},
            "pending": {
                "buy-rtx": {
                    "symbol": "RTX",
                    "side": "BUY",
                    "qty": "1",
                    "limit_price": "20.00",
                    "reason": "signal:scan",
                    "cost": None,
                }
            },
        },
    )
    config = make_config(live_trading=True, approved_signal_sources=("scan",))
    run_cycle(config, broker, paths, MONDAY)
    assert (tmp_path / "logs" / "halt-2026-12-07").is_file()
    assert broker.cancelled == ["buy-rtx"]
    assert broker.placed == []
    assert "daily loss halt" in _reasons(tmp_path)

    broker.holdings[0] = _position("NVDA", Decimal("1"), Decimal("40"), Decimal("0"))
    _signal(tmp_path, "later.json", ticker="AAPL", source="scan")
    run_cycle(config, broker, paths, MONDAY.replace(hour=11))
    assert broker.placed == []
    assert broker.cancelled == ["buy-rtx"]

    broker.holdings.clear()
    _signal(tmp_path, "next.json", ticker="AAPL", source="scan")
    tuesday = datetime(2026, 12, 8, 10, 30, tzinfo=NY)
    run_cycle(config, broker, paths, tuesday)
    assert [intent.symbol for intent in broker.placed] == ["AAPL"]


def test_fractional_skip_and_amount_order(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.fractional_shares = False
    broker.prices["LMT"] = Decimal("500")
    _signal(tmp_path, "skip.json", ticker="LMT", source="scan")
    config = make_config(live_trading=True, approved_signal_sources=("scan",))
    run_cycle(config, broker, Paths(tmp_path), MONDAY)
    assert broker.placed == []
    assert any("fractional" in reason for reason in _reasons(tmp_path))

    broker.fractional_shares = True
    _signal(tmp_path, "buy.json", ticker="LMT", source="scan")
    run_cycle(config, broker, Paths(tmp_path), MONDAY.replace(hour=11))
    assert len(broker.placed) == 1
    assert broker.placed[0].entrust_type == "AMOUNT"
    assert broker.placed[0].cash_amount == Decimal("50.00")
    assert broker.placed[0].cash_amount <= Decimal("50")


def test_take_profit_stop_and_max_hold(tmp_path: Path) -> None:
    paths = Paths(tmp_path)
    broker = FakeBroker()
    broker.prices["AAPL"] = Decimal("102.99")
    broker.holdings.append(_position("AAPL", Decimal("1"), Decimal("100"), Decimal("2.99")))
    save_state(paths.state_path, {**_empty(), "opened": {"AAPL": "2026-12-07"}})
    run_cycle(make_config(live_trading=True), broker, paths, MONDAY)
    assert broker.placed == []

    broker.prices["AAPL"] = Decimal("106")
    broker.holdings[0] = _position("AAPL", Decimal("1"), Decimal("100"), Decimal("6"))
    run_cycle(make_config(take_profit_pct=Decimal("10"), live_trading=True), broker, paths, MONDAY.replace(hour=11))
    assert broker.placed[0].side == "SELL"
    assert broker.placed[0].reason == "take_profit"
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert notes == ["FILLED SELL AAPL 1 @ 106.00 pnl 6.00"]

    stop_root = tmp_path / "stop"
    stop_paths = Paths(stop_root)
    stop = FakeBroker()
    stop.prices["AAPL"] = Decimal("97")
    stop.holdings.append(_position("AAPL", Decimal("1"), Decimal("100"), Decimal("-3")))
    save_state(stop_paths.state_path, {**_empty(), "opened": {"AAPL": "2026-12-07"}})
    run_cycle(make_config(), stop, stop_paths, MONDAY)
    assert _read(stop_paths.orders_log)[0]["reason"] == "stop_loss"
    assert stop.placed == []

    hold_root = tmp_path / "hold"
    hold_paths = Paths(hold_root)
    hold = FakeBroker()
    hold.prices["AAPL"] = Decimal("100")
    hold.holdings.append(_position("AAPL", Decimal("1"), Decimal("100"), Decimal("0")))
    entry = date(2026, 12, 7)
    while sessions_held(entry, date(2026, 12, 7)) < 10:
        entry -= timedelta(days=1)
    save_state(hold_paths.state_path, {**_empty(), "opened": {"AAPL": entry.isoformat()}})
    run_cycle(make_config(), hold, hold_paths, MONDAY)
    assert _read(hold_paths.orders_log)[0]["reason"] == "max_hold"


def test_strategy_trades_only_after_its_source_is_approved(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["NVDA"] = Decimal("110")
    broker.bars["NVDA"] = _cross_up_bars()
    run_cycle(make_config(live_trading=True), broker, Paths(tmp_path), MONDAY)
    assert broker.placed == []
    assert "source not approved" in _reasons(tmp_path)

    approved = tmp_path / "approved"
    approved_broker = FakeBroker()
    approved_broker.prices["NVDA"] = Decimal("110")
    approved_broker.bars["NVDA"] = _cross_up_bars()
    run_cycle(
        make_config(live_trading=True, approved_signal_sources=("ema_vwap",)),
        approved_broker,
        Paths(approved),
        MONDAY,
    )
    assert len(approved_broker.placed) == 1
    assert approved_broker.placed[0].reason == "strategy:ema_vwap"
    assert approved_broker.placed[0].cash_amount == Decimal("50.00")


def test_outside_session_leaves_the_inbox_and_writes_one_summary(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["AAPL"] = Decimal("20")
    _signal(tmp_path, "a.json", source="scan")
    paths = Paths(tmp_path)
    saturday = datetime(2026, 12, 5, 11, 0, tzinfo=NY)
    run_cycle(make_config(approved_signal_sources=("scan",)), broker, paths, saturday)
    assert (paths.inbox / "a.json").is_file()
    assert broker.placed == []

    after_close = datetime(2026, 12, 7, 16, 5, tzinfo=NY)
    run_cycle(make_config(), broker, paths, after_close)
    run_cycle(make_config(), broker, paths, after_close.replace(minute=20))
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert notes == ["EOD trades=0 pnl=0.00 open=0 halt=no"]
    assert (paths.inbox / "a.json").is_file()


def test_check_reports_balance_and_redacts_secrets(capsys, monkeypatch) -> None:
    monkeypatch.delenv("WEBULL_APP_KEY", raising=False)
    monkeypatch.delenv("WEBULL_APP_SECRET", raising=False)
    assert main(["check"]) == 1
    assert "WEBULL_APP_KEY" in capsys.readouterr().err

    monkeypatch.setenv("WEBULL_APP_KEY", "key-abc")
    monkeypatch.setenv("WEBULL_APP_SECRET", "secret-xyz")

    class Boom:
        def __init__(self, app_key: str, app_secret: str) -> None:
            raise RuntimeError("401 UNAUTHORIZED secret-xyz")

    monkeypatch.setattr("swing_bot.__main__.WebullBroker", Boom)
    assert main(["check"]) == 1
    error = capsys.readouterr().err
    assert "401 UNAUTHORIZED" in error
    assert "secret-xyz" not in error
    assert "key-abc" not in error

    class Ok:
        def __init__(self, app_key: str, app_secret: str) -> None:
            return None

        def accounts(self):
            return [Account("acct-should-not-print", "CASH")]

        def balance(self, account_id: str):
            return {"buying_power": "1000", "nested": {"skip": True}}

    monkeypatch.setattr("swing_bot.__main__.WebullBroker", Ok)
    assert main(["check"]) == 0
    output = capsys.readouterr().out
    assert output == "ok accounts=1 type=CASH buying_power=1000\n"
    assert "acct-should-not-print" not in output
    assert "secret" not in output


def test_uncovered_calendar_and_a_second_process_do_not_trade(tmp_path: Path) -> None:
    import fcntl

    _signal(tmp_path, "a.json", source="scan")
    later = datetime(2029, 1, 3, 10, 30, tzinfo=NY)
    run_cycle(make_config(approved_signal_sources=("scan",)), FakeBroker(), Paths(tmp_path), later)
    assert (tmp_path / "signals" / "inbox" / "a.json").is_file()
    assert "2028-12-31" in " ".join(_reasons(tmp_path))

    locked = tmp_path / "locked"
    paths = Paths(locked)
    paths.logs.mkdir(parents=True)
    held = (paths.logs / "swing_bot.lock").open("a+")
    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        _signal(locked, "a.json", source="scan")
        run_cycle(make_config(approved_signal_sources=("scan",), live_trading=True), FakeBroker(), paths, MONDAY)
    finally:
        held.close()
    assert (paths.inbox / "a.json").is_file()
    assert "another swing_bot is running" in _reasons(locked)


def test_dry_cycle_does_not_block_the_live_gnw_exit(tmp_path: Path) -> None:
    paths = Paths(tmp_path)
    dry = FakeBroker()
    dry.prices["GNW"] = Decimal("7.57")
    dry.holdings.append(_position("GNW", Decimal("1"), Decimal("7"), Decimal("0.57")))
    run_cycle(make_config(live_trading=False, sell_only_tickers=("GNW",)), dry, paths, MONDAY)
    assert dry.placed == []
    live_text = paths.state_path.read_text(encoding="utf-8") if paths.state_path.is_file() else ""
    assert "GNW" not in live_text
    assert "GNW" in paths.dry_state_path.read_text(encoding="utf-8")

    live = FakeBroker()
    live.prices["GNW"] = Decimal("7.57")
    live.holdings.append(_position("GNW", Decimal("1"), Decimal("7"), Decimal("0.57")))
    run_cycle(make_config(live_trading=True, sell_only_tickers=("GNW",)), live, paths, MONDAY)
    assert [(item.symbol, item.side, str(item.quantity), item.reason) for item in live.placed] == [
        ("GNW", "SELL", "1", "take_profit")
    ]


def test_reconcile_books_a_filled_pending_order(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.orders.append(
        WorkingOrder(
            client_order_id="gnw-sell",
            order_id="oid",
            symbol="GNW",
            side="SELL",
            status="FILLED",
            quantity=Decimal("2"),
            filled_price=Decimal("7.57"),
            limit_price=Decimal("7.57"),
            filled_quantity=Decimal("1"),
        )
    )
    paths = Paths(tmp_path)
    save_state(
        paths.state_path,
        {
            **_empty(),
            "pending": {
                "gnw-sell": {
                    "symbol": "GNW",
                    "side": "SELL",
                    "qty": "2",
                    "limit_price": "7.57",
                    "reason": "take_profit",
                    "cost": "7.00",
                }
            },
        },
    )
    run_cycle(make_config(live_trading=True, sell_only_tickers=("GNW",)), broker, paths, MONDAY)
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert notes == ["FILLED SELL GNW 1 @ 7.57 pnl 0.57"]
    saved = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "gnw-sell" not in saved["pending"]
    assert "gnw-sell" in saved["booked"]


def test_run_keeps_looping_after_an_unexpected_cycle_error(tmp_path: Path) -> None:
    from swing_bot.cycle import run_forever

    class Boom(FakeBroker):
        def accounts(self):
            raise AttributeError("filled_quantity")

    slept: list[float] = []
    run_forever(
        make_config(live_trading=True),
        Boom(),
        Paths(tmp_path),
        clock=lambda: MONDAY,
        sleep=slept.append,
        max_loops=2,
    )
    assert len(slept) == 2
    errors = [row["error"] for row in _read(tmp_path / "logs" / "swing_bot.log") if row.get("event") == "broker_error"]
    assert errors == ["AttributeError: filled_quantity", "AttributeError: filled_quantity"]


def test_ignores_manual_holdings_and_sells_only_gnw(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices.update({"GNW": Decimal("7.57"), "MSFT": Decimal("200"), "LMT": Decimal("20")})
    broker.holdings.append(_position("GNW", Decimal("1"), Decimal("7"), Decimal("0.57")))
    broker.holdings.append(_position("MSFT", Decimal("2"), Decimal("100"), Decimal("200")))
    _signal(tmp_path, "buy-gnw.json", ticker="GNW", source="scan")
    _signal(tmp_path, "buy-lmt.json", ticker="LMT", source="scan")
    config = make_config(
        live_trading=True,
        approved_signal_sources=("scan",),
        sell_only_tickers=("GNW",),
    )
    run_cycle(config, broker, Paths(tmp_path), MONDAY)
    sells = [intent for intent in broker.placed if intent.side == "SELL"]
    buys = [intent for intent in broker.placed if intent.side == "BUY"]
    assert [(intent.symbol, str(intent.quantity), intent.reason) for intent in sells] == [
        ("GNW", "1", "take_profit")
    ]
    assert [intent.symbol for intent in buys] == ["LMT"]
    assert "MSFT" not in {intent.symbol for intent in broker.placed}
    assert "sell only" in _reasons(tmp_path)
    saved = json.loads((tmp_path / "logs" / "swing_state.json").read_text(encoding="utf-8"))
    assert "GNW" not in saved["opened"]
    assert "MSFT" not in saved["opened"]
    assert broker.quote_calls == [["AAPL", "GNW", "LMT", "NVDA", "RTX"]]
    assert broker.bar_calls == [["NVDA", "AAPL", "RTX", "LMT"]]


def test_foreign_holdings_do_not_use_a_position_slot(tmp_path: Path) -> None:
    broker = FakeBroker()
    broker.prices["LMT"] = Decimal("20")
    for symbol, price in (("MSFT", "100"), ("AMD", "80"), ("BA", "150")):
        broker.holdings.append(_position(symbol, Decimal("1"), Decimal(price), Decimal("0")))
    _signal(tmp_path, "a.json", ticker="LMT", source="scan")
    run_cycle(
        make_config(live_trading=True, approved_signal_sources=("scan",)),
        broker,
        Paths(tmp_path),
        MONDAY,
    )
    assert [intent.symbol for intent in broker.placed] == ["LMT"]


def test_rate_limit_retries_then_continues(tmp_path: Path) -> None:
    from swing_bot.broker import RateGate, limited_call

    clock = _Clock()
    gate = RateGate(clock.sleep, clock.time)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise BrokerError("HTTP Status: 429, Code: TOO_MANY_REQUESTS")
        return "ok"

    assert limited_call(flaky, bucket="positions", gate=gate) == "ok"
    assert calls["n"] == 3
    assert 1 in clock.slept and 2 in clock.slept

    clock.slept.clear()
    limited_call(lambda: "a", bucket="quotes", gate=gate)
    limited_call(lambda: "b", bucket="quotes", gate=gate)
    assert len(clock.slept) == 1
    assert abs(clock.slept[0] - 0.21) < 1e-9

    class Limited(FakeBroker):
        def positions(self, account_id: str):
            raise BrokerError("HTTP Status: 429, Code: TOO_MANY_REQUESTS")

    _signal(tmp_path, "a.json", source="scan")
    run_cycle(make_config(approved_signal_sources=("scan",)), Limited(), Paths(tmp_path), MONDAY)
    assert (tmp_path / "signals" / "inbox" / "a.json").is_file()
    assert "429" in (tmp_path / "logs" / "swing_bot.log").read_text(encoding="utf-8")


def test_goal_line_does_not_change_orders(tmp_path: Path) -> None:
    from swing_bot.config import Goal

    def run(root: Path, goal: Goal | None):
        broker = FakeBroker()
        broker.equity = Decimal("12500")
        broker.prices.update({"AAPL": Decimal("103"), "GNW": Decimal("7.57"), "LMT": Decimal("20"), "MSFT": Decimal("200")})
        broker.holdings.append(_position("AAPL", Decimal("1"), Decimal("100"), Decimal("3")))
        broker.holdings.append(_position("GNW", Decimal("1"), Decimal("7"), Decimal("0.57")))
        broker.holdings.append(_position("MSFT", Decimal("1"), Decimal("100"), Decimal("100")))
        _signal(root, "lmt.json", ticker="LMT", source="scan")
        paths = Paths(root)
        save_state(paths.state_path, {**_empty(), "opened": {"AAPL": "2026-12-07"}})
        run_cycle(
            make_config(
                live_trading=False,
                approved_signal_sources=("scan",),
                sell_only_tickers=("GNW",),
                goal=goal,
            ),
            broker,
            paths,
            MONDAY,
        )
        orders = [
            (row["symbol"], row["side"], row["qty"], row["reason"])
            for row in _read(paths.orders_log)
        ]
        live = json.loads(paths.state_path.read_text(encoding="utf-8"))
        assert live.get("goal_start_equity") is None
        dry = paths.dry_state_path
        start = json.loads(dry.read_text(encoding="utf-8")).get("goal_start_equity") if dry.is_file() else None
        return orders, start

    goal = Goal(Decimal("25000"), date(2026, 12, 7), date(2027, 3, 7))
    without, start_without = run(tmp_path / "plain", None)
    with_goal, start_with = run(tmp_path / "goal", goal)
    assert without == with_goal
    assert ("GNW", "SELL", "1", "take_profit") in without
    assert ("LMT", "BUY", "2", "signal:scan") in without
    assert start_without is None
    assert start_with == "12500.00"

    summary = FakeBroker()
    summary.equity = Decimal("12500")
    root = tmp_path / "eod"
    paths = Paths(root)
    save_state(paths.state_path, {**_empty(), "goal_start_equity": "10000.00"})
    run_cycle(
        make_config(goal=goal),
        summary,
        paths,
        datetime(2026, 12, 7, 16, 5, tzinfo=NY),
    )
    notes = [row["text"] for row in _read(paths.notify_log)]
    assert notes[0].startswith("EOD ")
    assert notes[1] == "GOAL equity=12500.00 progress=16.7% days=90 need=0.77%/day"


def test_scheduler_uses_the_nyse_clock(tmp_path: Path) -> None:
    from swing_bot.calendar import plan
    from swing_bot.cycle import run_forever

    assert plan(datetime(2026, 12, 7, 8, 0, tzinfo=NY)) == (
        "sleep",
        datetime(2026, 12, 7, 9, 0, tzinfo=NY),
    )
    assert plan(datetime(2026, 12, 7, 9, 5, tzinfo=NY)) == (
        "premarket",
        datetime(2026, 12, 7, 9, 30, tzinfo=NY),
    )
    assert plan(MONDAY) == ("session", datetime(2026, 12, 7, 16, 0, tzinfo=NY))
    assert plan(datetime(2026, 12, 7, 16, 5, tzinfo=NY)) == (
        "after_close",
        datetime(2026, 12, 8, 9, 0, tzinfo=NY),
    )
    assert plan(datetime(2026, 12, 5, 11, 0, tzinfo=NY)) == (
        "sleep",
        datetime(2026, 12, 7, 9, 0, tzinfo=NY),
    )
    assert plan(datetime(2026, 7, 3, 10, 0, tzinfo=NY)) == (
        "sleep",
        datetime(2026, 7, 6, 9, 0, tzinfo=NY),
    )
    assert plan(datetime(2026, 12, 24, 12, 0, tzinfo=NY)) == (
        "session",
        datetime(2026, 12, 24, 13, 0, tzinfo=NY),
    )
    assert plan(datetime(2026, 12, 24, 13, 5, tzinfo=NY)) == (
        "after_close",
        datetime(2026, 12, 28, 9, 0, tzinfo=NY),
    )

    broker = FakeBroker()
    for symbol in ("NVDA", "AAPL", "RTX", "LMT", "GNW"):
        broker.prices[symbol] = Decimal("10")
        broker.previous_closes[symbol] = Decimal("9.50")
    _signal(tmp_path, "held.json", source="scan")
    _signal(tmp_path, "egg.json", source="dr-eggbot")
    slept: list[float] = []
    run_forever(
        make_config(live_trading=True, approved_signal_sources=("scan",), sell_only_tickers=("GNW",)),
        broker,
        Paths(tmp_path),
        clock=lambda: datetime(2026, 12, 7, 9, 5, tzinfo=NY),
        sleep=slept.append,
        max_loops=1,
    )
    assert broker.placed == []
    assert (tmp_path / "signals" / "inbox" / "held.json").is_file()
    assert (tmp_path / "signals" / "processed" / "egg.json").is_file()
    assert broker.premarket_calls == [["AAPL", "GNW", "LMT", "NVDA", "RTX"]]
    events = [row["event"] for row in _read(tmp_path / "logs" / "swing_bot.log")]
    assert "premarket_wake" in events
    assert "premarket" in events
    assert slept == [60]

    weekend = tmp_path / "weekend"
    run_forever(
        make_config(),
        FakeBroker(),
        Paths(weekend),
        clock=lambda: datetime(2026, 12, 5, 11, 0, tzinfo=NY),
        sleep=lambda seconds: None,
        max_loops=1,
    )
    weekend_events = [row["event"] for row in _read(weekend / "logs" / "swing_bot.log")]
    assert weekend_events == ["market_closed_sleep"]


def test_pause_during_overnight_sleep_still_catches_the_open(tmp_path: Path) -> None:
    from swing_bot.cycle import run_forever

    now = datetime(2026, 12, 8, 8, 0, tzinfo=NY)
    jumped = False

    def clock() -> datetime:
        return now

    def sleep(seconds: float) -> None:
        nonlocal now, jumped
        assert seconds <= 60
        if not jumped:
            now += timedelta(hours=2)
            jumped = True
        else:
            now += timedelta(seconds=seconds)

    broker = FakeBroker()
    for symbol in ("NVDA", "AAPL", "RTX", "LMT", "GNW"):
        broker.prices[symbol] = Decimal("10")
        broker.previous_closes[symbol] = Decimal("9.50")
    run_forever(
        make_config(live_trading=True, sell_only_tickers=("GNW",)),
        broker,
        Paths(tmp_path),
        clock=clock,
        sleep=sleep,
        max_loops=3,
    )
    events = [row["event"] for row in _read(tmp_path / "logs" / "swing_bot.log")]
    assert events.count("premarket_wake") == 1
    assert broker.premarket_calls
    assert broker.quote_calls
    assert now >= datetime(2026, 12, 8, 10, 0, tzinfo=NY)


def test_redact_and_balance_summary() -> None:
    assert redact("denied secret-xyz", ("secret-xyz",)) == "denied ***"
    assert balance_summary({"data": {"cash_balance": "5"}}) == "cash_balance=5"
    assert balance_summary(["nope"]) == "balance=ok"


def make_config(**overrides) -> Config:
    strategy = Strategy(
        ema_period=9,
        bar_minutes=3,
        check_interval_minutes=3,
        source="ema_vwap",
        stop_loss_pct=Decimal("3"),
        max_hold_days=10,
    )
    values = {
        "max_dollars_per_trade": Decimal("50"),
        "max_open_positions": 3,
        "max_daily_loss": Decimal("50"),
        "max_trades_per_day": 2,
        "take_profit_pct": Decimal("3"),
        "allowed_tickers": ("NVDA", "AAPL", "RTX", "LMT"),
        "allow_naked_short_options": False,
        "live_trading": False,
        "approved_signal_sources": (),
        "strategy": strategy,
    }
    values.update(overrides)
    return Config(**values)


def _signal(root: Path, name: str, **overrides) -> None:
    inbox = root / "signals" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    body = {
        "source": "scan",
        "ticker": "AAPL",
        "side": "buy",
        "instrument": "stock",
        "strike": None,
        "expiry": None,
        "entry": 20,
        "stop": 19,
        "target": 22,
        "confidence": 0.5,
        "time": "2026-12-07T15:00:00Z",
    }
    body.update(overrides)
    (inbox / name).write_text(json.dumps(body), encoding="utf-8")


def _position(symbol: str, qty: Decimal, cost: Decimal, unrealized: Decimal) -> Position:
    return Position(symbol, qty, cost, cost, unrealized, "EQUITY")


def _empty() -> dict:
    from swing_bot.journal import empty_state

    return empty_state()


def _cross_up_bars():
    from swing_bot.bars import Bar

    start = datetime(2026, 12, 7, 9, 30, tzinfo=NY)
    bars = [
        Bar(
            start + timedelta(minutes=3 * index),
            Decimal("100"),
            Decimal("100"),
            Decimal("100"),
            Decimal("100"),
            Decimal("100"),
        )
        for index in range(9)
    ]
    bars.append(
        Bar(
            start + timedelta(minutes=27),
            Decimal("110"),
            Decimal("110"),
            Decimal("110"),
            Decimal("110"),
            Decimal("1"),
        )
    )
    return bars


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _reasons(root: Path) -> list[str]:
    return [str(row.get("reason")) for row in _read(root / "logs" / "swing_bot.log")]


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class FakeBroker:
    fractional_shares = True

    def __init__(self) -> None:
        self.holdings: list[Position] = []
        self.orders: list[WorkingOrder] = []
        self.prices: dict[str, Decimal] = {}
        self.closes: dict[str, list[Decimal]] = {}
        self.bars: dict[str, list] = {}
        self.placed: list[OrderIntent] = []
        self.cancelled: list[str] = []
        self.quote_calls: list[list[str]] = []
        self.bar_calls: list[list[str]] = []
        self.premarket_calls: list[list[str]] = []
        self.previous_closes: dict[str, Decimal] = {}
        self.equity = Decimal("10000")

    def accounts(self):
        return [Account("acct-1", "CASH")]

    def balance(self, account_id: str):
        return {"total_net_liquidation_value": str(self.equity), "buying_power": "1000"}

    def positions(self, account_id: str):
        return list(self.holdings)

    def open_orders(self, account_id: str):
        return [order for order in self.orders if order.status in {"PENDING", "SUBMITTED", "PARTIAL_FILLED"}]

    def quotes(self, symbols: list[str]):
        self.quote_calls.append(list(symbols))
        return {symbol: self.prices[symbol] for symbol in symbols if symbol in self.prices}

    def premarket_quotes(self, symbols: list[str]):
        self.premarket_calls.append(list(symbols))
        found = {}
        for symbol in symbols:
            if symbol in self.prices:
                found[symbol] = (self.prices[symbol], self.previous_closes.get(symbol))
        return found

    def session_bars(self, symbols: list[str], now: datetime):
        self.bar_calls.append(list(symbols))
        return {symbol: list(self.bars.get(symbol, [])) for symbol in symbols}

    def daily_closes(self, symbols: list[str], count: int):
        self.bar_calls.append(list(symbols))
        return {symbol: list(self.closes.get(symbol, []))[-count:] for symbol in symbols}

    def place(self, account_id: str, intent: OrderIntent) -> Placement:
        self.placed.append(intent)
        price = self.prices.get(intent.symbol, intent.limit_price)
        status = "SUBMITTED"
        fill = None
        quantity = intent.quantity
        if intent.order_type == "MARKET" or intent.entrust_type == "AMOUNT":
            status = "FILLED"
            fill = price
            if intent.entrust_type == "AMOUNT" and intent.cash_amount is not None and price > 0:
                quantity = (intent.cash_amount / price).quantize(Decimal("0.00001"), rounding=ROUND_DOWN)
        elif intent.side == "BUY" and price <= intent.limit_price:
            status = "FILLED"
            fill = price
        elif intent.side == "SELL" and price >= intent.limit_price:
            status = "FILLED"
            fill = price
        self.orders.append(
            WorkingOrder(
                intent.client_order_id,
                f"ord-{len(self.placed)}",
                intent.symbol,
                intent.side,
                status,
                quantity,
                fill,
                intent.limit_price,
            )
        )
        if status == "FILLED" and intent.side == "BUY":
            self.holdings.append(Position(intent.symbol, quantity, fill or price, fill or price, Decimal("0"), "EQUITY"))
        if status == "FILLED" and intent.side == "SELL":
            self.holdings = [position for position in self.holdings if position.symbol != intent.symbol]
        return Placement(intent.client_order_id, f"ord-{len(self.placed)}", status, fill, quantity if fill else None)

    def cancel(self, account_id: str, client_order_id: str) -> None:
        self.cancelled.append(client_order_id)
        self.orders = [
            replace(order, status="CANCELLED") if order.client_order_id == client_order_id else order
            for order in self.orders
        ]

    def order(self, account_id: str, client_order_id: str):
        for order in self.orders:
            if order.client_order_id == client_order_id:
                return order
        return None
