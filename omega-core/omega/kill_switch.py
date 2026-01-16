from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any

from omega.config.loader import load_config
from omega.execution.mt5_executor import MT5Executor


def run_kill(config_path: str, flatten: bool, reason: str | None = None) -> dict[str, Any]:
    config = load_config(config_path)
    path = config.runtime.kill_switch_file
    if not path:
        return {"ok": False, "error": "kill_switch_path_missing", "exit_code": 2}

    payload = {"time_utc": datetime.now(timezone.utc).isoformat(), "reason": reason or "manual"}
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)

    report: dict[str, Any] = {"ok": True, "kill_switch_file": path, "flatten_requested": flatten}
    if flatten:
        if config.execution.mode != "mt5":
            report["flatten_error"] = "execution.mode not mt5"
        else:
            executor = MT5Executor(config)
            summary = executor.flatten_omega_positions(dry_run=False)
            report["flatten_summary"] = summary
            report["positions_closed"] = summary.get("closed")
    return report
