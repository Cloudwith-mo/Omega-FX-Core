from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from typing import Any

from omega.config.loader import load_config
from omega.util.timeparse import parse_since


def run_explain(config_path: str, since: str | None, top: int = 3) -> dict[str, Any]:
    config = load_config(config_path)
    since_dt = parse_since(since)
    journal_path = config.runtime.journal_file
    reasons: Counter[str] = Counter()

    if os.path.exists(journal_path):
        with open(journal_path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                time_utc = _parse_time(event.get("time_utc"))
                if time_utc is None or time_utc < since_dt:
                    continue
                payload = event.get("payload", {}) or {}
                if event.get("type") == "blocked_intent":
                    reason = payload.get("reason") or "unknown"
                    reasons[reason] += 1
                if event.get("type") == "order":
                    status = payload.get("status")
                    if status == "rejected":
                        reason = payload.get("reason") or "unknown"
                        reasons[reason] += 1

    top_reasons = [{"reason": reason, "count": count} for reason, count in reasons.most_common(top)]
    return {
        "since_utc": since_dt.isoformat(),
        "journal_path": journal_path,
        "top_reasons": top_reasons,
    }


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
