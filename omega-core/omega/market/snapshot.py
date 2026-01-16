from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

from omega.core.clock import Clock
from omega.market.bars import Bar, BarBuilder


@dataclass(frozen=True)
class SymbolSnapshot:
    symbol: str
    bid: float
    ask: float
    last: float
    spread: float
    time: datetime


@dataclass(frozen=True)
class MarketSnapshot:
    as_of: datetime
    symbols: dict[str, SymbolSnapshot]
    bars: dict[str, dict[str, list[Bar]]]
    bars_warmed: bool = False
    warm_bars_count: dict[str, dict[str, int]] = field(default_factory=dict)
    tick_status: dict[str, str] = field(default_factory=dict)
    ticks_seen: dict[str, int] = field(default_factory=dict)
    tick_age_sec: dict[str, float] = field(default_factory=dict)


class DeterministicMarketDataProvider:
    def __init__(self, clock: Clock, symbols: Sequence[str]) -> None:
        self._clock = clock
        self._symbols = list(symbols) if symbols else ["EURUSD"]
        self._tick = 0
        self._bases = {symbol: 1.0 + index * 0.1 for index, symbol in enumerate(self._symbols)}
        self._bar_builders: dict[str, dict[str, BarBuilder]] = {}
        self._ticks_seen: dict[str, int] = {symbol: 0 for symbol in self._symbols}
        self._warm_bars_count: dict[str, dict[str, int]] = {"M5": {}, "M15": {}}
        for symbol in self._symbols:
            self._bar_builders[symbol] = {
                "M5": BarBuilder(5),
                "M15": BarBuilder(15),
            }
            self._warm_bars_count["M5"][symbol] = 0
            self._warm_bars_count["M15"][symbol] = 0

    def get_snapshot(self) -> MarketSnapshot:
        self._tick += 1
        now = self._clock.now()
        snapshots: dict[str, SymbolSnapshot] = {}
        bars: dict[str, dict[str, list[Bar]]] = {"M5": {}, "M15": {}}
        warm_bars_count: dict[str, dict[str, int]] = {"M5": {}, "M15": {}}
        tick_status: dict[str, str] = {}
        ticks_seen: dict[str, int] = {}
        tick_age_sec: dict[str, float] = {}
        for symbol, base in self._bases.items():
            price = base + self._tick * 0.0001
            bid = price - 0.00005
            ask = price + 0.00005
            snapshots[symbol] = SymbolSnapshot(
                symbol=symbol,
                bid=bid,
                ask=ask,
                last=price,
                spread=ask - bid,
                time=now,
            )
            tick_status[symbol] = "ok"
            self._ticks_seen[symbol] = self._ticks_seen.get(symbol, 0) + 1
            ticks_seen[symbol] = self._ticks_seen[symbol]
            tick_age_sec[symbol] = 0.0
            builders = self._bar_builders[symbol]
            builders["M5"].update(now, price)
            builders["M15"].update(now, price)
            bars["M5"][symbol] = builders["M5"].closed_bars()
            bars["M15"][symbol] = builders["M15"].closed_bars()
            warm_bars_count["M5"][symbol] = self._warm_bars_count["M5"].get(symbol, 0)
            warm_bars_count["M15"][symbol] = self._warm_bars_count["M15"].get(symbol, 0)
        return MarketSnapshot(
            as_of=now,
            symbols=snapshots,
            bars=bars,
            bars_warmed=False,
            warm_bars_count=warm_bars_count,
            tick_status=tick_status,
            ticks_seen=ticks_seen,
            tick_age_sec=tick_age_sec,
        )
