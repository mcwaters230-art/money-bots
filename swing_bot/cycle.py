from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from swing_bot.broker import Broker, BrokerError, is_rate_limit, net_liquidation
from swing_bot.calendar import (
    PREMARKET,
    as_ny,
    calendar_gap,
    close_time,
    in_session,
    is_trading_day,
    plan,
    session_wake,
)
from swing_bot.config import Config, Paths
from swing_bot.goal import goal_text
from swing_bot.journal import (
    append_jsonl,
    cycle_lock,
    dec,
    eod_path,
    empty_state,
    entries_placed,
    halt_path,
    load_state,
    money,
    save_state,
    stamp,
    write_marker,
)
from swing_bot.models import OrderIntent, Position, WorkingOrder
from swing_bot.signals import load_signal, move_signal, screen_signal
from swing_bot.sizing import size_buy
from swing_bot.strategy import IndicatorView, evaluate, opposite_cross, price_exit

OPEN_BUY = "BUY"
OPEN_SELL = "SELL"


def run_cycle(config: Config, broker: Broker, paths: Paths, now: datetime) -> None:
    paths.logs.mkdir(parents=True, exist_ok=True)
    try:
        with cycle_lock(paths.logs / "swing_bot.lock"):
            _run_locked(config, broker, paths, now)
    except BlockingIOError:
        _event(paths, now, {"event": "locked", "reason": "another swing_bot is running"})


def _ledger_io(config: Config, paths: Paths) -> tuple[Path, Path]:
    """Return the ledger to read and the ledger to write.

    A dry run may read the live ledger so it can see opens. It writes only
    ``swing_state.dry.json``, so ``exit_done`` from a dry ``once`` cannot
    block a later live exit.
    """
    if config.live_trading:
        return paths.state_path, paths.state_path
    if paths.dry_state_path.is_file():
        return paths.dry_state_path, paths.dry_state_path
    return paths.state_path, paths.dry_state_path


def _run_locked(config: Config, broker: Broker, paths: Paths, now: datetime) -> None:
    load_path, save_path = _ledger_io(config, paths)
    state, corrupt = load_state(load_path)
    if corrupt:
        _event(paths, now, {"event": "state_reset", "reason": "ledger was not json"})
        state = empty_state()
    ny = as_ny(now)
    day = ny.date()
    if not in_session(now):
        if is_trading_day(day) and ny.timetz().replace(tzinfo=None) >= _close(day):
            _capture_goal(config, broker, paths, state, now)
            _summary(config, broker, paths, state, now, day)
        elif not is_trading_day(day):
            gap = calendar_gap(day)
            _event(
                paths,
                now,
                {"event": "closed", "reason": gap or "outside the NYSE session"},
            )
        save_state(save_path, state)
        return

    try:
        account_id = _account_id(broker)
        positions = broker.positions(account_id)
        working = broker.open_orders(account_id)
        prices = broker.quotes(_market_symbols(config))
        frames = broker.session_bars(list(config.allowed_tickers), now)
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc)})
        save_state(save_path, state)
        if is_rate_limit(str(exc)):
            return
        raise

    views = _indicator_views(config, frames)
    _log_indicators(paths, now, views)
    _reconcile(config, broker, paths, state, now, account_id, positions)
    positions = broker.positions(account_id)
    working = broker.open_orders(account_id)
    _sync_ledger(state, positions, set(config.allowed_tickers))
    _exits(config, broker, paths, state, now, day, account_id, positions, working, prices, views)
    positions = broker.positions(account_id)
    working = broker.open_orders(account_id)
    halted = _apply_halt(config, broker, paths, state, now, day, account_id, positions, working)
    _inbox(config, broker, paths, state, now, day, account_id, positions, working, prices, halted)
    if not halted:
        positions = broker.positions(account_id)
        working = broker.open_orders(account_id)
        _strategy_entries(
            config, broker, paths, state, now, day, account_id, positions, working, prices, views
        )
    _capture_goal(config, broker, paths, state, now)
    save_state(save_path, state)


def _account_id(broker: Broker) -> str:
    accounts = broker.accounts()
    if not accounts:
        raise BrokerError("account list is empty")
    return accounts[0].account_id


