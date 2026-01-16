from __future__ import annotations

from typing import Any

from omega.config.loader import load_config
from omega.execution.mt5_executor import MT5Executor


def run_flatten(config_path: str, dry_run: bool) -> dict[str, Any]:
    config = load_config(config_path)
    if config.execution.mode != "mt5":
        return {"ok": False, "error": "execution.mode not mt5", "exit_code": 2}
    executor = MT5Executor(config)
    summary = executor.flatten_omega_positions(dry_run=dry_run)
    return {"ok": True, "dry_run": dry_run, "flatten_summary": summary}
