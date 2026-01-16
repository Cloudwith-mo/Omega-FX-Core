from __future__ import annotations

from omega.config.schema import CoreConfig
from omega.strategies.curry import CurryStrategy
from omega.strategies.klay import KlayStrategy
from omega.strategies.westbrook import WestbrookStrategy


STRATEGY_REGISTRY = {
    "curry": CurryStrategy,
    "klay": KlayStrategy,
    "westbrook": WestbrookStrategy,
}


def build_strategies(config: CoreConfig) -> list:
    strategies: list = []
    if config.edges.curry.enabled:
        strategies.append(CurryStrategy(config.edges.curry))
    if config.edges.klay.enabled:
        strategies.append(KlayStrategy(config.edges.klay))
    if config.edges.westbrook.enabled:
        strategies.append(WestbrookStrategy(config.edges.westbrook))
    return strategies