def _market_symbols(config: Config) -> list[str]:
    return sorted(set(config.allowed_tickers) | set(config.sell_only_tickers))


def _close(day):
    from swing_bot.calendar import close_time

    return close_time(day)


def _reconcile(config, broker, paths, state, now, account_id, positions) -> None:
    costs = {position.symbol: position.cost_price for position in positions}
    pending = dict(state["pending"])
    for client_order_id, meta in pending.items():
        if client_order_id in state["booked"]:
            state["pending"].pop(client_order_id, None)
            continue
        try:
            found = broker.order(account_id, client_order_id)
        except BrokerError as exc:
            _event(paths, now, {"event": "broker_error", "error": str(exc), "client_order_id": client_order_id})
            continue
        if found is None:
            continue
        if found.status in {"CANCELLED", "FAILED"}:
            state["pending"].pop(client_order_id, None)
            _event(paths, now, {"event": "order_done", "status": found.status, "symbol": found.symbol})
            continue
        if found.status != "FILLED":
            continue
        cost = dec(meta.get("cost")) if meta.get("cost") not in (None, "") else costs.get(found.symbol, Decimal("0"))
        _book_fill(
            paths,
            state,
            now,
            symbol=found.symbol,
            side=found.side,
            quantity=found.filled_quantity or found.quantity or dec(meta.get("qty")),
            limit_price=dec(meta.get("limit_price")),
            order_id=found.order_id,
            fill_price=found.filled_price,
            cost=cost,
            client_order_id=client_order_id,
            reason=str(meta.get("reason") or "fill"),
        )
        state["pending"].pop(client_order_id, None)


def _exits(config, broker, paths, state, now, day, account_id, positions, working, prices, views) -> None:
    sells = {order.symbol for order in working if order.side == OPEN_SELL}
    done = set(state["exit_done"].get(day.isoformat(), []))
    allowed = set(config.allowed_tickers)
    sell_only = set(config.sell_only_tickers)
    owned = set(state["opened"])
    for position in positions:
        if position.quantity <= 0 or position.instrument not in {"", "EQUITY", "STOCK"}:
            continue
        if position.symbol in sells or position.symbol in done:
            continue
        price = prices.get(position.symbol, position.last_price)
        if position.symbol in sell_only:
            reason = price_exit(
                price,
                position.cost_price,
                day,
                day,
                config.take_profit_pct,
                config.strategy,
            )
            if reason == "max_hold":
                reason = None
        elif position.symbol in allowed and position.symbol in owned:
            opened = state["opened"].get(position.symbol)
            if not opened:
                continue
            reason = price_exit(
                price,
                position.cost_price,
                _parse_day(opened),
                day,
                config.take_profit_pct,
                config.strategy,
            )
            if reason is None and opposite_cross(views.get(position.symbol)):
                reason = "opposite_cross"
        else:
            continue
        if reason is None:
            continue
        _submit(
            config,
            broker,
            paths,
            state,
            now,
            day,
            account_id,
            symbol=position.symbol,
            side=OPEN_SELL,
            quantity=position.quantity,
            limit_price=price,
            order_type="MARKET",
            entrust_type="QTY",
            cash_amount=None,
            reason=reason,
            cost=position.cost_price,
            positions=positions,
            working=working,
        )
        if not config.live_trading:
            done.add(position.symbol)
    state["exit_done"][day.isoformat()] = sorted(done)


def _apply_halt(config, broker, paths, state, now, day, account_id, positions, working) -> bool:
    marker = halt_path(paths.logs, day)
    pnl = _day_pnl(state, day, positions)
    breached = pnl <= -config.max_daily_loss
    if not marker.is_file() and not breached:
        return False
    if not marker.is_file():
        write_marker(marker, f"pnl {money(pnl)}\n")
        _event(paths, now, {"event": "halt", "pnl": money(pnl), "date": day.isoformat()})
    ours = set(state["pending"])
    allowed = set(config.allowed_tickers)
    for order in working:
        if order.side != OPEN_BUY or order.client_order_id in state["cancels"]:
            continue
        if order.client_order_id not in ours or order.symbol not in allowed:
            continue
        if config.live_trading:
            try:
                broker.cancel(account_id, order.client_order_id)
            except BrokerError as exc:
                _event(paths, now, {"event": "broker_error", "error": str(exc), "symbol": order.symbol})
                continue
        state["cancels"].append(order.client_order_id)
        _event(
            paths,
            now,
            {
                "event": "cancel_entry",
                "symbol": order.symbol,
                "client_order_id": order.client_order_id,
                "dry_run": not config.live_trading,
            },
        )
    return True


