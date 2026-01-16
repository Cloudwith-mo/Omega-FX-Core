from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import math
import os
import time
from typing import Sequence

from omega.config.schema import CoreConfig
from omega.core.clock import Clock, SystemUTCClock
from omega.execution.attribution import format_comment_tags, intent_attribution, parse_comment_tags, sanitize_comment
from omega.execution.ledger import ExecutionLedger
from omega.execution.orders import OrderEvent, OrderIntent, OrderSide, OrderStatus
from omega.market.mt5_utils import initialize_mt5
from omega.strategies.types import get_pip_size


@dataclass
class _RetcodePolicy:
    success: set[int]
    retryable: set[int]
    invalid_stops: set[int]
    invalid_fill: set[int]
    fatal: set[int]


class RejectBurstTracker:
    def __init__(self, limit: int, window_sec: float) -> None:
        self._limit = max(1, limit)
        self._window_sec = max(1.0, window_sec)
        self._events: deque[float] = deque()

    def record(self, now: datetime) -> bool:
        timestamp = now.timestamp()
        cutoff = timestamp - self._window_sec
        while self._events and self._events[0] < cutoff:
            self._events.popleft()
        self._events.append(timestamp)
        return len(self._events) >= self._limit


class MT5Executor:
    def __init__(self, config: CoreConfig, clock: Clock | None = None) -> None:
        try:
            import MetaTrader5 as mt5
        except ImportError as exc:  # pragma: no cover - guarded by doctor
            raise RuntimeError("MetaTrader5 package not available") from exc

        self._mt5 = mt5
        self._config = config
        self._clock = clock or SystemUTCClock()
        self._logger = logging.getLogger("omega.exec.mt5")
        self._ledger = ExecutionLedger(config.execution.ledger_file)
        self._rejects = RejectBurstTracker(
            limit=config.execution.reject_burst_limit,
            window_sec=config.execution.reject_burst_window_sec,
        )
        self._disarm_reason: str | None = None
        self._last_check_details: dict[str, object] | None = None
        self._retcodes = _build_retcode_policy(mt5)
        self._retcode_names = _build_retcode_names(mt5)

        ok, reason, detail = initialize_mt5(mt5)
        if not ok:
            detail_text = f" ({detail})" if detail else ""
            raise RuntimeError(f"MT5 initialize failed: {reason}{detail_text}")

    @property
    def disarm_reason(self) -> str | None:
        return self._disarm_reason

    @property
    def last_check_details(self) -> dict[str, object] | None:
        return self._last_check_details

    def submit_intents(self, intents: Sequence[OrderIntent]) -> list[OrderEvent]:
        events: list[OrderEvent] = []
        now = self._clock.now()
        for intent in intents:
            if self._disarm_reason:
                events.append(_reject_event(intent, now, self._disarm_reason))
                continue
            event = self._submit_intent(intent, now)
            events.append(event)
        return events

    def flatten_omega_positions(self, dry_run: bool = False) -> dict[str, object]:
        positions = self._mt5.positions_get()
        if positions is None:
            return {"found": 0, "closed": 0, "skipped": 0, "skips": []}
        found = 0
        closed = 0
        skipped = 0
        skips: list[dict[str, object]] = []
        for position in positions:
            if not _is_omega_position(position, self._config):
                skipped += 1
                skips.append(
                    {
                        "ticket": int(position.ticket),
                        "symbol": position.symbol,
                        "reason": "non_omega",
                    }
                )
                continue
            found += 1
            if dry_run:
                skipped += 1
                skips.append(
                    {
                        "ticket": int(position.ticket),
                        "symbol": position.symbol,
                        "reason": "dry_run",
                    }
                )
                continue
            ok = self._close_position(position)
            if ok:
                closed += 1
            else:
                skipped += 1
                skips.append(
                    {
                        "ticket": int(position.ticket),
                        "symbol": position.symbol,
                        "reason": "close_failed",
                    }
                )
        return {"found": found, "closed": closed, "skipped": skipped, "skips": skips}

    def positions_summary(self) -> dict[str, object]:
        positions = self._mt5.positions_get()
        summary = {
            "open_total": 0,
            "open_pnl": 0.0,
            "by_edge": {},
            "by_symbol": {},
            "positions_unattributed_count": 0,
        }
        if positions is None:
            return summary

        ledger_entries = _load_ledger_entries(self._config.execution.ledger_file)
        ledger_by_ticket: dict[int, dict[str, object]] = {}
        ledger_by_short: dict[str, dict[str, object]] = {}
        for entry in ledger_entries:
            attr = entry.get("attribution") or {}
            ticket = _int_value(entry.get("ticket"))
            order_id = _int_value(entry.get("order_id"))
            deal_id = _int_value(entry.get("deal_id"))
            for value in (ticket, order_id, deal_id):
                if value:
                    ledger_by_ticket[value] = attr
            short_id = _short_intent_id(entry.get("intent_id"))
            if short_id and attr:
                ledger_by_short[short_id] = attr

        for position in positions:
            if not _is_omega_position(position, self._config):
                continue
            summary["open_total"] += 1
            profit = float(getattr(position, "profit", 0.0))
            summary["open_pnl"] += profit

            comment = str(getattr(position, "comment", "") or "")
            tags = parse_comment_tags(comment)
            attr = _match_position_attr(position, ledger_by_ticket, ledger_by_short, tags)
            if attr is None:
                summary["positions_unattributed_count"] += 1

            edge_id = (attr.get("edge_id") if attr else None) or tags.get("edge_id") or "unknown"
            edge_id = str(edge_id).lower()
            symbol = (attr.get("symbol") if attr else None) or getattr(position, "symbol", "") or "unknown"
            symbol = str(symbol).upper()

            by_edge = summary["by_edge"]
            by_symbol = summary["by_symbol"]
            by_edge[edge_id] = int(by_edge.get(edge_id, 0)) + 1
            by_symbol[symbol] = int(by_symbol.get(symbol, 0)) + 1

        return summary

    def _submit_intent(self, intent: OrderIntent, now: datetime) -> OrderEvent:
        self._last_check_details = None
        key = intent.idempotency_key or intent.intent_id
        if self._ledger.seen(key) or self._ledger.seen(intent.intent_id):
            return OrderEvent(
                intent_id=intent.intent_id,
                status=OrderStatus.SKIPPED,
                reason="duplicate",
                time=now,
            )

        if intent.stop_loss is None:
            self._set_disarm("SL_MISSING", now)
            return _reject_event(intent, now, "sl_missing")

        symbol = intent.symbol.upper()
        if not self._mt5.symbol_select(symbol, True):
            return self._reject_with_burst(intent, now, "symbol_select_failed")

        info = self._mt5.symbol_info(symbol)
        if info is None:
            return self._reject_with_burst(intent, now, "symbol_info_unavailable")

        if hasattr(info, "trade_mode") and info.trade_mode == self._mt5.SYMBOL_TRADE_MODE_DISABLED:
            return self._reject_with_burst(intent, now, "symbol_trade_disabled")
        if hasattr(info, "trade_allowed") and not info.trade_allowed:
            return self._reject_with_burst(intent, now, "trade_not_allowed")

        tick = self._mt5.symbol_info_tick(symbol)
        if tick is None:
            return self._reject_with_burst(intent, now, "no_ticks")

        tick_time = datetime.fromtimestamp(tick.time, tz=timezone.utc)
        age = (now - tick_time).total_seconds()
        if age > self._config.execution.max_tick_age_sec:
            return self._reject_with_burst(intent, now, "tick_stale")

        bid = float(tick.bid) if tick.bid else 0.0
        ask = float(tick.ask) if tick.ask else 0.0
        if intent.side == OrderSide.BUY:
            entry = ask
        else:
            entry = bid
        if entry <= 0:
            return self._reject_with_burst(intent, now, "price_unavailable")

        pip_size = get_pip_size(symbol)
        spread = (ask - bid) if bid and ask else 0.0
        spread_pips = spread / pip_size if pip_size > 0 else 0.0
        max_spread = self._config.risk.max_spread_pips_by_symbol.get(symbol.upper())
        if max_spread is not None and spread_pips > max_spread:
            return self._reject_with_burst(intent, now, "max_spread")

        sl_distance = _stop_distance(intent.side, entry, intent.stop_loss)
        if sl_distance <= 0:
            self._set_disarm("SL_INVALID", now)
            return _reject_event(intent, now, "sl_invalid")

        sl_pips = sl_distance / pip_size if pip_size > 0 else 0.0
        min_stop_pips = self._config.risk.min_stop_pips_by_symbol.get(symbol.upper(), 0.0)
        if sl_pips < min_stop_pips:
            return self._reject_with_burst(intent, now, "min_stop_pips")

        min_multiple = self._config.risk.min_sl_spread_multiple
        if spread_pips > 0 and sl_pips < (spread_pips * min_multiple):
            return self._reject_with_burst(intent, now, "sl_vs_spread")

        point = float(getattr(info, "point", 0.0)) if info else 0.0
        if point > 0:
            distance_points = sl_distance / point
            stops_level = _stops_level_points(info)
            freeze_level = _freeze_level_points(info)
            min_stop_points = max(stops_level, (min_stop_pips * pip_size / point) if pip_size > 0 else 0.0)
            if distance_points <= min_stop_points:
                self._set_disarm("SL_BELOW_STOPS_LEVEL", now)
                return _reject_event(intent, now, "stops_level")
            if freeze_level > 0 and distance_points <= freeze_level:
                self._set_disarm("SL_BELOW_FREEZE_LEVEL", now)
                return _reject_event(intent, now, "freeze_level")

        volume = _normalize_volume(intent.quantity, info)
        if volume is None:
            self._set_disarm("VOLUME_INVALID", now)
            return _reject_event(intent, now, "volume_invalid")

        max_len = min(self._config.execution.comment_max_len, 31)
        comment = sanitize_comment(format_comment_tags(intent, max_len), max_len=max_len)

        fill_modes = _fill_mode_candidates(self._mt5, info)
        if not fill_modes:
            fill_modes = [self._mt5.ORDER_FILLING_RETURN]
        price = _round_price(entry, info)
        sl = _round_price(intent.stop_loss, info)
        tp = _round_price(intent.take_profit, info) if intent.take_profit else 0.0

        request = {
            "action": self._mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": _order_type(self._mt5, intent.side),
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": int(self._config.execution.deviation_points),
            "magic": int(self._config.execution.magic),
            "comment": comment,
            "type_time": self._mt5.ORDER_TIME_GTC,
            "type_filling": fill_modes[0],
        }

        attempts = max(1, self._config.execution.max_retries + 1)
        invalid_fill_seen = False
        last_fill_mode: int | None = None
        last_fill_name: str | None = None
        for fill_mode in fill_modes:
            fill_name = _fill_mode_name(self._mt5, fill_mode)
            request["type_filling"] = fill_mode
            for attempt in range(attempts):
                check = self._mt5.order_check(request)
                if check is None:
                    self._record_check_details(None, comment, fill_mode, fill_name)
                    return self._reject_with_burst(
                        intent,
                        now,
                        "order_check_failed",
                        details={"fill_mode": fill_mode, "fill_mode_name": fill_name},
                    )
                check_retcode = int(check.retcode)
                if check_retcode == 0:
                    last_error = None
                    try:
                        last_error = self._mt5.last_error()
                    except Exception:
                        last_error = None
                    if last_error and isinstance(last_error, (list, tuple)) and last_error[0] in (0, 1):
                        pass
                    else:
                        self._record_check_details(check_retcode, comment, fill_mode, fill_name)
                        return self._reject_with_burst(
                            intent,
                            now,
                            "order_check_failed",
                            details={"fill_mode": fill_mode, "fill_mode_name": fill_name},
                        )

                if check_retcode not in self._retcodes.success and check_retcode != 0:
                    self._record_check_details(check_retcode, comment, fill_mode, fill_name)
                    if check_retcode in self._retcodes.invalid_fill:
                        invalid_fill_seen = True
                        last_fill_mode = fill_mode
                        last_fill_name = fill_name
                        break
                    return self._handle_check_reject(intent, now, check_retcode)

                self._ledger.record(
                    idempotency_key=key,
                    intent_id=intent.intent_id,
                    status="pending",
                    reason="order_check_ok",
                    extra={
                        "attempt": attempt + 1,
                        "attribution": intent_attribution(intent),
                        "comment": comment,
                        "fill_mode": fill_mode,
                        "fill_mode_name": fill_name,
                    },
                )
                result = self._mt5.order_send(request)
                if result is None:
                    return self._reject_with_burst(intent, now, "order_send_failed")
                retcode = int(result.retcode)
                if retcode in self._retcodes.success:
                    order_id = int(getattr(result, "order", 0) or 0)
                    deal_id = int(getattr(result, "deal", 0) or 0)
                    ticket = order_id or deal_id
                    self._ledger.record(
                        idempotency_key=key,
                        intent_id=intent.intent_id,
                        status="submitted",
                        reason=_retcode_name(self._retcode_names, retcode),
                        ticket=ticket if ticket > 0 else None,
                        retcode=retcode,
                        extra={
                            "attribution": intent_attribution(intent),
                            "order_id": order_id if order_id else None,
                            "deal_id": deal_id if deal_id else None,
                            "comment": comment,
                            "fill_mode": fill_mode,
                            "fill_mode_name": fill_name,
                        },
                    )
                    return OrderEvent(
                        intent_id=intent.intent_id,
                        status=OrderStatus.SUBMITTED,
                        reason=_retcode_name(self._retcode_names, retcode),
                        details={"fill_mode": fill_mode, "fill_mode_name": fill_name},
                        time=now,
                    )

                if retcode in self._retcodes.retryable and attempt < attempts - 1:
                    time.sleep(self._config.execution.retry_backoff_sec)
                    tick = self._mt5.symbol_info_tick(symbol)
                    if tick:
                        bid = float(tick.bid) if tick.bid else bid
                        ask = float(tick.ask) if tick.ask else ask
                        price = ask if intent.side == OrderSide.BUY else bid
                        request["price"] = _round_price(price, info)
                    continue

                if retcode in self._retcodes.invalid_fill:
                    invalid_fill_seen = True
                    last_fill_mode = fill_mode
                    last_fill_name = fill_name
                    break

                if retcode in self._retcodes.invalid_stops:
                    self._set_disarm("MT5_INVALID_STOPS", now)
                    return _reject_event(intent, now, "invalid_stops")

                if retcode in self._retcodes.fatal:
                    self._set_disarm("MT5_FATAL", now)

                return self._reject_with_burst(intent, now, _retcode_name(self._retcode_names, retcode))

        if invalid_fill_seen:
            return self._reject_with_burst(
                intent,
                now,
                "invalid_fill",
                details={"fill_mode": last_fill_mode, "fill_mode_name": last_fill_name},
            )
        return self._reject_with_burst(intent, now, "order_send_retry_exhausted")

    def _handle_check_reject(self, intent: OrderIntent, now: datetime, retcode: int) -> OrderEvent:
        if retcode in self._retcodes.invalid_stops:
            self._set_disarm("MT5_INVALID_STOPS", now)
            return _reject_event(intent, now, "invalid_stops")
        if retcode in self._retcodes.fatal:
            self._set_disarm("MT5_FATAL", now)
        return self._reject_with_burst(intent, now, _retcode_name(self._retcode_names, retcode))

    def _reject_with_burst(
        self,
        intent: OrderIntent,
        now: datetime,
        reason: str,
        details: dict[str, object] | None = None,
    ) -> OrderEvent:
        if self._rejects.record(now):
            self._set_disarm("REJECT_BURST", now)
        return _reject_event(intent, now, reason, details=details)

    def _set_disarm(self, reason: str, now: datetime) -> None:
        if self._disarm_reason:
            return
        self._disarm_reason = reason
        self._logger.error("Executor disarm: %s", reason)
        self._ledger.record(
            idempotency_key="executor",
            intent_id="executor",
            status="disarm",
            reason=reason,
            extra={"time_utc": now.isoformat()},
        )

    def _record_check_details(self, retcode: int | None, comment: str, fill_mode: int | None, fill_name: str | None) -> None:
        last_error = None
        try:
            last_error = self._mt5.last_error()
        except Exception:
            last_error = None
        retcode_name = _retcode_name(self._retcode_names, retcode) if retcode is not None else None
        self._last_check_details = {
            "retcode": retcode,
            "retcode_name": retcode_name,
            "comment": comment,
            "mt5_last_error": last_error,
            "fill_mode": fill_mode,
            "fill_mode_name": fill_name,
        }

    def _close_position(self, position) -> bool:
        symbol = position.symbol
        volume = float(position.volume)
        side = OrderSide.BUY if position.type == self._mt5.POSITION_TYPE_BUY else OrderSide.SELL
        close_side = OrderSide.SELL if side == OrderSide.BUY else OrderSide.BUY
        tick = self._mt5.symbol_info_tick(symbol)
        if tick is None:
            return False
        price = float(tick.bid) if close_side == OrderSide.SELL else float(tick.ask)
        info = self._mt5.symbol_info(symbol)
        if info is None:
            return False
        price = _round_price(price, info)
        request = {
            "action": self._mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "position": int(position.ticket),
            "volume": volume,
            "type": _order_type(self._mt5, close_side),
            "price": price,
            "deviation": int(self._config.execution.deviation_points),
            "magic": int(self._config.execution.magic),
            "comment": "omega_kill",
            "type_time": self._mt5.ORDER_TIME_GTC,
            "type_filling": (_fill_mode_candidates(self._mt5, info) or [self._mt5.ORDER_FILLING_RETURN])[0],
        }
        check = self._mt5.order_check(request)
        if check is None or check.retcode not in self._retcodes.success:
            return False
        result = self._mt5.order_send(request)
        if result is None:
            return False
        return int(result.retcode) in self._retcodes.success


