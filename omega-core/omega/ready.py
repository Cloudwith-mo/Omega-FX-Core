from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
from datetime import datetime, timezone
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from omega.config.schema import CoreConfig
from omega.core.clock import SystemUTCClock
from omega.market.mt5 import MT5MarketDataProvider


@dataclass
class ReadyReport:
    ok: list[str] = field(default_factory=list)
    warn: list[str] = field(default_factory=list)
    error: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 2 if self.error else 0

    def format(self) -> str:
        lines: list[str] = []
        lines.extend([f"OK: {item}" for item in self.ok])
        lines.extend([f"WARN: {item}" for item in self.warn])
        lines.extend([f"ERROR: {item}" for item in self.error])
        return "\n".join(lines) if lines else "No checks run."


def run_ready(config: CoreConfig) -> ReadyReport:
    report = ReadyReport()

    _check_prop_config(config, report)
    _check_risk_config(config, report)

    if config.runtime.market_source != "mt5":
        report.error.append(
            f"runtime.market_source is {config.runtime.market_source}; set runtime.market_source: mt5 in config/core.yaml "
            "or run: python -m omega config set --key runtime.market_source --value mt5 --config config/core.yaml"
        )
        return report

    if importlib.util.find_spec("MetaTrader5") is None:
        report.error.append("MetaTrader5 package not found (pip install MetaTrader5)")
        return report

    symbols = _market_symbols(config)
    try:
        provider = MT5MarketDataProvider(symbols, max_tick_age_sec=10.0, clock=SystemUTCClock())
        snapshot = provider.get_snapshot()
    except Exception as exc:  # pragma: no cover - environment dependent
        report.error.append(f"MT5 feed failed: {exc}")
        _check_mt5_env(report)
        return report

    for symbol in symbols:
        status = snapshot.tick_status.get(symbol)
        if status != "ok":
            report.error.append(f"tick_status {symbol}: {status} (ensure terminal connected and symbol selected)")
    for symbol, age in snapshot.tick_age_sec.items():
        if age > 10.0:
            report.error.append(f"tick stale {symbol}: {age:.1f}s (max 10s)")

    try:
        import MetaTrader5 as mt5
    except ImportError:
        mt5 = None

    if mt5:
        for symbol in symbols:
            info = mt5.symbol_info(symbol)
            if info is None:
                report.error.append(f"symbol_info missing: {symbol} (symbol not visible)")
                continue
            if info.trade_mode == mt5.SYMBOL_TRADE_MODE_DISABLED:
                report.error.append(f"symbol not tradable: {symbol} (enable in MT5 Market Watch)")
        mt5.shutdown()

    if not report.error:
        report.ok.append("prop readiness checks passed")
    _check_mt5_env(report)

    return report


def _check_prop_config(config: CoreConfig, report: ReadyReport) -> None:
    prop = config.prop
    if not prop.enabled:
        report.error.append("prop.enabled must be true (set prop.enabled: true)")
        return
    if prop.provider.lower() != "ftmo":
        report.error.append("prop.provider must be ftmo (set prop.provider: ftmo)")
    if prop.daily_loss_limit_pct <= 0:
        report.error.append("prop.daily_loss_limit_pct must be > 0 (set prop.daily_loss_limit_pct)")
    if prop.max_total_loss_limit_pct <= 0:
        report.error.append("prop.max_total_loss_limit_pct must be > 0 (set prop.max_total_loss_limit_pct)")
    if prop.profit_target_pct <= 0:
        report.warn.append("prop.profit_target_pct is <= 0 (set prop.profit_target_pct)")
    if prop.min_trading_days < 0:
        report.error.append("prop.min_trading_days must be >= 0 (set prop.min_trading_days)")
    if not prop.headroom_warn_pct:
        report.warn.append("prop.headroom_warn_pct is empty (set prop.headroom_warn_pct)")
    else:
        for value in prop.headroom_warn_pct:
            if value <= 0 or value >= 1.0:
                report.warn.append("prop.headroom_warn_pct should be between 0 and 1")
                break
    try:
        ZoneInfo(prop.day_tz)
    except ZoneInfoNotFoundError:
        report.error.append(f"prop.day_tz invalid: {prop.day_tz} (set prop.day_tz)")
    _check_news_windows(prop.news_blackout, report)


def _check_risk_config(config: CoreConfig, report: ReadyReport) -> None:
    if config.risk.sl_policy not in {"atr_k", "breakout_structure"}:
        report.error.append("risk.sl_policy must be atr_k or breakout_structure (set risk.sl_policy)")
    if config.risk.tp_policy not in {"rr_fixed", "none"}:
        report.error.append("risk.tp_policy must be rr_fixed or none (set risk.tp_policy)")
    if config.risk.r_per_trade_pct <= 0:
        report.error.append("risk.r_per_trade_pct must be > 0 (set risk.r_per_trade_pct)")
    if config.risk.account_equity <= 0:
        report.error.append("risk.account_equity must be > 0 (set risk.account_equity)")


def _check_news_windows(windows: list[dict[str, str]], report: ReadyReport) -> None:
    for window in windows:
        start = window.get("start_utc")
        end = window.get("end_utc")
        if not start or not end:
            report.error.append("prop.news_blackout requires start_utc and end_utc (add both)")
            continue
        try:
            if start.endswith("Z"):
                start = start[:-1] + "+00:00"
            if end.endswith("Z"):
                end = end[:-1] + "+00:00"
            start_dt = datetime.fromisoformat(start).astimezone(timezone.utc)
            end_dt = datetime.fromisoformat(end).astimezone(timezone.utc)
            if start_dt >= end_dt:
                report.error.append("prop.news_blackout start_utc must be before end_utc")
        except Exception:
            report.error.append("prop.news_blackout window has invalid timestamps (ISO8601 UTC)")


def _market_symbols(config: CoreConfig) -> list[str]:
    symbols: list[str] = []
    if config.edges.curry.enabled:
        symbols.extend(config.edges.curry.symbols)
    if config.edges.klay.enabled:
        symbols.extend(config.edges.klay.symbols)
    if config.edges.westbrook.enabled:
        symbols.extend(config.edges.westbrook.symbols)
    if not symbols:
        symbols = config.market.symbols or ["EURUSD"]
    return sorted({sym.upper() for sym in symbols})


def _check_mt5_env(report: ReadyReport) -> None:
    env_keys = ["MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER", "MT5_PATH"]
    missing = [key for key in env_keys if not os.environ.get(key)]
    if missing:
        report.warn.append(f"MT5 env vars missing: {', '.join(missing)} (only required if terminal isn't authenticated)")
