from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import time


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def now(self) -> datetime:
        raise NotImplementedError

    def advance(self) -> datetime:
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:
        raise NotImplementedError


@dataclass
class DeterministicClock(Clock):
    start: datetime
    step_seconds: float
    realtime: bool = True

    def __post_init__(self) -> None:
        if self.start.tzinfo is None:
            self.start = self.start.replace(tzinfo=timezone.utc)
        self._now = self.start

    def now(self) -> datetime:
        return self._now

    def advance(self) -> datetime:
        self._now = self._now + timedelta(seconds=self.step_seconds)
        return self._now

    def sleep(self, seconds: float) -> None:
        if self.realtime:
            time.sleep(seconds)


class SystemUTCClock(Clock):
    def now(self) -> datetime:
        return utc_now()

    def advance(self) -> datetime:
        return utc_now()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)