def _inbox(config, broker, paths, state, now, day, account_id, positions, working, prices, halted: bool) -> None:
    paths.inbox.mkdir(parents=True, exist_ok=True)
    for path in sorted(paths.inbox.glob("*.json")):
        loaded = load_signal(path)
        if isinstance(loaded, str):
            move_signal(path, paths.rejected)
            _event(paths, now, {"event": "signal", "file": path.name, "result": "rejected", "reason": loaded})
            continue
        screened = screen_signal(loaded, config)
        if isinstance(screened, str):
            move_signal(path, paths.rejected)
            _event(
                paths,
                now,
                {"event": "signal", "file": path.name, "result": "rejected", "reason": screened},
            )
            continue
        source, ticker = screened.source, screened.ticker
        if ticker in config.sell_only_tickers:
            move_signal(path, paths.rejected)
            _event(
                paths,
                now,
                {"event": "signal", "file": path.name, "ticker": ticker, "result": "rejected", "reason": "sell only"},
            )
            continue
        reason = _entry_block(
            config, state, day, positions, working, ticker, prices.get(ticker), halted, paths
        )
        if reason is not None:
            move_signal(path, paths.rejected)
            _event(
                paths,
                now,
                {"event": "signal", "file": path.name, "ticker": ticker, "result": "rejected", "reason": reason},
            )
            continue
        if source not in config.approved_signal_sources:
            move_signal(path, paths.processed)
            _event(
                paths,
                now,
                {
                    "event": "signal",
                    "file": path.name,
                    "ticker": ticker,
                    "result": "processed",
                    "reason": "source not approved",
                },
            )
            continue
        sized = size_buy(prices[ticker], config.max_dollars_per_trade, broker.fractional_shares)
        if isinstance(sized, str):
            skip = sized
            size = None
        else:
            skip = None
            size = sized
        if size is None:
            move_signal(path, paths.rejected)
            _event(
                paths,
                now,
                {"event": "signal", "file": path.name, "ticker": ticker, "result": "rejected", "reason": skip},
            )
            continue
        placed = _submit(
            config,
            broker,
            paths,
            state,
            now,
            day,
            account_id,
            symbol=ticker,
            side=OPEN_BUY,
            quantity=size.quantity,
            limit_price=size.limit_price,
            order_type=size.order_type,
            entrust_type=size.entrust_type,
            cash_amount=size.cash_amount,
            reason=f"signal:{source}",
            cost=None,
            positions=positions,
            working=working,
        )
        move_signal(path, paths.processed if placed else paths.rejected)
        if placed:
            _note_entry(state, day, ticker)
            _note_planned(working, ticker)


def _strategy_entries(
    config, broker, paths, state, now, day, account_id, positions, working, prices, views
) -> None:
    source = config.strategy.source
    for ticker in config.allowed_tickers:
        view = views.get(ticker)
        if view is None or view.signal != "cross_up" or view.bar_start is None:
            continue
        if _acted(state, day, ticker, view.bar_start):
            continue
        price = prices.get(ticker)
        block = _entry_block(
            config, state, day, positions, working, ticker, price, False, paths, daily_limit=False
        )
        if block is not None:
            _event(paths, now, {"event": "strategy", "ticker": ticker, "result": "skipped", "reason": block})
            continue
        if source not in config.approved_signal_sources:
            _event(
                paths,
                now,
                {"event": "strategy", "ticker": ticker, "result": "skipped", "reason": "source not approved"},
            )
            continue
        sized = size_buy(price, config.max_dollars_per_trade, broker.fractional_shares)
        if isinstance(sized, str):
            _event(paths, now, {"event": "strategy", "ticker": ticker, "result": "skipped", "reason": sized})
            continue
        size = sized
        placed = _submit(
            config,
            broker,
            paths,
            state,
            now,
            day,
            account_id,
            symbol=ticker,
            side=OPEN_BUY,
            quantity=size.quantity,
            limit_price=size.limit_price,
            order_type=size.order_type,
            entrust_type=size.entrust_type,
            cash_amount=size.cash_amount,
            reason=f"strategy:{source}",
            cost=None,
            positions=positions,
            working=working,
        )
        if placed:
            _note_entry(state, day, ticker)
            _note_planned(working, ticker)
            _note_acted(state, day, ticker, view.bar_start)


