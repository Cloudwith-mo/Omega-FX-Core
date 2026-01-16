from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
import os
import sys
from omega.config.schema import CoreConfig
from omega.market.mt5_utils import initialize_mt5


@dataclass
class DoctorReport:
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


def _check_dir_writable(path: str) -> tuple[bool, str]:
    directory = os.path.dirname(path) or "."
    if not os.path.isdir(directory):
        return False, f"directory does not exist: {directory}"
    if not os.access(directory, os.W_OK):
        return False, f"directory not writable: {directory}"
    return True, directory


def _mt5_present() -> bool:
    return importlib.util.find_spec("MetaTrader5") is not None


def _mt5_connect(symbols: list[str]) -> tuple[bool, str]:
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return False, "MetaTrader5 package not available"

    ok, reason, detail = initialize_mt5(mt5)
    if not ok:
        detail_text = f" ({detail})" if detail else ""
        return False, f"MT5 initialize failed: {reason}{detail_text}"

    unavailable: list[str] = []
    for symbol in symbols:
        if not mt5.symbol_select(symbol, True):
            unavailable.append(symbol)
    mt5.shutdown()

    if unavailable:
        return False, f"symbols unavailable: {', '.join(sorted(unavailable))}"
    return True, "MT5 connected"


def run_doctor(config: CoreConfig) -> DoctorReport:
    report = DoctorReport()

    if sys.version_info < (3, 10):
        report.error.append("Python 3.10+ required")
    else:
        report.ok.append(f"Python {sys.version_info.major}.{sys.version_info.minor} detected")

    report.ok.append(f"runtime.market_source: {config.runtime.market_source}")
    if config.runtime.market_source == "mt5":
        report.ok.append("Doctor checks MT5 connectivity only when market_source=mt5")
    else:
        report.warn.append("Doctor checks MT5 connectivity only when market_source=mt5")

    if config.runtime.tick_seconds <= 0:
        report.error.append("runtime.tick_seconds must be > 0")
    else:
        report.ok.append("runtime.tick_seconds valid")

    ok, msg = _check_dir_writable(config.runtime.status_file)
    if ok:
        report.ok.append(f"status file path writable: {config.runtime.status_file}")
    else:
        report.error.append(msg)

    ok, msg = _check_dir_writable(config.runtime.journal_file)
    if ok:
        report.ok.append(f"journal file path writable: {config.runtime.journal_file}")
    else:
        report.error.append(msg)

    mt5_present = _mt5_present()
    if mt5_present:
        report.ok.append("MetaTrader5 package detected")
    else:
        if config.execution.mode == "mt5" or config.runtime.market_source == "mt5":
            report.error.append("MetaTrader5 package not found")
        else:
            report.warn.append("MetaTrader5 package not found (dry-run mode)")

    if config.runtime.dry_run:
        report.ok.append("dry-run enabled")

    if config.runtime.market_source == "mt5":
        symbols = config.market.symbols
        if not symbols:
            symbols = []
            if config.edges.curry.enabled:
                symbols.extend(config.edges.curry.symbols)
            if config.edges.klay.enabled:
                symbols.extend(config.edges.klay.symbols)
            if config.edges.westbrook.enabled:
                symbols.extend(config.edges.westbrook.symbols)
        symbols = sorted({sym.upper() for sym in symbols}) or ["EURUSD"]
        if mt5_present:
            ok, msg = _mt5_connect(symbols)
            if ok:
                report.ok.append(msg)
            else:
                report.error.append(msg)

    return report
