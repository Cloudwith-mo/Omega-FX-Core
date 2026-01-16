from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Sequence

from omega.config.schema import CoreConfig
from omega.execution.mt5_executor import MT5Executor
from omega.execution.orders import OrderEvent, OrderIntent, OrderStatus


class DryRunExecutor:
    def __init__(self, time_source: Callable[[], datetime] | None = None) -> None:
        self._seen: set[str] = set()
        self._time_source = time_source or (lambda: datetime.now(timezone.utc))
        self._disarm_reason: str | None = None

    @property
    def disarm_reason(self) -> str | None:
        return self._disarm_reason

    def submit_intents(self, intents: Sequence[OrderIntent]) -> list[OrderEvent]:
        events: list[OrderEvent] = []
        for intent in intents:
            key = intent.idempotency_key or intent.intent_id
            if key in self._seen:
                events.append(
                    OrderEvent(
                        intent_id=intent.intent_id,
                        status=OrderStatus.SKIPPED,
                        reason="duplicate",
                        time=self._time_source(),
                    )
                )
                continue
            self._seen.add(key)
            events.append(
                OrderEvent(
                    intent_id=intent.intent_id,
                    status=OrderStatus.SKIPPED,
                    reason="dry_run",
                    time=self._time_source(),
                )
            )
        return events


def build_executor(config: CoreConfig, clock=None):
    if config.runtime.dry_run or config.execution.mode == "dry_run":
        time_source = clock.now if clock is not None else None
        return DryRunExecutor(time_source=time_source)
    if config.execution.mode == "mt5":
        return MT5Executor(config, clock=clock)
    raise ValueError(f"Unknown execution mode: {config.execution.mode}")