def _entry_block(
    config,
    state,
    day,
    positions,
    working,
    ticker,
    price,
    halted: bool,
    paths: Paths,
    *,
    daily_limit: bool = True,
) -> str | None:
    if halted:
        return "daily loss halt"
    if ticker in config.sell_only_tickers:
        return "sell only"
    if price is None:
        return "no quote"
    if entries_placed(paths, day) >= config.max_trades_per_day:
        return "max trades per day"
    if daily_limit and ticker in set(state["entries"].get(day.isoformat(), [])):
        return "already entered today"
    if ticker in state["opened"]:
        return "already in position"
    if any(position.symbol == ticker and position.quantity > 0 for position in positions):
        return "already held"
    ours = set(state["pending"]) | {"planned"}
    if any(order.symbol == ticker and order.side == OPEN_BUY and order.client_order_id in ours for order in working):
        return "entry order working"
    if _slots(state, positions, working, set(config.allowed_tickers)) >= config.max_open_positions:
        return "max open positions"
    return None


def _slots(state, positions: list[Position], working: list[WorkingOrder], allowed: set[str]) -> int:
    owned = {symbol for symbol in state["opened"] if symbol in allowed}
    held = {position.symbol for position in positions if position.quantity > 0 and position.symbol in owned}
    ours = set(state["pending"]) | {"planned"}
    buys = {
        order.symbol
        for order in working
        if order.side == OPEN_BUY and order.symbol in allowed and order.client_order_id in ours
    }
    return len(held | buys)


def _submit(
    config,
    broker,
    paths,
    state,
    now,
    day,
    account_id,
    *,
    symbol,
    side,
    quantity,
    limit_price,
    order_type,
    entrust_type,
    cash_amount,
    reason,
    cost,
    positions,
    working,
) -> bool:
    if side == OPEN_BUY and cash_amount is not None and cash_amount > config.max_dollars_per_trade:
        return False
    if (
        side == OPEN_BUY
        and entrust_type == "QTY"
        and quantity * limit_price > config.max_dollars_per_trade
    ):
        return False
    client_order_id = uuid.uuid4().hex
    intent = OrderIntent(
        client_order_id=client_order_id,
        symbol=symbol,
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        order_type=order_type,
        entrust_type=entrust_type,
        cash_amount=cash_amount,
        reason=reason,
    )
    _order_line(
        paths,
        now,
        reason=reason,
        symbol=symbol,
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        order_id=None,
        fill_price=None,
        realized=None,
        dry_run=not config.live_trading,
        client_order_id=client_order_id,
    )
    _event(
        paths,
        now,
        {
            "event": "order",
            "reason": reason,
            "symbol": symbol,
            "side": side,
            "qty": _num(quantity),
            "limit_price": money(limit_price) if limit_price is not None else None,
            "dry_run": not config.live_trading,
        },
    )
    if not config.live_trading:
        return True
    try:
        placement = broker.place(account_id, intent)
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc), "symbol": symbol, "reason": reason})
        return False
    if placement.status == "FILLED" and placement.filled_price is not None:
        _book_fill(
            paths,
            state,
            now,
            symbol=symbol,
            side=side,
            quantity=placement.filled_quantity or quantity,
            limit_price=limit_price,
            order_id=placement.order_id,
            fill_price=placement.filled_price,
            cost=cost if cost is not None else Decimal("0"),
            client_order_id=placement.client_order_id,
            reason=reason,
        )
        return True
    state["pending"][placement.client_order_id] = {
        "symbol": symbol,
        "side": side,
        "qty": _num(quantity),
        "limit_price": money(limit_price),
        "reason": reason,
        "cost": None if cost is None else money(cost),
    }
    if side == OPEN_BUY:
        working.append(
            WorkingOrder(
                client_order_id=placement.client_order_id,
                order_id=placement.order_id,
                symbol=symbol,
                side=side,
                status=placement.status,
                quantity=quantity,
                filled_price=None,
                limit_price=limit_price,
            )
        )
    return True


