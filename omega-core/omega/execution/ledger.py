from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import threading
from typing import Any


class ExecutionLedger:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._seen: set[str] = set()
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        self._load()

    def seen(self, key: str) -> bool:
        if not key:
            return False
        return key in self._seen

    def record(
        self,
        *,
        idempotency_key: str,
        intent_id: str,
        status: str,
        reason: str | None = None,
        ticket: int | None = None,
        retcode: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        entry = {
            "time_utc": datetime.now(timezone.utc).isoformat(),
            "idempotency_key": idempotency_key,
            "intent_id": intent_id,
            "status": status,
            "reason": reason,
            "ticket": ticket,
            "retcode": retcode,
        }
        if extra:
            entry.update(extra)
        self._mark_seen(idempotency_key, intent_id)
        line = json.dumps(entry, sort_keys=True)
        with self._lock:
            with open(self._path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def _mark_seen(self, idempotency_key: str, intent_id: str) -> None:
        if idempotency_key:
            self._seen.add(idempotency_key)
        if intent_id:
            self._seen.add(intent_id)

    def _load(self) -> None:
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    key = entry.get("idempotency_key", "")
                    intent_id = entry.get("intent_id", "")
                    self._mark_seen(str(key), str(intent_id))
        except OSError:
            return
