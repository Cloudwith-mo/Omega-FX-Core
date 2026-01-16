from __future__ import annotations


def size_from_stop_loss(account_equity: float, risk_fraction: float, stop_distance: float) -> float:
    if stop_distance <= 0:
        raise ValueError("stop_distance must be > 0")
    return (account_equity * risk_fraction) / stop_distance
