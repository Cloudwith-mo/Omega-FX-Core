from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from omega.config.loader import load_config
from omega.config.schema import CoreConfig
from omega.execution.mt5_executor import MT5Executor
from omega.execution.orders import OrderIntent, OrderSide, OrderStatus
from omega.ftmo_governor import FTMOGovernor
from omega.market.mt5 import MT5MarketDataProvider
from omega.strategies.types import get_pip_size
from omega.util.ids import new_id


def run_smoke_exec(
    *,
    config_path: str,
    market_source: str | None,
    dry_run: bool | None,
    trade_enabled: bool | None,
    symbol: str | None,
    side: str | None,
    volume: float | None,
    sl_pips: float | None,
    risk_pct: float | None,
    one_trade: bool,
    repeat_intent: int,
    restart_between: bool,
) -> dict[str, Any]:
    if not one_trade:
        return _fail("one_trade_required", "pass --one-trade to execute a real order")
    if repeat_intent < 1:
        return _fail("repeat_invalid", "--repeat-intent must be >= 1")

    config = load_config(config_path)
    _apply_overrides(config, market_source, dry_run, trade_enabled)

    if config.runtime.market_source != "mt5":
        return _fail(
            "market_source_invalid",
            "runtime.market_source must be mt5 for smoke-exec",
        )
    if config.runtime.dry_run or config.execution.mode != "mt5":
        return _fail("execution_disabled", "set runtime.dry_run=false and execution.mode=mt5")
    if not config.trading.enabled or not config.runtime.armed:
        return _fail("trading_disabled", "set trading.enabled=true and runtime.armed=true")

    symbols = _market_symbols(config)
    target_symbol = (symbol or (symbols[0] if symbols else "EURUSD")).upper()
    now = datetime.now(timezone.utc)

    try:
        provider = MT5MarketDataProvider([target_symbol], max_tick_age_sec=config.execution.max_tick_age_sec)
        snapshot = provider.get_snapshot()
    except Exception as exc:  # pragma: no cover - environment dependent
        return _fail("mt5_feed_failed", str(exc))
    tick_status = snapshot.tick_status.get(target_symbol)
    if tick_status != "ok":
        return _fail("tick_unavailable", f"tick_status {target_symbol}: {tick_status}")

    snap = snapshot.symbols.get(target_symbol)
    if snap is None:
        return _fail("symbol_snapshot_missing", f"missing snapshot for {target_symbol}")

    order_side = OrderSide.BUY if (side or "buy").lower() == "buy" else OrderSide.SELL
    entry = snap.ask if order_side == OrderSide.BUY else snap.bid
    pip_size = get_pip_size(target_symbol)
    spread = (snap.ask - snap.bid) if snap.ask and snap.bid else 0.0
    spread_pips = spread / pip_size if pip_size > 0 else 0.0
    min_stop = config.risk.min_stop_pips_by_symbol.get(target_symbol, 5.0)
    min_multiple = config.risk.min_sl_spread_multiple
    if sl_pips is None:
        sl_pips_value = max(min_stop, spread_pips * min_multiple, 12.0)
    else:
        sl_pips_value = max(sl_pips, min_stop, spread_pips * min_multiple)
    if sl_pips_value <= 0:
        return _fail("sl_pips_invalid", "sl_pips must be > 0")
    stop_distance = sl_pips_value * pip_size
    stop_loss = entry - stop_distance if order_side == OrderSide.BUY else entry + stop_distance

    take_profit = None
    if config.risk.tp_policy == "rr_fixed":
        take_profit = entry + (stop_distance * config.risk.rr_multiple) if order_side == OrderSide.BUY else entry - (stop_distance * config.risk.rr_multiple)

    risk_fraction = risk_pct if risk_pct is not None else config.risk.r_per_trade_pct
    risk_amount = config.risk.account_equity * risk_fraction
    pip_value = _pip_value_per_lot(target_symbol, entry)
    if risk_amount <= 0 or pip_value <= 0:
        return _fail("risk_invalid", "risk config must be > 0")
    if volume is None:
        volume = risk_amount / (sl_pips_value * pip_value)

    base_intent_id = new_id("intent")
    intent = OrderIntent(
        symbol=target_symbol,
        side=order_side,
        quantity=volume,
        entry_type="market",
        stop_loss=stop_loss,
        take_profit=take_profit,
        tags={"edge_id": "smoke", "strategy_id": "smoke_exec", "timeframe": "M1", "session_id": "smoke"},
        group_id="smoke",
        intent_id=base_intent_id,
        idempotency_key=base_intent_id,
    )

    governor = FTMOGovernor(config)
    decision = governor.evaluate([intent], snapshot, now)
    if decision.disarm_reason:
        return _fail("ftmo_disarm", decision.disarm_reason, extra={"prop_status": decision.status})

    events: list[dict[str, Any]] = []
    order_send_successes = 0
    executor_disarm = None
    executor = None
    for _ in range(repeat_intent):
        try:
            if restart_between or executor is None:
                executor = MT5Executor(config)
            submitted = executor.submit_intents([intent])
            executor_disarm = executor.disarm_reason
        except Exception as exc:  # pragma: no cover - environment dependent
            return _fail("mt5_executor_failed", str(exc))
        event = submitted[0] if submitted else None
        event_payload = _event_dict(event)
        if event_payload:
            check_details = executor.last_check_details if executor else None
            if check_details:
                event_payload["order_check"] = check_details
            events.append(event_payload)
            if event_payload.get("status") == OrderStatus.SUBMITTED.value:
                order_send_successes += 1

    if repeat_intent > 1 and order_send_successes > 1:
        return _fail("idempotency_failed", "multiple attempts detected", extra={"events": events})

    return {
        "ok": True,
        "intent_id": intent.intent_id,
        "symbol": target_symbol,
        "side": intent.side.value,
        "entry": entry,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "volume": volume,
        "sl_pips_used": sl_pips_value,
        "spread_pips": spread_pips,
        "events": events,
        "order_send_successes": order_send_successes,
        "executor_disarm_reason": executor_disarm,
        "prop_status": decision.status,
    }


