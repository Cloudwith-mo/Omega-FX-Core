from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from omega.execution.orders import OrderIntent
from omega.risk.guards import BlockedIntent


@dataclass(frozen=True)
class Position:
    symbol: str
    quantity: float
    avg_price: float
    stop_loss: float | None = None
    take_profit: float | None = None


@dataclass(frozen=True)
class PositionSnapshot:
    as_of: datetime
    positions: list[Position]


class StopLossEnforcer:
    def filter_intents(self, intents: Sequence[OrderIntent]) -> tuple[list[OrderIntent], list[BlockedIntent]]:
        allowed: list[OrderIntent] = []
        blocked: list[BlockedIntent] = []
        for intent in intents:
            if intent.stop_loss is None:
                blocked.append(BlockedIntent(intent=intent, reason="stop_loss_required"))
            else:
                allowed.append(intent)
        return allowed, blocked