def _book_fill(
    paths,
    state,
    now,
    *,
    symbol,
    side,
    quantity,
    limit_price,
    order_id,
    fill_price,
    cost,
    client_order_id,
    reason,
) -> None:
    if client_order_id in state["booked"]:
        return
    if fill_price is None:
        return
    realized = None
    if side == OPEN_SELL and cost > 0:
        realized = (fill_price - cost) * quantity
        day = as_ny(now).date().isoformat()
        current = dec(state["realized"].get(day))
        state["realized"][day] = money(current + realized)
    day = as_ny(now).date().isoformat()
    state["trade_counts"][day] = int(state["trade_counts"].get(day, 0)) + 1
    state["booked"].append(client_order_id)
    if side == OPEN_BUY:
        state["opened"][symbol] = day
    _order_line(
        paths,
        now,
        reason="fill",
        symbol=symbol,
        side=side,
        quantity=quantity,
        limit_price=limit_price,
        order_id=order_id,
        fill_price=fill_price,
        realized=realized,
        dry_run=False,
        client_order_id=client_order_id,
    )
    if side == OPEN_SELL and realized is not None:
        text = f"FILLED SELL {symbol} {_num(quantity)} @ {money(fill_price)} pnl {money(realized)}"
    else:
        text = f"FILLED {side} {symbol} {_num(quantity)} @ {money(fill_price)}"
    append_jsonl(paths.notify_log, {"text": text})


def _summary(config, broker, paths, state, now, day) -> None:
    marker = eod_path(paths.logs, day)
    if marker.is_file():
        return
    try:
        account_id = _account_id(broker)
        positions = [item for item in broker.positions(account_id) if item.quantity != 0]
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc)})
        if is_rate_limit(str(exc)):
            return
        raise
    owned = set(state.get("opened") or {})
    sell_only = set(config.sell_only_tickers)
    managed = [item for item in positions if item.symbol in owned or item.symbol in sell_only]
    pnl = _day_pnl(state, day, positions)
    halted = halt_path(paths.logs, day).is_file()
    trades = int(state["trade_counts"].get(day.isoformat(), 0))
    text = (
        f"EOD trades={trades} pnl={money(pnl)} open={len(managed)} "
        f"halt={'yes' if halted else 'no'}"
    )
    append_jsonl(paths.notify_log, {"text": text})
    notice = _goal_notice(config, broker, paths, state, now, day)
    if notice:
        append_jsonl(paths.notify_log, {"text": notice})
    write_marker(marker, text + "\n")
    _event(paths, now, {"event": "eod", "text": text})


def _day_pnl(state, day, positions: list[Position]) -> Decimal:
    realized = dec(state["realized"].get(day.isoformat()))
    owned = set(state.get("opened") or {})
    unrealized = sum(
        (
            position.unrealized_pnl
            for position in positions
            if position.quantity != 0 and position.symbol in owned
        ),
        Decimal("0"),
    )
    return realized + unrealized


def _sync_ledger(state, positions, allowed: set[str]) -> None:
    held = {position.symbol for position in positions if position.quantity > 0}
    pending_buys = {
        str(meta.get("symbol"))
        for meta in state["pending"].values()
        if isinstance(meta, dict) and str(meta.get("side", "")).upper() == "BUY"
    }
    for symbol in list(state["opened"]):
        if symbol not in allowed or (symbol not in held and symbol not in pending_buys):
            state["opened"].pop(symbol, None)


def _capture_goal(config, broker, paths, state, now) -> None:
    if config.goal is None or state.get("goal_start_equity"):
        return
    try:
        value = net_liquidation(broker.balance(_account_id(broker)))
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc)})
        return
    if value is not None:
        state["goal_start_equity"] = money(value)