def _event_dict(event) -> dict[str, Any] | None:
    if event is None:
        return None
    payload = {"intent_id": event.intent_id, "status": event.status.value, "reason": event.reason}
    if event.details:
        payload["details"] = event.details
    return payload


def _fail(code: str, message: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = {"ok": False, "error": code, "message": message, "exit_code": 2}
    if extra:
        payload.update(extra)
    return payload


def _apply_overrides(
    config: CoreConfig,
    market_source: str | None,
    dry_run: bool | None,
    trade_enabled: bool | None,
) -> None:
    if market_source:
        config.runtime.market_source = market_source
    if dry_run is not None:
        config.runtime.dry_run = dry_run
        config.execution.mode = "dry_run" if dry_run else "mt5"
    if trade_enabled is not None:
        config.trading.enabled = trade_enabled
        if trade_enabled:
            config.runtime.armed = True


def _market_symbols(config: CoreConfig) -> list[str]:
    symbols: list[str] = []
    if config.edges.curry.enabled:
        symbols.extend(config.edges.curry.symbols)
    if config.edges.klay.enabled:
        symbols.extend(config.edges.klay.symbols)
    if config.edges.westbrook.enabled:
        symbols.extend(config.edges.westbrook.symbols)
    if not symbols:
        symbols = config.market.symbols or ["EURUSD"]
    return sorted({sym.upper() for sym in symbols})


def _pip_value_per_lot(symbol: str, price: float) -> float:
    sym = (symbol or "").upper().strip()
    if len(sym) == 6 and sym.isalpha():
        pip_size = get_pip_size(sym)
        pip_value_quote = pip_size * 100000.0
        base = sym[:3]
        quote = sym[3:]
        if quote == "USD":
            return pip_value_quote
        if base == "USD":
            return pip_value_quote / price if price else pip_value_quote
        return pip_value_quote / price if price else pip_value_quote
    return 1.0
