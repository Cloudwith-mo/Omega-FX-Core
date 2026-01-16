from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RuntimeState:
    state: str = "stopped"
    armed: bool = False

    def start(self) -> None:
        self.state = "running"

    def stop(self) -> None:
        self.state = "stopped"

    def arm(self) -> None:
        self.armed = True

    def disarm(self) -> None:
        self.armed = False

    def can_trade(self, trading_enabled: bool) -> bool:
        return self.state == "running" and self.armed and trading_enabled
