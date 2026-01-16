from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from omega.market.bars import Bar


def sma(values: list[float], period: int) -> float | None:
    if period <= 0 or len(values) < period:
        return None
    window = values[-period:]
    return sum(window) / float(period)


def ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    ema_vals: list[float] = [values[0]]
    for value in values[1:]:
        ema_vals.append((value * k) + (ema_vals[-1] * (1.0 - k)))
    return ema_vals


def rsi(values: list[float], period: int) -> float | None:
    if period <= 0 or len(values) <= period:
        return None
    deltas = [values[i] - values[i - 1] for i in range(1, len(values))]
    recent = deltas[-period:]
    gains = [delta for delta in recent if delta > 0]
    losses = [-delta for delta in recent if delta < 0]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def atr_series(bars: list[Bar], period: int) -> list[float | None]:
    if period <= 0:
        return [None for _ in bars]
    trs: list[float] = []
    for idx, bar in enumerate(bars):
        if idx == 0:
            tr = bar.high - bar.low
        else:
            prev_close = bars[idx - 1].close
            tr = max(
                bar.high - bar.low,
                abs(bar.high - prev_close),
                abs(bar.low - prev_close),
            )
        trs.append(tr)
    atr_vals: list[float | None] = []
    for idx in range(len(trs)):
        if idx + 1 < period:
            atr_vals.append(None)
            continue
        window = trs[idx + 1 - period : idx + 1]
        atr_vals.append(sum(window) / float(period))
    return atr_vals


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    if pct <= 0:
        return min(values)
    if pct >= 100:
        return max(values)
    ordered = sorted(values)
    rank = (len(ordered) - 1) * (pct / 100.0)
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def atr_filter(atr_values: list[float | None], percentile_value: float) -> bool:
    valid = [val for val in atr_values if val is not None]
    if not valid:
        return False
    current = atr_values[-1]
    if current is None:
        return False
    threshold = percentile(valid, percentile_value)
    if threshold is None:
        return False
    return current > threshold


def atr_rising(atr_values: list[float | None]) -> bool:
    if len(atr_values) < 2:
        return False
    current = atr_values[-1]
    prev = atr_values[-2]
    if current is None or prev is None:
        return False
    return current > prev


def resample_bars(bars: list[Bar], timeframe_minutes: int) -> list[Bar]:
    if not bars:
        return []
    buckets: dict[datetime, list[Bar]] = {}
    for bar in bars:
        ts = bar.time
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        minute = ts.minute - (ts.minute % timeframe_minutes)
        key = ts.replace(minute=minute, second=0, microsecond=0)
        buckets.setdefault(key, []).append(bar)
    resampled: list[Bar] = []
    for key in sorted(buckets.keys()):
        group = buckets[key]
        resampled.append(
            Bar(
                time=key,
                open=group[0].open,
                high=max(b.high for b in group),
                low=min(b.low for b in group),
                close=group[-1].close,
                volume=sum(b.volume for b in group),
            )
        )
    return resampled