def _build_retcode_names(mt5) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for name in dir(mt5):
        if not name.startswith("TRADE_RETCODE_"):
            continue
        value = getattr(mt5, name, None)
        if isinstance(value, int):
            mapping[value] = name
    return mapping


def _build_retcode_policy(mt5) -> _RetcodePolicy:
    success = _retcodes(mt5, ["TRADE_RETCODE_DONE", "TRADE_RETCODE_DONE_PARTIAL", "TRADE_RETCODE_PLACED", "TRADE_RETCODE_REQUEST_ACCEPTED"])
    retryable = _retcodes(mt5, ["TRADE_RETCODE_REQUOTE", "TRADE_RETCODE_PRICE_CHANGED", "TRADE_RETCODE_OFF_QUOTES", "TRADE_RETCODE_NO_PRICES"])
    invalid_stops = _retcodes(mt5, ["TRADE_RETCODE_INVALID_STOPS", "TRADE_RETCODE_FROZEN", "TRADE_RETCODE_STOP_LIMIT"])
    invalid_fill = _retcodes(mt5, ["TRADE_RETCODE_INVALID_FILL"])
    fatal = _retcodes(mt5, ["TRADE_RETCODE_TRADE_DISABLED", "TRADE_RETCODE_MARKET_CLOSED", "TRADE_RETCODE_NO_MONEY", "TRADE_RETCODE_INVALID_VOLUME", "TRADE_RETCODE_INVALID_PRICE"])
    return _RetcodePolicy(success=success, retryable=retryable, invalid_stops=invalid_stops, invalid_fill=invalid_fill, fatal=fatal)


