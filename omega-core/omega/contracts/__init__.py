from __future__ import annotations

from typing import Protocol, Sequence

from omega.execution.orders import OrderEvent, OrderIntent
from omega.market.snapshot import MarketSnapshot
from omega.risk.guards import BlockedIntent, RiskDecision
from omega.util.journal import JournalEvent


class MarketDataProvider(Protocol):
    def get_snapshot(self) -> MarketSnapshot:
        ...


class Strategy(Protocol):
    name: str

    def generate(self, snapshot: MarketSnapshot) -> list[OrderIntent]:
        ...


class RiskManager(Protocol):
    def evaluate(self, intents: Sequence[OrderIntent], snapshot: MarketSnapshot) -> RiskDecision:
        ...


class Executor(Protocol):
    def submit_intents(self, intents: Sequence[OrderIntent]) -> list[OrderEvent]:
        ...


class PositionManager(Protocol):
    def filter_intents(self, intents: Sequence[OrderIntent]) -> tuple[list[OrderIntent], list[BlockedIntent]]:
        ...


class Journal(Protocol):
    def write(self, event: JournalEvent) -> None:
        ...


class StatusProvider(Protocol):
    def get_status(self) -> dict:
        ...
