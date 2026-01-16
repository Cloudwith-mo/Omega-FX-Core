from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from omega.config.schema import CoreConfig
from omega.execution.orders import OrderIntent, OrderSide
from omega.market.bars import Bar
from omega.market.snapshot import MarketSnapshot
from omega.strategies.indicators import atr_series
from omega.strategies.types import get_pip_size


@dataclass(frozen=True)
class BlockedIntent:
    intent: OrderIntent
    reason: str


@dataclass
class RiskDecision:
    allowed: list[OrderIntent]
    blocked: list[BlockedIntent]


class BasicRiskManager:
    def __init__(self, config: CoreConfig) -> None:
        self._config = config

    def evaluate(self, intents: Sequence[OrderIntent], snapshot: MarketSnapshot) -> RiskDecision:
        allowed: list[OrderIntent] = []
        blocked: list[BlockedIntent] = []
        for intent in intents:
            decision = self._evaluate_intent(intent, snapshot)
            if isinstance(decision, BlockedIntent):
                blocked.append(decision)
            else:
                allowed.append(decision)
        return RiskDecision(allowed=allowed, blocked=blocked)

    def _evaluate_intent(self, intent: OrderIntent, snapshot: MarketSnapshot) -> OrderIntent | BlockedIntent:
        symbol = intent.symbol.upper()
        symbol_snapshot = snapshot.symbols.get(symbol)
        if symbol_snapshot is None:
            return BlockedIntent(intent=intent, reason="symbol_unavailable")

        entry_price = symbol_snapshot.last if intent.entry_type == "market" else intent.limit_price
        if entry_price is None:
            return BlockedIntent(intent=intent, reason="entry_unavailable")

        sl_policy = self._config.risk.sl_policy
        sl_distance = self._compute_sl_distance(intent, snapshot, entry_price)
        if sl_distance is None:
            return BlockedIntent(intent=intent, reason="sl_policy_unavailable")

        pip_size = get_pip_size(symbol)
        sl_pips = sl_distance / pip_size if pip_size > 0 else 0.0
        min_stop_pips = self._min_stop_pips(symbol)
        if sl_pips < min_stop_pips:
            sl_pips = min_stop_pips
            sl_distance = sl_pips * pip_size

        stop_loss = _apply_stop_loss(intent.side, entry_price, sl_distance)
        if stop_loss is None:
            return BlockedIntent(intent=intent, reason="sl_policy_unavailable")

        take_profit = None
        tp_pips = None
        if self._config.risk.tp_policy == "rr_fixed":
            rr_multiple = self._config.risk.rr_multiple
            tp_distance = sl_distance * rr_multiple
            take_profit = _apply_take_profit(intent.side, entry_price, tp_distance)
            tp_pips = tp_distance / pip_size if pip_size > 0 else None

        spread_pips = symbol_snapshot.spread / pip_size if pip_size > 0 else 0.0
        max_spread = self._max_spread_pips(symbol)
        if max_spread is not None and spread_pips > max_spread:
            return BlockedIntent(intent=intent, reason="cost_guard_spread")

        min_multiple = self._config.risk.min_sl_spread_multiple
        if spread_pips > 0 and sl_pips < (spread_pips * min_multiple):
            return BlockedIntent(intent=intent, reason="cost_guard_sl")

        risk_amount = self._config.risk.account_equity * self._config.risk.r_per_trade_pct
        pip_value = _pip_value_per_lot(symbol, entry_price)
        if risk_amount <= 0 or sl_pips <= 0 or pip_value <= 0:
            return BlockedIntent(intent=intent, reason="risk_unknown")

        quantity = risk_amount / (sl_pips * pip_value)
        if quantity <= 0:
            return BlockedIntent(intent=intent, reason="risk_unknown")

        tags = dict(intent.tags)
        tags["risk_amount"] = f"{risk_amount:.2f}"
        tags["sl_pips"] = f"{sl_pips:.2f}"
        if tp_pips is not None:
            tags["tp_pips"] = f"{tp_pips:.2f}"
        tags["entry_price"] = f"{entry_price:.5f}"
        tags["sl_policy"] = sl_policy

        return OrderIntent(
            symbol=intent.symbol,
            side=intent.side,
            quantity=quantity,
            entry_type=intent.entry_type,
            stop_loss=stop_loss,
            take_profit=take_profit,
            limit_price=intent.limit_price,
            tags=tags,
            group_id=intent.group_id,
            intent_id=intent.intent_id,
            created_at=intent.created_at,
            idempotency_key=intent.idempotency_key,
        )

    def _compute_sl_distance(self, intent: OrderIntent, snapshot: MarketSnapshot, entry_price: float) -> float | None:
        policy = self._config.risk.sl_policy
        if policy == "atr_k":
            atr_value = _current_atr(snapshot, intent, self._config)
            if atr_value is None or atr_value <= 0:
                return None
            return atr_value * self._config.risk.atr_k
        if policy == "breakout_structure":
            return _breakout_sl_distance(snapshot, intent, self._config, entry_price)
        return None

    def _min_stop_pips(self, symbol: str) -> float:
        return self._config.risk.min_stop_pips_by_symbol.get(symbol.upper(), 0.0)

    def _max_spread_pips(self, symbol: str) -> float | None:
        return self._config.risk.max_spread_pips_by_symbol.get(symbol.upper())


