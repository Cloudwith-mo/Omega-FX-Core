from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from omega.execution.orders import OrderIntent, OrderSide
from omega.market.bars import Bar
from omega.market.snapshot import MarketSnapshot
from omega.strategies.indicators import atr_filter, atr_series, ema_series, rsi, resample_bars
from omega.strategies.types import MomentumPinballEdgeConfig, TradingSession, in_session


@dataclass
class _MomentumState:
    last_signal_time: dict[str, object]
    last_seen_time: dict[str, object]
    last_cooldown_time: dict[str, object]
    daily_count: dict[date, int]


@dataclass
class StrategyStats:
    session_rejects: int = 0
    cap_rejects: int = 0
    cooldown_rejects: int = 0


class WestbrookStrategy:
    name = "westbrook"

    def __init__(self, config: MomentumPinballEdgeConfig) -> None:
        self.edge_id = "westbrook"
        self._config = config
        self._state = _MomentumState(last_signal_time={}, last_seen_time={}, last_cooldown_time={}, daily_count={})
        self.stats = StrategyStats()
        self._strategy_ids = {
            "USDJPY": "USDJPY_M5_MomentumPinball_V1",
            "EURUSD": "EURUSD_M5_MomentumPinball_V1",
            "GBPUSD": "GBPUSD_M5_MomentumPinball_V1",
            "GBPJPY": "GBPJPY_M5_MomentumPinball_V1",
        }

    def generate(self, snapshot: MarketSnapshot) -> list[OrderIntent]:
        intents: list[OrderIntent] = []
        for symbol in self._config.symbols:
            sym = symbol.upper()
            bars_m5 = _get_bars(snapshot, "M5", sym)
            bars_m15 = _get_bars(snapshot, "M15", sym)
            if not bars_m5 or not bars_m15:
                continue
            last_bar = bars_m5[-1]
            if self._state.last_seen_time.get(sym) == last_bar.time:
                if self._state.last_signal_time.get(sym) == last_bar.time:
                    if self._state.last_cooldown_time.get(sym) != last_bar.time:
                        self.stats.cooldown_rejects += 1
                        self._state.last_cooldown_time[sym] = last_bar.time
                continue
            self._state.last_seen_time[sym] = last_bar.time
            if not _is_in_session(last_bar.time, self._config.session):
                self.stats.session_rejects += 1
                continue
            if not _in_ny_window(last_bar.time.hour, self._config.signal.ny_session_start_hour, self._config.signal.ny_session_end_hour):
                self.stats.session_rejects += 1
                continue
            if self._state.last_signal_time.get(sym) == last_bar.time:
                continue

            if self._config.signal.max_trades_per_day > 0:
                count = self._state.daily_count.get(last_bar.time.date(), 0)
                if count >= self._config.signal.max_trades_per_day:
                    self.stats.cap_rejects += 1
                    continue

            intent = _build_momentum_intent(
                symbol=sym,
                bars_m5=bars_m5,
                bars_m15=bars_m15,
                edge_id=self.edge_id,
                strategy_id=self._strategy_ids.get(sym, f"{sym}_M5_MomentumPinball_V1"),
                config=self._config,
            )
            if intent is None:
                continue
            self._state.last_signal_time[sym] = last_bar.time
            if self._config.signal.max_trades_per_day > 0:
                key = last_bar.time.date()
                self._state.daily_count[key] = self._state.daily_count.get(key, 0) + 1
            intents.append(intent)
        return intents


def _get_bars(snapshot: MarketSnapshot, timeframe: str, symbol: str) -> list[Bar]:
    bars_by_tf = snapshot.bars.get(timeframe, {})
    return list(bars_by_tf.get(symbol, []))


def _is_in_session(bar_time, session: TradingSession | None) -> bool:
    if session is None:
        return False
    return in_session(bar_time, session)


def _in_ny_window(hour: int, start: int, end: int) -> bool:
    return start <= hour < end


def _build_momentum_intent(
    symbol: str,
    bars_m5: list[Bar],
    bars_m15: list[Bar],
    edge_id: str,
    strategy_id: str,
    config: MomentumPinballEdgeConfig,
) -> OrderIntent | None:
    if config.session is None:
        return None
    last_bar = bars_m5[-1]
    if not in_session(last_bar.time, config.session):
        return None

    closes_m5 = [bar.close for bar in bars_m5]
    rsi_value = rsi(closes_m5, period=config.signal.rsi_period)
    if rsi_value is None or rsi_value >= config.signal.rsi_oversold:
        return None

    closes_m15 = [bar.close for bar in bars_m15]
    ema_vals = ema_series(closes_m15, config.signal.trend_ma_period)
    if len(ema_vals) < 2:
        return None
    ema_slope = ema_vals[-1] - ema_vals[-2]
    if ema_slope <= 0:
        return None

    if config.signal.require_h1_trend:
        h1_bars = resample_bars(bars_m15, 60)
        if len(h1_bars) < 2:
            return None
        h1_closes = [bar.close for bar in h1_bars]
        h1_ema = ema_series(h1_closes, 50)
        if h1_ema[-1] - h1_ema[-2] <= 0:
            return None

    atr_vals = atr_series(bars_m5, config.signal.atr_period)
    if not atr_filter(atr_vals, config.signal.atr_min_percentile):
        return None
    current_atr = atr_vals[-1]
    if current_atr is None or current_atr <= 0:
        return None

    entry = last_bar.close
    stop_loss = entry - current_atr
    risk = entry - stop_loss
    if risk <= 0:
        return None
    take_profit = entry + (risk * 2.0)
    session_id = config.session.name if config.session else None
    tags = {"edge_id": edge_id, "strategy_id": strategy_id, "timeframe": "M5", "session_id": session_id}
    return OrderIntent(
        symbol=symbol,
        side=OrderSide.BUY,
        quantity=1.0,
        entry_type="market",
        stop_loss=stop_loss,
        take_profit=take_profit,
        tags=tags,
        group_id=edge_id,
        idempotency_key=f"{strategy_id}:{last_bar.time.isoformat()}",
    )