def _retcodes(mt5, names: list[str]) -> set[int]:
    values: set[int] = set()
    for name in names:
        if hasattr(mt5, name):
            value = getattr(mt5, name)
            if isinstance(value, int):
                values.add(value)
    return values


def _retcode_name(names: dict[int, str], retcode: int) -> str:
    return names.get(retcode, f"retcode_{retcode}")


def _reject_event(intent: OrderIntent, now: datetime, reason: str, details: dict[str, object] | None = None) -> OrderEvent:
    return OrderEvent(
        intent_id=intent.intent_id,
        status=OrderStatus.REJECTED,
        reason=reason,
        details=details,
        time=now,
    )


def _order_type(mt5, side: OrderSide) -> int:
    return mt5.ORDER_TYPE_BUY if side == OrderSide.BUY else mt5.ORDER_TYPE_SELL


def _normalize_volume(volume: float, info) -> float | None:
    try:
        volume = float(volume)
    except (TypeError, ValueError):
        return None
    if volume <= 0:
        return None
    min_vol = float(getattr(info, "volume_min", 0.0))
    max_vol = float(getattr(info, "volume_max", 0.0))
    step = float(getattr(info, "volume_step", 0.0))
    if min_vol > 0 and volume < min_vol:
        return None
    if max_vol > 0 and volume > max_vol:
        return None
    if step > 0:
        steps = math.floor(volume / step)
        normalized = steps * step
        if normalized < min_vol:
            return None
        volume = _round_step(normalized, step)
    return volume


