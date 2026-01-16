from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
import threading
from typing import Any

from omega.core.clock import utc_iso
from omega.util.ids import new_id


@dataclass(frozen=True)
class JournalEvent:
    event_type: str
    time: datetime
    payload: dict[str, Any]
    event_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        event_id = self.event_id or new_id("evt")
        return {
            "event_id": event_id,
            "type": self.event_type,
            "time_utc": utc_iso(self.time),
            "payload": self.payload,
        }


class FileJournal:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)

    def write(self, event: JournalEvent) -> None:
        line = json.dumps(event.to_dict(), sort_keys=True)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
