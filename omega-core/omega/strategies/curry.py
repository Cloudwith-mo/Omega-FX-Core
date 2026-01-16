from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from omega.execution.orders import OrderIntent, OrderSide
from omega.market.snapshot import MarketSnapshot
from omega.market.bars import Bar
from omega.strategies.indicators import atr_filter, atr_rising, atr_series, ema_series, resample_bars
from omega.strategies.types import LondonBreakoutEdgeConfig, LondonBreakoutSignalConfig, TradingSession, get_pip_size, in_session


@dataclass
class _BreakoutState:
    last_signal_time: dict[str, object]
    last_seen_time: dict[str, object]
    last_cooldown_time: dict[str, object]
    daily_counts: dict[tuple[str, date], int]


@dataclass
class StrategyStats:
    session_rejects: int = 0
    cap_rejects: int = 0
    cooldown_rejects: int = 0


class LondonBreakoutStrategy:
    def __init__(
        self,
        edge_id: str,
        config: LondonBreakoutEdgeConfig,
        strategy_ids: dict[str, str],
    ) -> None:
        self.edge_id = edge_id
        self.name = edge_id
        self._config = config
        self._strategy_ids = {key.upper(): value for key, value in strategy_ids.items()}
        self._state = _BreakoutState(
            last_signal_time={},
            last_seen_time={},
            last_cooldown_time={},
            daily_counts={},
        )
        self.stats = StrategyStats()

    def generate(self, snapshot: MarketSnapshot) -> list[OrderIntent]:
        intents: list[OrderIntent] = []
        for symbol in self._config.symbols:
            sym = symbol.upper()
            bars = _get_bars(snapshot, "M15", sym)
            if not bars:
                continue
            last_bar = bars[-1]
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
            if self._state.last_signal_time.get(sym) == last_bar.time:
                continue

            signal_config = self._signal_config_for_symbol(sym)
            intent = _build_london_breakout_intent(
                symbol=sym,
                bars=bars,
                signal_config=signal_config,
                session=self._config.session,
                edge_id=self.edge_id,
                strategy_id=self._strategy_ids.get(sym, f"{sym}_M15_LondonBreakout_V1"),
            )
            if intent is None:
                continue
            if signal_config.max_trades_per_day > 0:
                key = (sym, last_bar.time.date())
                count = self._state.daily_counts.get(key, 0)
                if count >= signal_config.max_trades_per_day:
                    self.stats.cap_rejects += 1
                    continue
                self._state.daily_counts[key] = count + 1
            self._state.last_signal_time[sym] = last_bar.time
            intents.append(intent)
        return intents

    def _signal_config_for_symbol(self, symbol: str) -> LondonBreakoutSignalConfig:
        if self._config.symbol_overrides:
            override = self._config.symbol_overrides.get(symbol)
            if override is not None:
                return override
        return self._config.signal


class CurryStrategy(LondonBreakoutStrategy):
    def __init__(self, config: LondonBreakoutEdgeConfig) -> None:
        strategy_ids = {
            "USDJPY": "USDJPY_M15_LondonBreakout_V1",
            "EURUSD": "EURUSD_M15_LondonBreakout_V1",
        }
        super().__init__(edge_id="curry", config=config, strategy_ids=strategy_ids)


def _get_bars(snapshot: MarketSnapshot, timeframe: str, symbol: str) -> list[Bar]:
    bars_by_tf = snapshot.bars.get(timeframe, {})
    return list(bars_by_tf.get(symbol, []))


def _is_in_session(bar_time, session: TradingSession | None) -> bool:
    if session is None:
        return False
    return in_session(bar_time, session)


def _pre_session_range(bars: list[Bar], signal_config: LondonBreakoutSignalConfig) -> tuple[float | None, float | None]:
    if not bars:
        return None, None
    last_date = bars[-1].time.date()
    highs: list[float] = []
    lows: list[float] = []
    for bar in bars:
        if bar.time.date() != last_date:
            continue
        hour = bar.time.hour
        if signal_config.pre_session_start_hour <= hour < signal_config.pre_session_end_hour:
            highs.append(bar.high)
            lows.append(bar.low)
    if not highs or not lows:
        return None, None
    return max(highs), min(lows)


def _build_london_breakout_intent(
    symbol: str,
    bars: list[Bar],
    signal_config: LondonBreakoutSignalConfig,
    session: TradingSession | None,
    edge_id: str,
    strategy_id: str,
) -> OrderIntent | None:
    if session is None:
        return None
    last_bar = bars[-1]
    if not in_session(last_bar.time, session):
        return None

    pre_high, pre_low = _pre_session_range(bars, signal_config)
    if pre_high is None or pre_low is None:
        return None

    buffer = signal_config.breakout_buffer_pips * get_pip_size(symbol)
    if last_bar.close <= pre_high + buffer:
        return None

    atr_vals = atr_series(bars, signal_config.atr_period)
    if not atr_filter(atr_vals, signal_config.atr_filter_percentile):
        return None
    if not (atr_rising(atr_vals) or atr_filter(atr_vals, signal_config.atr_min_percentile)):
        return None

    if signal_config.trend_tf.lower() == "h1":
        h1_bars = resample_bars(bars, 60)
        if len(h1_bars) < 2:
            return None
        closes = [bar.close for bar in h1_bars]
        ema_vals = ema_series(closes, 50)
        slope = ema_vals[-1] - ema_vals[-2]
        if slope <= signal_config.trend_strength_min:
            return None

    entry = last_bar.close
    stop_loss = pre_low - buffer
    if stop_loss >= entry:
        current_atr = atr_vals[-1]
        if current_atr is None:
            return None
        stop_loss = entry - current_atr
    risk = entry - stop_loss
    if risk <= 0:
        return None
    take_profit = entry + (risk * 2.0)
    session_id = session.name if session else None
    tags = {"edge_id": edge_id, "strategy_id": strategy_id, "timeframe": "M15", "session_id": session_id}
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