def _round_step(value: float, step: float) -> float:
    if step <= 0:
        return value
    decimals = max(0, int(round(-math.log10(step))))
    return round(value, decimals)


def _round_price(value: float | None, info) -> float:
    if value is None:
        return 0.0
    digits = int(getattr(info, "digits", 5))
    return round(float(value), digits)


def _stop_distance(side: OrderSide, entry: float, stop_loss: float | None) -> float:
    if stop_loss is None:
        return 0.0
    if side == OrderSide.BUY:
        return entry - stop_loss
    return stop_loss - entry


def _stops_level_points(info) -> float:
    level = getattr(info, "trade_stops_level", None)
    if level is None:
        level = getattr(info, "stops_level", 0.0)
    return float(level or 0.0)


def _freeze_level_points(info) -> float:
    level = getattr(info, "trade_freeze_level", None)
    if level is None:
        level = getattr(info, "freeze_level", 0.0)
    return float(level or 0.0)


def _fill_mode_candidates(mt5, info) -> list[int]:
    allowed = [mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK]
    mode = getattr(info, "filling_mode", None)
    candidates: list[int] = []
    if mode in allowed:
        candidates.append(int(mode))
    for candidate in allowed:
        if candidate not in candidates:
            candidates.append(int(candidate))
    return candidates


