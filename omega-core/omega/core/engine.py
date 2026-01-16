from __future__ import annotations

from omega.agent import build_agent
from omega.config.schema import CoreConfig


def run(config: CoreConfig) -> None:
    agent = build_agent(config)
    agent.run(max_ticks=config.runtime.max_ticks)
