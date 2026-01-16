from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Sequence

from omega.core.clock import Clock, SystemUTCClock
from omega.market.bars import Bar, BarBuilder, floor_time
from omega.market.snapshot import MarketSnapshot, SymbolSnapshot
from omega.market.mt5_utils import initialize_mt5


class MT5MarketDataProvider:
    def __init__(
        self,
        symbols: Sequence[str],
        max_tick_age_sec: float = 10.0,
        warmup_bars: int = 50,
        clock: Clock | None = None,
    ) -> None:
        try:
            import MetaTrader5 as mt5
        except ImportError as exc:  # pragma: no cover - guarded by doctor
            raise RuntimeError("MetaTrader5 package not available") from exc

        self._mt5 = mt5
        self._clock = clock or SystemUTCClock()
        self._max_tick_age_sec = max_tick_age_sec
        self._symbols = sorted({str(sym).upper() for sym in (symbols or ["EURUSD"])})
        self._bar_builders: dict[str, dict[str, BarBuilder]] = {
            symbol: {"M5": BarBuilder(5), "M15": BarBuilder(15)} for symbol in self._symbols
        }
        self._warm_bars_count: dict[str, dict[str, int]] = {"M5": {}, "M15": {}}
        self._bars_warmed = False
        self._ticks_seen: dict[str, int] = {symbol: 0 for symbol in self._symbols}
        self._last_tick_time: dict[str, datetime | None] = {symbol: None for symbol in self._symbols}
        self._symbol_selected: dict[str, bool] = {symbol: False for symbol in self._symbols}
        self._logger = logging.getLogger("omega.market.mt5")
        for symbol in self._symbols:
            self._warm_bars_count["M5"][symbol] = 0
            self._warm_bars_count["M15"][symbol] = 0

        ok, reason, detail = initialize_mt5(self._mt5)
        if not ok:
            detail_text = f" ({detail})" if detail else ""
            raise RuntimeError(f"MT5 initialize failed: {reason}{detail_text}")

        for symbol in self._symbols:
            self._symbol_selected[symbol] = bool(self._mt5.symbol_select(symbol, True))
            if not self._symbol_selected[symbol]:
                self._logger.warning("MT5 symbol_select failed: %s", symbol)

        self._warm_start_bars(warmup_bars)

    def get_snapshot(self) -> MarketSnapshot:
        as_of = self._clock.now()
        snapshots: dict[str, SymbolSnapshot] = {}
        bars: dict[str, dict[str, list]] = {"M5": {}, "M15": {}}
        warm_bars_count: dict[str, dict[str, int]] = {"M5": {}, "M15": {}}
        tick_status: dict[str, str] = {}
        ticks_seen: dict[str, int] = {}
        tick_age_sec: dict[str, float] = {}

        for symbol in self._symbols:
            if not self._symbol_selected.get(symbol, False):
                tick_status[symbol] = "symbol_not_selected"
                ticks_seen[symbol] = self._ticks_seen.get(symbol, 0)
                bars["M5"][symbol] = []
                bars["M15"][symbol] = []
                continue

            tick = self._mt5.symbol_info_tick(symbol)
            if tick is None:
                tick_status[symbol] = "no_ticks"
                ticks_seen[symbol] = self._ticks_seen.get(symbol, 0)
                bars["M5"][symbol] = []
                bars["M15"][symbol] = []
                continue

            tick_time = datetime.fromtimestamp(tick.time, tz=timezone.utc)
            age = (as_of - tick_time).total_seconds()
            if age < 0:
                age = 0.0
            tick_age_sec[symbol] = age

            if age > self._max_tick_age_sec:
                tick_status[symbol] = "tick_stale"
            else:
                tick_status[symbol] = "ok"

            last_seen = self._last_tick_time.get(symbol)
            if last_seen is None or tick_time > last_seen:
                self._ticks_seen[symbol] = self._ticks_seen.get(symbol, 0) + 1
                self._last_tick_time[symbol] = tick_time
            ticks_seen[symbol] = self._ticks_seen[symbol]

            bid = float(tick.bid) if tick.bid else 0.0
            ask = float(tick.ask) if tick.ask else 0.0
            if tick.last:
                last = float(tick.last)
            elif bid and ask:
                last = (bid + ask) / 2.0
            else:
                last = 0.0
            spread = (ask - bid) if bid and ask else 0.0

            snapshots[symbol] = SymbolSnapshot(
                symbol=symbol,
                bid=bid,
                ask=ask,
                last=last,
                spread=spread,
                time=tick_time,
            )

            if tick_status[symbol] == "ok" and last > 0:
                builders = self._bar_builders[symbol]
                builders["M5"].update(tick_time, last)
                builders["M15"].update(tick_time, last)
                bars["M5"][symbol] = builders["M5"].closed_bars()
                bars["M15"][symbol] = builders["M15"].closed_bars()
            else:
                bars["M5"][symbol] = []
                bars["M15"][symbol] = []
            warm_bars_count["M5"][symbol] = self._warm_bars_count["M5"].get(symbol, 0)
            warm_bars_count["M15"][symbol] = self._warm_bars_count["M15"].get(symbol, 0)

        return MarketSnapshot(
            as_of=as_of,
            symbols=snapshots,
            bars=bars,
            bars_warmed=self._bars_warmed,
            warm_bars_count=warm_bars_count,
            tick_status=tick_status,
            ticks_seen=ticks_seen,
            tick_age_sec=tick_age_sec,
        )

    def _warm_start_bars(self, warmup_bars: int) -> None:
        if warmup_bars <= 0:
            return
        now = self._clock.now()
        count_any = False
        for symbol in self._symbols:
            if not self._symbol_selected.get(symbol, False):
                self._warm_bars_count["M5"][symbol] = 0
                self._warm_bars_count["M15"][symbol] = 0
                continue
            self._warm_bars_count["M5"][symbol] = self._seed_rates(
                symbol,
                "M5",
                5,
                self._mt5.TIMEFRAME_M5,
                warmup_bars,
                now,
            )
            self._warm_bars_count["M15"][symbol] = self._seed_rates(
                symbol,
                "M15",
                15,
                self._mt5.TIMEFRAME_M15,
                warmup_bars,
                now,
            )
            if self._warm_bars_count["M5"][symbol] > 0 or self._warm_bars_count["M15"][symbol] > 0:
                count_any = True
        self._bars_warmed = count_any

    def _seed_rates(
        self,
        symbol: str,
        timeframe: str,
        minutes: int,
        mt5_tf,
        warmup_bars: int,
        now: datetime,
    ) -> int:
        rates = self._mt5.copy_rates_from_pos(symbol, mt5_tf, 0, warmup_bars)
        if rates is None:
            return 0
        current_start = floor_time(now, minutes)
        bars: list[Bar] = []
        for rate in rates:
            bar_time = datetime.fromtimestamp(rate["time"], tz=timezone.utc)
            if bar_time >= current_start:
                continue
            volume = 0.0
            if hasattr(rate, "dtype") and rate.dtype.names:
                if "tick_volume" in rate.dtype.names:
                    volume = float(rate["tick_volume"])
                elif "real_volume" in rate.dtype.names:
                    volume = float(rate["real_volume"])
            bars.append(
                Bar(
                    time=bar_time,
                    open=float(rate["open"]),
                    high=float(rate["high"]),
                    low=float(rate["low"]),
                    close=float(rate["close"]),
                    volume=volume,
                )
            )
        builder = self._bar_builders[symbol][timeframe]
        builder.seed_closed_bars(bars)
        return len(bars)