def _fill_mode_name(mt5, mode: int) -> str:
    if mode == getattr(mt5, "ORDER_FILLING_RETURN", None):
        return "RETURN"
    if mode == getattr(mt5, "ORDER_FILLING_IOC", None):
        return "IOC"
    if mode == getattr(mt5, "ORDER_FILLING_FOK", None):
        return "FOK"
    return f"MODE_{mode}"


def _is_omega_position(position, config: CoreConfig) -> bool:
    magic = int(getattr(position, "magic", 0) or 0)
    comment = str(getattr(position, "comment", "") or "")
    if magic and magic == int(config.execution.magic):
        return True
    return bool(parse_comment_tags(comment))


def _load_ledger_entries(path: str) -> list[dict[str, object]]:
    if not path or not os.path.exists(path):
        return []
    entries: list[dict[str, object]] = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict):
                    entries.append(entry)
    except OSError:
        return entries
    return entries


def _match_position_attr(
    position,
    by_ticket: dict[int, dict[str, object]],
    by_short: dict[str, dict[str, object]],
    tags: dict[str, object],
) -> dict[str, object] | None:
    ticket = _int_value(getattr(position, "ticket", None))
    if ticket is not None and ticket in by_ticket:
        return by_ticket[ticket]
    short_id = tags.get("intent_id") if isinstance(tags, dict) else None
    if short_id and short_id in by_short:
        return by_short[short_id]
    return None


def _short_intent_id(intent_id: object) -> str | None:
    if not intent_id:
        return None
    text = str(intent_id)
    parts = text.split("_")
    value = parts[-1] if parts else text
    return value[:8] if value else None


def _int_value(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
