from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from omega.util.ids import new_id


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderStatus(str, Enum):
    SUBMITTED = "submitted"
    SKIPPED = "skipped"
    REJECTED = "rejected"


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: OrderSide
    quantity: float
    entry_type: str = "market"
    stop_loss: float | None = None
    take_profit: float | None = None
    limit_price: float | None = None
    tags: dict[str, str] = field(default_factory=dict)
    group_id: str | None = None
    intent_id: str = field(default_factory=lambda: new_id("intent"))
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        if self.idempotency_key is None:
            object.__setattr__(self, "idempotency_key", self.intent_id)


@dataclass(frozen=True)
class OrderEvent:
    intent_id: str
    status: OrderStatus
    reason: str | None = None
    details: dict[str, object] | None = None
    event_id: str = field(default_factory=lambda: new_id("order_evt"))
    time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
