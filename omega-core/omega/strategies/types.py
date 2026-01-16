from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Mapping, Sequence


@dataclass(frozen=True)
class TradingSession:
    name: str
    start_hour: int
    end_hour: int
    allowed_weekdays: Sequence[int] = (0, 1, 2, 3, 4)


def in_session(dt: datetime, session: TradingSession) -> bool:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=None)
    if dt.weekday() not in session.allowed_weekdays:
        return False
    return session.start_hour <= dt.hour < session.end_hour


def get_pip_size(symbol: str) -> float:
    sym = (symbol or "").upper().strip()
    if len(sym) == 6 and sym.isalpha():
        return 0.01 if sym.endswith("JPY") else 0.0001
    if sym == "XAUUSD":
        return 0.01
    return 0.0001


@dataclass(frozen=True)
class LondonBreakoutSignalConfig:
    pre_session_start_hour: int = 0
    pre_session_end_hour: int = 7
    breakout_buffer_pips: float = 0.0
    atr_period: int = 14
    atr_filter_percentile: int = 50
    atr_min_percentile: int = 40
    trend_tf: str = "H1"
    trend_strength_min: float = 0.0
    max_trades_per_day: int = 2


@dataclass(frozen=True)
class MomentumPinballSignalConfig:
    trend_ma_period: int = 10
    rsi_period: int = 2
    rsi_oversold: int = 40
    rsi_overbought: int = 90
    atr_period: int = 14
    atr_filter_percentile: int = 75
    atr_min_percentile: int = 20
    max_trades_per_day: int = 10
    ny_session_start_hour: int = 6
    ny_session_end_hour: int = 20
    require_h1_trend: bool = False


@dataclass
class LondonBreakoutEdgeConfig:
    enabled: bool = False
    symbols: list[str] = field(default_factory=list)
    session: TradingSession | None = None
    signal: LondonBreakoutSignalConfig = field(default_factory=LondonBreakoutSignalConfig)
    symbol_overrides: dict[str, LondonBreakoutSignalConfig] = field(default_factory=dict)


@dataclass
class MomentumPinballEdgeConfig:
    enabled: bool = False
    symbols: list[str] = field(default_factory=list)
    session: TradingSession | None = None
    signal: MomentumPinballSignalConfig = field(default_factory=MomentumPinballSignalConfig)
