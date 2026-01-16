from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from omega.strategies.types import (
    LondonBreakoutEdgeConfig,
    LondonBreakoutSignalConfig,
    MomentumPinballEdgeConfig,
    MomentumPinballSignalConfig,
    TradingSession,
)


@dataclass
class TradingConfig:
    enabled: bool = False


@dataclass
class RuntimeConfig:
    armed: bool = False
    dry_run: bool = True
    market_source: str = "sim"
    tick_seconds: float = 1.0
    realtime: bool = True
    status_file: str = "omega-status.json"
    journal_file: str = "omega-journal.jsonl"
    max_ticks: int | None = None
    kill_switch_file: str = "omega-kill.switch"
    deadman_tick_sec: float = 300.0


@dataclass
class ExecutionConfig:
    mode: str = "dry_run"
    deviation_points: int = 10
    max_tick_age_sec: float = 10.0
    max_retries: int = 2
    retry_backoff_sec: float = 0.5
    reject_burst_limit: int = 5
    reject_burst_window_sec: float = 60.0
    ledger_file: str = "omega-exec-ledger.jsonl"
    magic: int = 26001
    comment_max_len: int = 31


@dataclass
class MarketConfig:
    symbols: list[str] = field(default_factory=list)


@dataclass
class RiskConfig:
    max_open_positions: int = 0
    max_risk_per_symbol: float = 0.0
    sl_policy: str = "atr_k"
    tp_policy: str = "rr_fixed"
    r_per_trade_pct: float = 0.0025
    account_equity: float = 100000.0
    atr_k: float = 1.0
    rr_multiple: float = 2.0
    min_stop_pips_by_symbol: dict[str, float] = field(default_factory=dict)
    max_spread_pips_by_symbol: dict[str, float] = field(default_factory=dict)
    min_sl_spread_multiple: float = 3.0


@dataclass
class PropConfig:
    enabled: bool = True
    provider: str = "ftmo"
    day_tz: str = "Europe/Berlin"
    daily_loss_limit_pct: float = 0.02
    max_total_loss_limit_pct: float = 0.06
    profit_target_pct: float = 0.10
    min_trading_days: int = 4
    headroom_warn_pct: list[float] = field(default_factory=lambda: [0.70, 0.85, 0.95])
    max_trades_per_day: int = 0
    max_open_positions_total: int = 0
    max_open_risk_pct: float = 0.0
    news_blackout: list[dict[str, str]] = field(default_factory=list)


@dataclass
class EdgesConfig:
    curry: LondonBreakoutEdgeConfig = field(default_factory=LondonBreakoutEdgeConfig)
    klay: LondonBreakoutEdgeConfig = field(default_factory=LondonBreakoutEdgeConfig)
    westbrook: MomentumPinballEdgeConfig = field(default_factory=MomentumPinballEdgeConfig)


