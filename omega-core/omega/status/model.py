from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any, Mapping


@dataclass
class Status:
    schema_version: int
    engine_time_utc: str
    runtime: dict[str, Any]
    execution: dict[str, Any] | None
    trading: dict[str, Any]
    market: dict[str, Any]
    counts: dict[str, int]
    journal: dict[str, Any]
    last_error: str | None = None
    prop: dict[str, Any] | None = None
    positions: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "engine_time_utc": self.engine_time_utc,
            "runtime": self.runtime,
            "execution": self.execution,
            "trading": self.trading,
            "market": self.market,
            "counts": self.counts,
            "journal": self.journal,
            "last_error": self.last_error,
        }
        if self.prop is not None:
            payload["prop"] = self.prop
        if self.positions is not None:
            payload["positions"] = self.positions
        return payload


class StatusStore:
    def __init__(self, path: str) -> None:
        self._path = path
        self._status: Status | None = None
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)

    def update(self, status: Status) -> None:
        self._status = status
        _write_json_atomic(self._path, status.to_dict())

    def current(self) -> dict[str, Any]:
        return self._status.to_dict() if self._status else {}


class FileStatusProvider:
    def __init__(self, path: str) -> None:
        self._path = path

    def get_status(self) -> dict[str, Any]:
        with open(self._path, "r", encoding="utf-8") as handle:
            return json.load(handle)


def validate_status(status: Mapping[str, Any]) -> bool:
    if not isinstance(status, Mapping):
        return False
    required = [
        "schema_version",
        "engine_time_utc",
        "runtime",
        "trading",
        "market",
        "counts",
        "journal",
    ]
    for key in required:
        if key not in status:
            return False
    if not isinstance(status.get("schema_version"), int):
        return False
    if not isinstance(status.get("engine_time_utc"), str):
        return False
    if not isinstance(status.get("runtime"), Mapping):
        return False
    if "execution" in status and not isinstance(status.get("execution"), Mapping):
        return False
    execution = status.get("execution")
    if isinstance(execution, Mapping) and "mode" in execution and not isinstance(execution.get("mode"), str):
        return False
    if not isinstance(status.get("trading"), Mapping):
        return False
    if not isinstance(status.get("market"), Mapping):
        return False
    if not isinstance(status.get("counts"), Mapping):
        return False
    if not isinstance(status.get("journal"), Mapping):
        return False
    runtime = status.get("runtime", {})
    if not isinstance(runtime.get("armed"), bool):
        return False
    if not isinstance(runtime.get("dry_run"), bool):
        return False
    if not isinstance(runtime.get("state"), str):
        return False
    return True


def _write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
    os.replace(tmp_path, path)
