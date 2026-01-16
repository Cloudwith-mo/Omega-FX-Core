from __future__ import annotations

from datetime import datetime, timedelta, timezone


def parse_since(value: str | None, default_hours: float = 24.0) -> datetime:
    now = datetime.now(timezone.utc)
    if not value:
        return now - timedelta(hours=default_hours)
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if _looks_like_iso(text):
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return now - timedelta(hours=default_hours)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return now - _parse_duration(text, default_hours)


def _looks_like_iso(value: str) -> bool:
    return "T" in value and ":" in value


def _parse_duration(value: str, default_hours: float) -> timedelta:
    text = value.lower().strip()
    unit = text[-1:] if text else ""
    try:
        number = float(text[:-1]) if unit.isalpha() else float(text)
    except ValueError:
        return timedelta(hours=default_hours)
    if unit == "m":
        return timedelta(minutes=number)
    if unit == "h":
        return timedelta(hours=number)
    if unit == "d":
        return timedelta(days=number)
    return timedelta(hours=number)