def _goal_notice(config, broker, paths, state, now, day) -> str | None:
    if config.goal is None or not state.get("goal_start_equity"):
        return None
    try:
        current = net_liquidation(broker.balance(_account_id(broker)))
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc)})
        return None
    if current is None:
        return None
    return goal_text(
        current,
        dec(state["goal_start_equity"]),
        config.goal.target_equity,
        day,
        config.goal.target_date,
    )


def run_premarket(config: Config, broker: Broker, paths: Paths, now: datetime) -> None:
    """Log the pre-market gap and read the inbox. This function does not place orders."""
    paths.logs.mkdir(parents=True, exist_ok=True)
    _event(paths, now, {"event": "premarket_wake"})
    symbols = _market_symbols(config)
    try:
        snaps = broker.premarket_quotes(symbols)
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc)})
        return
    for symbol in symbols:
        quote = snaps.get(symbol)
        if quote is None or quote[1] is None or quote[1] == 0:
            _event(paths, now, {"event": "premarket", "symbol": symbol, "reason": "no previous close"})
            continue
        price, previous = quote
        gap = ((price - previous) / previous * Decimal("100")).quantize(Decimal("0.01"))
        _event(
            paths,
            now,
            {
                "event": "premarket",
                "symbol": symbol,
                "previous_close": money(previous),
                "price": money(price),
                "gap_pct": str(gap),
            },
        )
    _scan_inbox(config, paths, now)


def _scan_inbox(config: Config, paths: Paths, now: datetime) -> None:
    paths.inbox.mkdir(parents=True, exist_ok=True)
    for path in sorted(paths.inbox.glob("*.json")):
        loaded = load_signal(path)
        if isinstance(loaded, str):
            move_signal(path, paths.rejected)
            _event(paths, now, {"event": "signal", "file": path.name, "result": "rejected", "reason": loaded})
            continue
        screened = screen_signal(loaded, config)
        if isinstance(screened, str):
            move_signal(path, paths.rejected)
            _event(paths, now, {"event": "signal", "file": path.name, "result": "rejected", "reason": screened})
            continue
        ticker = screened.ticker
        if ticker in config.sell_only_tickers:
            move_signal(path, paths.rejected)
            _event(
                paths,
                now,
                {"event": "signal", "file": path.name, "ticker": ticker, "result": "rejected", "reason": "sell only"},
            )
            continue
        if screened.source not in config.approved_signal_sources:
            move_signal(path, paths.processed)
            _event(
                paths,
                now,
                {
                    "event": "signal",
                    "file": path.name,
                    "ticker": ticker,
                    "result": "processed",
                    "reason": "source not approved",
                },
            )
            continue
        _event(
            paths,
            now,
            {
                "event": "signal",
                "file": path.name,
                "ticker": ticker,
                "result": "held",
                "reason": "held until the open",
            },
        )


def run_forever(config: Config, broker: Broker, paths: Paths, *, clock, sleep, max_loops: int | None = None) -> None:
    """Stay up. Trade only from 09:30 to the cash close. Sleep from the close to 09:00.

    Sleeps are at most 60s. After each chunk the loop reads the wall clock again,
    so a suspended host cannot skip the open, or the next 3-minute bar, by
    finishing one long sleep late. In the session the wake is about 8 seconds
    after each 3-minute boundary.
    """
    loops = 0
    announced: set[str] = set()
    premarket_ran: set[date] = set()
    while max_loops is None or loops < max_loops:
        loops += 1
        now = clock()
        ny = as_ny(now)
        if _premarket_due(ny, premarket_ran):
            _keep_going(paths, now, lambda: run_premarket(config, broker, paths, now))
            premarket_ran.add(ny.date())
            now = clock()
        action, wake = plan(now)
        if action == "session":
            _keep_going(paths, now, lambda: run_cycle(config, broker, paths, now))
            _sleep_until(clock, sleep, session_wake(clock(), config.strategy.bar_minutes))
            continue
        if action == "after_close":
            _keep_going(paths, now, lambda: run_cycle(config, broker, paths, now))
        key = f"{ny.date().isoformat()}:{action}"
        if key not in announced and (action == "after_close" or not is_trading_day(ny.date())):
            announced.add(key)
            _event(
                paths,
                now,
                {"event": "market_closed_sleep", "until": wake.isoformat(), "reason": action},
            )
        _sleep_until(clock, sleep, wake)


