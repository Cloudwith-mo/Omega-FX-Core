from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RiskCaps:
    max_open_positions: int
    max_risk_per_symbol: float
