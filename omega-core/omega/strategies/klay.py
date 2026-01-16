from __future__ import annotations

from omega.strategies.curry import LondonBreakoutStrategy
from omega.strategies.types import LondonBreakoutEdgeConfig


class KlayStrategy(LondonBreakoutStrategy):
    def __init__(self, config: LondonBreakoutEdgeConfig) -> None:
        strategy_ids = {
            "GBPJPY": "GBPJPY_M15_LondonBreakout_V1",
            "GBPUSD": "GBPUSD_M15_LondonBreakout_V1",
        }
        super().__init__(edge_id="klay", config=config, strategy_ids=strategy_ids)