def _keep_going(paths: Paths, now: datetime, step) -> None:
    try:
        step()
    except Exception as exc:
        _event(paths, now, {"event": "broker_error", "error": f"{exc.__class__.__name__}: {exc}"})


def _premarket_due(ny: datetime, ran: set[date]) -> bool:
    if not is_trading_day(ny.date()) or ny.date() in ran:
        return False
    current = ny.timetz().replace(tzinfo=None)
    return PREMARKET <= current < close_time(ny.date())


def _sleep_until(clock, sleep, wake: datetime) -> None:
    """Sleep until ``wake`` in pieces of at most 60s, then trust the wall clock."""
    while True:
        now = clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=wake.tzinfo)
        remaining = (wake - now).total_seconds()
        if remaining <= 0:
            return
        before = now
        sleep(min(60.0, remaining))
        after = clock()
        if after.tzinfo is None:
            after = after.replace(tzinfo=wake.tzinfo)
        if after <= before or after >= wake:
            return


def _indicator_views(config: Config, frames: dict) -> dict[str, IndicatorView]:
    return {
        symbol: evaluate(frames.get(symbol, []), config.strategy)
        for symbol in config.allowed_tickers
    }


def _log_indicators(paths: Paths, now: datetime, views: dict[str, IndicatorView]) -> None:
    for symbol, view in views.items():
        _event(
            paths,
            now,
            {
                "event": "indicator",
                "symbol": symbol,
                "close": _ind(view.close),
                "ema9": _ind(view.ema),
                "vwap": _ind(view.vwap),
                "signal": view.signal,
                "bar": None if view.bar_start is None else as_ny(view.bar_start).isoformat(),
            },
        )


def _acted(state, day, ticker: str, bar_start: datetime) -> bool:
    token = f"{ticker}|{as_ny(bar_start).isoformat()}"
    return token in set(state.get("acted", {}).get(day.isoformat(), []))


def _note_acted(state, day, ticker: str, bar_start: datetime) -> None:
    key = day.isoformat()
    token = f"{ticker}|{as_ny(bar_start).isoformat()}"
    current = list(state.setdefault("acted", {}).get(key, []))
    if token not in current:
        current.append(token)
    state["acted"][key] = current


def _note_entry(state, day, ticker: str) -> None:
    key = day.isoformat()
    current = list(state["entries"].get(key, []))
    if ticker not in current:
        current.append(ticker)
    state["entries"][key] = current


def _note_planned(working: list[WorkingOrder], ticker: str) -> None:
    if any(order.symbol == ticker and order.side == OPEN_BUY for order in working):
        return
    working.append(
        WorkingOrder(
            client_order_id="planned",
            order_id=None,
            symbol=ticker,
            side=OPEN_BUY,
            status="SUBMITTED",
            quantity=Decimal("0"),
            filled_price=None,
            limit_price=None,
        )
    )


def _order_line(
    paths,
    now,
    *,
    reason,
    symbol,
    side,
    quantity,
    limit_price,
    order_id,
    fill_price,
    realized,
    dry_run,
    client_order_id,
) -> None:
    append_jsonl(
        paths.orders_log,
        {
            "time": stamp(now),
            "reason": reason,
            "symbol": symbol,
            "side": side,
            "qty": _num(quantity),
            "limit_price": None if limit_price is None else money(limit_price),
            "order_id": order_id,
            "fill_price": None if fill_price is None else money(fill_price),
            "realized_pnl": None if realized is None else money(realized),
            "dry_run": dry_run,
            "client_order_id": client_order_id,
        },
    )


def _event(paths: Paths, now: datetime, row: dict) -> None:
    append_jsonl(paths.decision_log, {"time": stamp(now), **row})


def _parse_day(value: str):
    return datetime.strptime(value, "%Y-%m-%d").date()


def _ind(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.quantize(Decimal("0.000001")), "f")


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