@dataclass
class CoreConfig:
    trading: TradingConfig = field(default_factory=TradingConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    market: MarketConfig = field(default_factory=MarketConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    prop: PropConfig = field(default_factory=PropConfig)
    edges: EdgesConfig = field(default_factory=EdgesConfig)
    logging: dict[str, Any] = field(default_factory=dict)


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return []


def _as_bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_str(value: Any, default: str) -> str:
    if value is None:
        return default
    return str(value)


def _as_float_map(value: Any) -> dict[str, float]:
    data = _as_mapping(value)
    result: dict[str, float] = {}
    for key, raw in data.items():
        try:
            result[str(key).upper()] = float(raw)
        except (TypeError, ValueError):
            continue
    return result


def _as_float_list(value: Any, default: list[float]) -> list[float]:
    if not isinstance(value, list):
        return list(default)
    result: list[float] = []
    for item in value:
        try:
            result.append(float(item))
        except (TypeError, ValueError):
            continue
    return result if result else list(default)


def _parse_session(data: Mapping[str, Any], default_name: str, start_hour: int, end_hour: int) -> TradingSession:
    name = _as_str(data.get("name"), default_name)
    start = _as_int(data.get("start_hour"))
    end = _as_int(data.get("end_hour"))
    weekdays = _as_list(data.get("allowed_weekdays"))
    allowed_weekdays = [int(day) for day in weekdays] if weekdays else [0, 1, 2, 3, 4]
    return TradingSession(
        name=name,
        start_hour=start if start is not None else start_hour,
        end_hour=end if end is not None else end_hour,
        allowed_weekdays=tuple(allowed_weekdays),
    )


def _parse_london_signal(data: Mapping[str, Any], base: LondonBreakoutSignalConfig | None = None) -> LondonBreakoutSignalConfig:
    base_cfg = base or LondonBreakoutSignalConfig()
    return LondonBreakoutSignalConfig(
        pre_session_start_hour=_as_int(data.get("pre_session_start_hour")) or base_cfg.pre_session_start_hour,
        pre_session_end_hour=_as_int(data.get("pre_session_end_hour")) or base_cfg.pre_session_end_hour,
        breakout_buffer_pips=_as_float(data.get("breakout_buffer_pips"), base_cfg.breakout_buffer_pips),
        atr_period=_as_int(data.get("atr_period")) or base_cfg.atr_period,
        atr_filter_percentile=_as_int(data.get("atr_filter_percentile")) or base_cfg.atr_filter_percentile,
        atr_min_percentile=_as_int(data.get("atr_min_percentile")) or base_cfg.atr_min_percentile,
        trend_tf=_as_str(data.get("trend_tf"), base_cfg.trend_tf),
        trend_strength_min=_as_float(data.get("trend_strength_min"), base_cfg.trend_strength_min),
        max_trades_per_day=_as_int(data.get("max_trades_per_day")) or base_cfg.max_trades_per_day,
    )


def _parse_momentum_signal(data: Mapping[str, Any], base: MomentumPinballSignalConfig | None = None) -> MomentumPinballSignalConfig:
    base_cfg = base or MomentumPinballSignalConfig()
    return MomentumPinballSignalConfig(
        trend_ma_period=_as_int(data.get("trend_ma_period")) or base_cfg.trend_ma_period,
        rsi_period=_as_int(data.get("rsi_period")) or base_cfg.rsi_period,
        rsi_oversold=_as_int(data.get("rsi_oversold")) or base_cfg.rsi_oversold,
        rsi_overbought=_as_int(data.get("rsi_overbought")) or base_cfg.rsi_overbought,
        atr_period=_as_int(data.get("atr_period")) or base_cfg.atr_period,
        atr_filter_percentile=_as_int(data.get("atr_filter_percentile")) or base_cfg.atr_filter_percentile,
        atr_min_percentile=_as_int(data.get("atr_min_percentile")) or base_cfg.atr_min_percentile,
        max_trades_per_day=_as_int(data.get("max_trades_per_day")) or base_cfg.max_trades_per_day,
        ny_session_start_hour=_as_int(data.get("ny_session_start_hour")) or base_cfg.ny_session_start_hour,
        ny_session_end_hour=_as_int(data.get("ny_session_end_hour")) or base_cfg.ny_session_end_hour,
        require_h1_trend=_as_bool(data.get("require_h1_trend"), base_cfg.require_h1_trend),
    )


def core_config_from_dict(data: Mapping[str, Any]) -> CoreConfig:
    trading_data = _as_mapping(data.get("trading", {}))
    runtime_data = _as_mapping(data.get("runtime", {}))
    execution_data = _as_mapping(data.get("execution", {}))
    market_data = _as_mapping(data.get("market", {}))
    risk_data = _as_mapping(data.get("risk", {}))
    prop_data = _as_mapping(data.get("prop", {}))
    edges_data = _as_mapping(data.get("edges", {}))

    trading = TradingConfig(enabled=_as_bool(trading_data.get("enabled"), False))

    runtime = RuntimeConfig(
        armed=_as_bool(runtime_data.get("armed"), False),
        dry_run=_as_bool(runtime_data.get("dry_run"), True),
        market_source=_as_str(runtime_data.get("market_source"), "sim"),
        tick_seconds=_as_float(runtime_data.get("tick_seconds"), 1.0),
        realtime=_as_bool(runtime_data.get("realtime"), True),
        status_file=_as_str(runtime_data.get("status_file"), "omega-status.json"),
        journal_file=_as_str(runtime_data.get("journal_file"), "omega-journal.jsonl"),
        max_ticks=_as_int(runtime_data.get("max_ticks")),
        kill_switch_file=_as_str(runtime_data.get("kill_switch_file"), "omega-kill.switch"),
        deadman_tick_sec=_as_float(runtime_data.get("deadman_tick_sec"), 300.0),
    )

    deviation_points = _as_int(execution_data.get("deviation_points"))
    max_retries = _as_int(execution_data.get("max_retries"))
    reject_burst_limit = _as_int(execution_data.get("reject_burst_limit"))
    magic = _as_int(execution_data.get("magic"))
    comment_max_len = _as_int(execution_data.get("comment_max_len"))

    execution = ExecutionConfig(
        mode=_as_str(execution_data.get("mode"), "dry_run"),
        deviation_points=deviation_points if deviation_points is not None else 10,
        max_tick_age_sec=_as_float(execution_data.get("max_tick_age_sec"), 10.0),
        max_retries=max_retries if max_retries is not None else 2,
        retry_backoff_sec=_as_float(execution_data.get("retry_backoff_sec"), 0.5),
        reject_burst_limit=reject_burst_limit if reject_burst_limit is not None else 5,
        reject_burst_window_sec=_as_float(execution_data.get("reject_burst_window_sec"), 60.0),
        ledger_file=_as_str(execution_data.get("ledger_file"), "omega-exec-ledger.jsonl"),
        magic=magic if magic is not None else 26001,
        comment_max_len=comment_max_len if comment_max_len is not None else 31,
    )

    symbols = market_data.get("symbols", [])
    if not isinstance(symbols, list):
        symbols = []
    market = MarketConfig(symbols=[str(sym) for sym in symbols])

    risk = RiskConfig(
        max_open_positions=_as_int(risk_data.get("max_open_positions")) or 0,
        max_risk_per_symbol=_as_float(risk_data.get("max_risk_per_symbol"), 0.0),
        sl_policy=_as_str(risk_data.get("sl_policy"), "atr_k"),
        tp_policy=_as_str(risk_data.get("tp_policy"), "rr_fixed"),
        r_per_trade_pct=_as_float(risk_data.get("r_per_trade_pct"), 0.0025),
        account_equity=_as_float(risk_data.get("account_equity"), 100000.0),
        atr_k=_as_float(risk_data.get("atr_k"), 1.0),
        rr_multiple=_as_float(risk_data.get("rr_multiple"), 2.0),
        min_stop_pips_by_symbol=_as_float_map(risk_data.get("min_stop_pips_by_symbol", {})),
        max_spread_pips_by_symbol=_as_float_map(risk_data.get("max_spread_pips_by_symbol", {})),
        min_sl_spread_multiple=_as_float(risk_data.get("min_sl_spread_multiple"), 3.0),
    )

    prop = PropConfig(
        enabled=_as_bool(prop_data.get("enabled"), True),
        provider=_as_str(prop_data.get("provider"), "ftmo"),
        day_tz=_as_str(prop_data.get("day_tz"), "Europe/Berlin"),
        daily_loss_limit_pct=_as_float(prop_data.get("daily_loss_limit_pct"), 0.02),
        max_total_loss_limit_pct=_as_float(prop_data.get("max_total_loss_limit_pct"), 0.06),
        profit_target_pct=_as_float(prop_data.get("profit_target_pct"), 0.10),
        min_trading_days=_as_int(prop_data.get("min_trading_days")) or 4,
        headroom_warn_pct=_as_float_list(prop_data.get("headroom_warn_pct"), [0.70, 0.85, 0.95]),
        max_trades_per_day=_as_int(prop_data.get("max_trades_per_day")) or 0,
        max_open_positions_total=_as_int(prop_data.get("max_open_positions_total")) or 0,
        max_open_risk_pct=_as_float(prop_data.get("max_open_risk_pct"), 0.0),
        news_blackout=[dict(item) for item in _as_list(prop_data.get("news_blackout")) if isinstance(item, Mapping)],
    )

    curry_data = _as_mapping(edges_data.get("curry", {}))
    klay_data = _as_mapping(edges_data.get("klay", {}))
    westbrook_data = _as_mapping(edges_data.get("westbrook", {}))

    curry_session = _parse_session(_as_mapping(curry_data.get("session", {})), "London", 7, 13)
    klay_session = _parse_session(_as_mapping(klay_data.get("session", {})), "London", 7, 13)
    westbrook_session = _parse_session(_as_mapping(westbrook_data.get("session", {})), "Westbrook", 6, 20)

    curry_signal = _parse_london_signal(_as_mapping(curry_data.get("signal", {})))
    klay_signal = _parse_london_signal(_as_mapping(klay_data.get("signal", {})))
    westbrook_signal = _parse_momentum_signal(_as_mapping(westbrook_data.get("signal", {})))

    klay_overrides: dict[str, LondonBreakoutSignalConfig] = {}
    overrides_data = _as_mapping(klay_data.get("symbol_overrides", {}))
    for symbol, override in overrides_data.items():
        override_map = _as_mapping(override)
        klay_overrides[str(symbol).upper()] = _parse_london_signal(override_map, base=klay_signal)

    curry_symbols = [str(sym) for sym in _as_list(curry_data.get("symbols"))]
    klay_symbols = [str(sym) for sym in _as_list(klay_data.get("symbols"))]
    westbrook_symbols = [str(sym) for sym in _as_list(westbrook_data.get("symbols"))]

    edges = EdgesConfig(
        curry=LondonBreakoutEdgeConfig(
            enabled=_as_bool(curry_data.get("enabled"), False),
            symbols=curry_symbols,
            session=curry_session,
            signal=curry_signal,
        ),
        klay=LondonBreakoutEdgeConfig(
            enabled=_as_bool(klay_data.get("enabled"), False),
            symbols=klay_symbols,
            session=klay_session,
            signal=klay_signal,
            symbol_overrides=klay_overrides,
        ),
        westbrook=MomentumPinballEdgeConfig(
            enabled=_as_bool(westbrook_data.get("enabled"), False),
            symbols=westbrook_symbols,
            session=westbrook_session,
            signal=westbrook_signal,
        ),
    )

    logging_data = _as_mapping(data.get("logging", {}))

    return CoreConfig(
        trading=trading,
        runtime=runtime,
        execution=execution,
        market=market,
        risk=risk,
        prop=prop,
        edges=edges,
        logging=dict(logging_data),
    )