def _apply_stop_loss(side: OrderSide, entry: float, distance: float) -> float | None:
    if distance <= 0:
        return None
    if side == OrderSide.BUY:
        return entry - distance
    if side == OrderSide.SELL:
        return entry + distance
    return None


def _apply_take_profit(side: OrderSide, entry: float, distance: float) -> float | None:
    if distance <= 0:
        return None
    if side == OrderSide.BUY:
        return entry + distance
    if side == OrderSide.SELL:
        return entry - distance
    return None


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


def _bars_for_intent(snapshot: MarketSnapshot, intent: OrderIntent) -> list[Bar]:
    edge_id = intent.tags.get("edge_id", "").lower()
    timeframe = "M5" if edge_id == "westbrook" else "M15"
    bars_by_tf = snapshot.bars.get(timeframe, {})
    return list(bars_by_tf.get(intent.symbol.upper(), []))


def _current_atr(snapshot: MarketSnapshot, intent: OrderIntent, config: CoreConfig) -> float | None:
    bars = _bars_for_intent(snapshot, intent)
    if not bars:
        return None
    edge_id = intent.tags.get("edge_id", "").lower()
    if edge_id == "westbrook":
        period = config.edges.westbrook.signal.atr_period
    elif edge_id == "klay":
        period = config.edges.klay.signal.atr_period
    elif edge_id == "curry":
        period = config.edges.curry.signal.atr_period
    else:
        period = 14
    atr_vals = atr_series(bars, period)
    if not atr_vals:
        return None
    return atr_vals[-1]


def _breakout_sl_distance(
    snapshot: MarketSnapshot,
    intent: OrderIntent,
    config: CoreConfig,
    entry_price: float,
) -> float | None:
    edge_id = intent.tags.get("edge_id", "").lower()
    if edge_id not in {"curry", "klay"}:
        return None
    if edge_id == "curry":
        signal = config.edges.curry.signal
    else:
        signal = config.edges.klay.signal

    bars = _bars_for_intent(snapshot, intent)
    if not bars:
        return None
    last_date = bars[-1].time.date()
    lows: list[float] = []
    highs: list[float] = []
    for bar in bars:
        if bar.time.date() != last_date:
            continue
        hour = bar.time.hour
        if signal.pre_session_start_hour <= hour < signal.pre_session_end_hour:
            lows.append(bar.low)
            highs.append(bar.high)
    if not lows or not highs:
        return None

    pip_size = get_pip_size(intent.symbol)
    buffer = signal.breakout_buffer_pips * pip_size
    if intent.side == OrderSide.BUY:
        stop = min(lows) - buffer
        return entry_price - stop if entry_price > stop else None
    stop = max(highs) + buffer
    return stop - entry_price if stop > entry_price else None
