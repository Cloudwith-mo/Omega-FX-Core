import unittest
from datetime import datetime, timedelta, timezone

from omega.execution.orders import OrderSide
from omega.market.bars import Bar
from omega.market.snapshot import MarketSnapshot, SymbolSnapshot
from omega.strategies.curry import CurryStrategy
from omega.strategies.klay import KlayStrategy
from omega.strategies.westbrook import WestbrookStrategy
from omega.strategies.types import (
    LondonBreakoutEdgeConfig,
    LondonBreakoutSignalConfig,
    MomentumPinballEdgeConfig,
    MomentumPinballSignalConfig,
    TradingSession,
)


def make_bar(ts: datetime, open_p: float, high: float, low: float, close: float) -> Bar:
    return Bar(time=ts, open=open_p, high=high, low=low, close=close, volume=1.0)


def make_snapshot(symbol: str, bars_m15: list[Bar], bars_m5: list[Bar] | None = None) -> MarketSnapshot:
    last_bar = bars_m15[-1]
    last_price = last_bar.close
    symbols = {
        symbol: SymbolSnapshot(
            symbol=symbol,
            bid=last_price - 0.0001,
            ask=last_price + 0.0001,
            last=last_price,
            spread=0.0002,
            time=last_bar.time,
        )
    }
    bars = {"M15": {symbol: bars_m15}, "M5": {symbol: bars_m5 or []}}
    return MarketSnapshot(as_of=last_bar.time, symbols=symbols, bars=bars)


class EdgeSmokeTests(unittest.TestCase):
    def test_curry_breakout(self) -> None:
        session = TradingSession(name="London", start_hour=7, end_hour=13)
        signal = LondonBreakoutSignalConfig(
            pre_session_start_hour=0,
            pre_session_end_hour=7,
            breakout_buffer_pips=0.0,
            atr_period=14,
            atr_filter_percentile=50,
        )
        config = LondonBreakoutEdgeConfig(
            enabled=True,
            symbols=["USDJPY"],
            session=session,
            signal=signal,
        )
        strategy = CurryStrategy(config)

        start = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
        bars = []
        for i in range(28):
            ts = start + timedelta(minutes=15 * i)
            bars.append(make_bar(ts, 1.1000, 1.1010, 1.0990, 1.1005))
        session_ts = start + timedelta(hours=7)
        bars.append(make_bar(session_ts, 1.1010, 1.1040, 1.1000, 1.1008))
        snapshot = make_snapshot("USDJPY", bars)
        self.assertEqual(strategy.generate(snapshot), [])

        bars.append(make_bar(session_ts + timedelta(minutes=15), 1.1010, 1.1040, 1.1000, 1.1030))
        snapshot = make_snapshot("USDJPY", bars)
        intents = strategy.generate(snapshot)
        self.assertEqual(len(intents), 1)
        intent = intents[0]
        self.assertEqual(intent.side, OrderSide.BUY)
        self.assertIsNotNone(intent.stop_loss)

    def test_klay_breakout_with_overrides(self) -> None:
        session = TradingSession(name="London", start_hour=7, end_hour=13)
        base_signal = LondonBreakoutSignalConfig(
            pre_session_start_hour=0,
            pre_session_end_hour=7,
            breakout_buffer_pips=0.0,
            atr_period=14,
            atr_filter_percentile=50,
        )
        override = LondonBreakoutSignalConfig(
            pre_session_start_hour=0,
            pre_session_end_hour=7,
            breakout_buffer_pips=5.0,
            atr_period=14,
            atr_filter_percentile=30,
            atr_min_percentile=30,
        )
        config = LondonBreakoutEdgeConfig(
            enabled=True,
            symbols=["GBPJPY"],
            session=session,
            signal=base_signal,
            symbol_overrides={"GBPJPY": override},
        )
        strategy = KlayStrategy(config)

        start = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
        bars = []
        for i in range(28):
            ts = start + timedelta(minutes=15 * i)
            bars.append(make_bar(ts, 150.00, 150.20, 149.80, 150.10))
        session_ts = start + timedelta(hours=7)
        bars.append(make_bar(session_ts, 150.10, 150.50, 150.00, 150.22))
        snapshot = make_snapshot("GBPJPY", bars)
        self.assertEqual(strategy.generate(snapshot), [])

        bars.append(make_bar(session_ts + timedelta(minutes=15), 150.10, 150.80, 150.00, 150.30))
        snapshot = make_snapshot("GBPJPY", bars)
        intents = strategy.generate(snapshot)
        self.assertEqual(len(intents), 1)
        self.assertIsNotNone(intents[0].stop_loss)

    def test_westbrook_session_and_trade_cap(self) -> None:
        session = TradingSession(name="Westbrook", start_hour=6, end_hour=20)
        signal = MomentumPinballSignalConfig(
            trend_ma_period=10,
            rsi_period=2,
            rsi_oversold=40,
            rsi_overbought=90,
            atr_period=14,
            atr_filter_percentile=75,
            atr_min_percentile=20,
            max_trades_per_day=1,
            ny_session_start_hour=6,
            ny_session_end_hour=20,
            require_h1_trend=False,
        )
        config = MomentumPinballEdgeConfig(
            enabled=True,
            symbols=["EURUSD"],
            session=session,
            signal=signal,
        )
        strategy = WestbrookStrategy(config)

        base = datetime(2025, 1, 6, 4, 50, tzinfo=timezone.utc)
        bars_m5 = []
        price = 1.0100
        for i in range(14):
            ts = base + timedelta(minutes=5 * i)
            span = 0.0010 + (i * 0.0001)
            bars_m5.append(make_bar(ts, price, price + span, price - span, price - 0.0004))
            price -= 0.0004
        bars_m15 = [
            make_bar(base - timedelta(minutes=15), 1.0000, 1.0010, 0.9990, 1.0000),
            make_bar(base, 1.0000, 1.0020, 0.9990, 1.0010),
            make_bar(base + timedelta(minutes=15), 1.0010, 1.0030, 1.0000, 1.0020),
            make_bar(base + timedelta(minutes=30), 1.0020, 1.0040, 1.0010, 1.0030),
            make_bar(base + timedelta(minutes=45), 1.0030, 1.0050, 1.0020, 1.0040),
        ]

        snapshot = make_snapshot("EURUSD", bars_m15, bars_m5)
        intents = strategy.generate(snapshot)
        self.assertEqual(intents, [])

        bars_m5_inside = list(bars_m5)
        for i in range(2):
            ts = base + timedelta(minutes=5 * (14 + i))
            span = 0.0025 + (i * 0.0003)
            bars_m5_inside.append(make_bar(ts, price, price + span, price - span, price - 0.0005))
            price -= 0.0005
        snapshot = make_snapshot("EURUSD", bars_m15, bars_m5_inside)
        intents = strategy.generate(snapshot)
        self.assertEqual(len(intents), 1)
        self.assertIsNotNone(intents[0].stop_loss)

        ts = base + timedelta(minutes=5 * 16)
        bars_m5_inside.append(make_bar(ts, price, price + 0.0020, price - 0.0020, price - 0.0005))
        snapshot = make_snapshot("EURUSD", bars_m15, bars_m5_inside)
        intents = strategy.generate(snapshot)
        self.assertEqual(intents, [])


if __name__ == "__main__":
    unittest.main()
