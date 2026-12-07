from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from swing_bot.broker import Broker, BrokerError
from swing_bot.calendar import as_ny, calendar_gap, in_session, is_trading_day
from swing_bot.config import Config, Paths
from swing_bot.journal import (
    append_jsonl,
    cycle_lock,
    dec,
    eod_path,
    empty_state,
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
from swing_bot.strategy import entry_setup, exit_reason

OPEN_BUY = "BUY"
OPEN_SELL = "SELL"


def run_cycle(config: Config, broker: Broker, paths: Paths, now: datetime) -> None:
    paths.logs.mkdir(parents=True, exist_ok=True)
    try:
        with cycle_lock(paths.logs / "swing_bot.lock"):
            _run_locked(config, broker, paths, now)
    except BlockingIOError:
        _event(paths, now, {"event": "locked", "reason": "another swing_bot is running"})


def _run_locked(config: Config, broker: Broker, paths: Paths, now: datetime) -> None:
    state, corrupt = load_state(paths.state_path)
    if corrupt:
        _event(paths, now, {"event": "state_reset", "reason": "ledger was not json"})
        state = empty_state()
    ny = as_ny(now)
    day = ny.date()
    if not in_session(now):
        if is_trading_day(day) and ny.timetz().replace(tzinfo=None) >= _close(day):
            _summary(config, broker, paths, state, now, day)
        elif not is_trading_day(day):
            gap = calendar_gap(day)
            _event(
                paths,
                now,
                {"event": "closed", "reason": gap or "outside the NYSE session"},
            )
        save_state(paths.state_path, state)
        return

    try:
        account_id = _account_id(broker)
        positions = broker.positions(account_id)
        working = broker.open_orders(account_id)
        symbols = _symbols(config, positions)
        prices = broker.quotes(symbols)
        closes = broker.daily_closes(symbols, config.strategy.sma_slow)
    except BrokerError as exc:
        _event(paths, now, {"event": "broker_error", "error": str(exc)})
        save_state(paths.state_path, state)
        raise

    _reconcile(config, broker, paths, state, now, account_id, positions)
    positions = broker.positions(account_id)
    working = broker.open_orders(account_id)
    _remember_opens(state, positions, day)
    _exits(config, broker, paths, state, now, day, account_id, positions, working, prices)
    positions = broker.positions(account_id)
    working = broker.open_orders(account_id)
    halted = _apply_halt(config, broker, paths, state, now, day, account_id, positions, working)
    _inbox(config, broker, paths, state, now, day, account_id, positions, working, prices, halted)
    if not halted:
        positions = broker.positions(account_id)
        working = broker.open_orders(account_id)
        _strategy_entries(
            config, broker, paths, state, now, day, account_id, positions, working, prices, closes
        )
    save_state(paths.state_path, state)


def _account_id(broker: Broker) -> str:
    accounts = broker.accounts()
    if not accounts:
        raise BrokerError("account list is empty")
    return accounts[0].account_id


def _symbols(config: Config, positions: list[Position]) -> list[str]:
    names = set(config.allowed_tickers)
    names.update(position.symbol for position in positions if position.quantity != 0)
    return sorted(names)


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
            quantity=found.filled_quantity or dec(meta.get("qty")),
            limit_price=dec(meta.get("limit_price")),
            order_id=found.order_id,
            fill_price=found.filled_price,
            cost=cost,
            client_order_id=client_order_id,
            reason=str(meta.get("reason") or "fill"),
        )
        state["pending"].pop(client_order_id, None)


def _exits(config, broker, paths, state, now, day, account_id, positions, working, prices) -> None:
    sells = {order.symbol for order in working if order.side == OPEN_SELL}
    done = set(state["exit_done"].get(day.isoformat(), []))
    for position in positions:
        if position.quantity <= 0 or position.instrument not in {"", "EQUITY", "STOCK"}:
            continue
        if position.symbol in sells or position.symbol in done:
            continue
        price = prices.get(position.symbol, position.last_price)
        opened = state["opened"].get(position.symbol)
        if not opened:
            continue
        reason = exit_reason(
            price,
            position.cost_price,
            _parse_day(opened),
            day,
            config.take_profit_pct,
            config.strategy,
        )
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
    for order in working:
        if order.side != OPEN_BUY or order.client_order_id in state["cancels"]:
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
        reason = _entry_block(config, state, day, positions, working, ticker, prices.get(ticker), halted)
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
    config, broker, paths, state, now, day, account_id, positions, working, prices, closes
) -> None:
    source = config.strategy.source
    seen = set(state["noted"].get(day.isoformat(), []))
    for ticker in config.allowed_tickers:
        price = prices.get(ticker)
        if price is None or not entry_setup(closes.get(ticker, []), price, config.strategy):
            continue
        if ticker in seen:
            continue
        block = _entry_block(config, state, day, positions, working, ticker, price, False)
        if block is not None:
            _event(paths, now, {"event": "strategy", "ticker": ticker, "result": "skipped", "reason": block})
            _note_seen(state, day, ticker)
            continue
        if source not in config.approved_signal_sources:
            _event(
                paths,
                now,
                {"event": "strategy", "ticker": ticker, "result": "skipped", "reason": "source not approved"},
            )
            _note_seen(state, day, ticker)
            continue
        sized = size_buy(price, config.max_dollars_per_trade, broker.fractional_shares)
        if isinstance(sized, str):
            _event(paths, now, {"event": "strategy", "ticker": ticker, "result": "skipped", "reason": sized})
            _note_seen(state, day, ticker)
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


def _entry_block(config, state, day, positions, working, ticker, price, halted: bool) -> str | None:
    if halted:
        return "daily loss halt"
    if price is None:
        return "no quote"
    if ticker in set(state["entries"].get(day.isoformat(), [])):
        return "already entered today"
    if any(position.symbol == ticker and position.quantity > 0 for position in positions):
        return "already in position"
    if any(order.symbol == ticker and order.side == OPEN_BUY for order in working):
        return "entry order working"
    if _slots(positions, working) >= config.max_open_positions:
        return "max open positions"
    return None


def _slots(positions: list[Position], working: list[WorkingOrder]) -> int:
    held = {position.symbol for position in positions if position.quantity != 0}
    buys = {order.symbol for order in working if order.side == OPEN_BUY}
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
        raise
    pnl = _day_pnl(state, day, positions)
    halted = halt_path(paths.logs, day).is_file()
    trades = int(state["trade_counts"].get(day.isoformat(), 0))
    text = (
        f"EOD trades={trades} pnl={money(pnl)} open={len(positions)} "
        f"halt={'yes' if halted else 'no'}"
    )
    append_jsonl(paths.notify_log, {"text": text})
    write_marker(marker, text + "\n")
    _event(paths, now, {"event": "eod", "text": text})


def _day_pnl(state, day, positions: list[Position]) -> Decimal:
    realized = dec(state["realized"].get(day.isoformat()))
    unrealized = sum(
        (position.unrealized_pnl for position in positions if position.quantity != 0),
        Decimal("0"),
    )
    return realized + unrealized


def _remember_opens(state, positions, day) -> None:
    held = {position.symbol for position in positions if position.quantity > 0}
    for symbol in list(state["opened"]):
        if symbol not in held:
            state["opened"].pop(symbol, None)
    for position in positions:
        if position.quantity > 0 and position.symbol not in state["opened"]:
            state["opened"][position.symbol] = day.isoformat()


def _note_seen(state, day, ticker: str) -> None:
    key = day.isoformat()
    current = list(state["noted"].get(key, []))
    if ticker not in current:
        current.append(ticker)
    state["noted"][key] = current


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


def _num(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
