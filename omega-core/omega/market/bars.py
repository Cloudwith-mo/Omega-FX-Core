from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class Bar:
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


def floor_time(dt: datetime, timeframe_minutes: int) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    minute = dt.minute - (dt.minute % timeframe_minutes)
    return dt.replace(minute=minute, second=0, microsecond=0)


class BarBuilder:
    def __init__(self, timeframe_minutes: int, max_bars: int = 500) -> None:
        self._timeframe = timeframe_minutes
        self._max_bars = max_bars
        self._current_start: datetime | None = None
        self._open: float | None = None
        self._high: float | None = None
        self._low: float | None = None
        self._close: float | None = None
        self._volume: float = 0.0
        self._closed: list[Bar] = []

    def update(self, time: datetime, price: float, volume: float = 1.0) -> Bar | None:
        bar_start = floor_time(time, self._timeframe)
        if self._current_start is None:
            self._start_new(bar_start, price, volume)
            return None
        if bar_start == self._current_start:
            self._update_current(price, volume)
            return None
        if bar_start < self._current_start:
            return None

        closed = self._close_current()
        self._start_new(bar_start, price, volume)
        if closed is not None:
            self._closed.append(closed)
            if len(self._closed) > self._max_bars:
                self._closed = self._closed[-self._max_bars :]
        return closed

    def seed_closed_bars(self, bars: list[Bar]) -> None:
        self._closed = list(bars)[-self._max_bars :]
        self._current_start = None
        self._open = None
        self._high = None
        self._low = None
        self._close = None
        self._volume = 0.0

    def closed_bars(self) -> list[Bar]:
        return list(self._closed)

    def _start_new(self, start: datetime, price: float, volume: float) -> None:
        self._current_start = start
        self._open = price
        self._high = price
        self._low = price
        self._close = price
        self._volume = volume

    def _update_current(self, price: float, volume: float) -> None:
        if self._open is None:
            self._open = price
        if self._high is None or price > self._high:
            self._high = price
        if self._low is None or price < self._low:
            self._low = price
        self._close = price
        self._volume += volume

    def _close_current(self) -> Bar | None:
        if self._current_start is None or self._open is None or self._high is None or self._low is None or self._close is None:
            return None
        return Bar(
            time=self._current_start,
            open=self._open,
            high=self._high,
            low=self._low,
            close=self._close,
            volume=self._volume,
        )
