from __future__ import annotations

from typing import Any
import yaml

from omega.config.schema import CoreConfig, core_config_from_dict


def load_config(path: str) -> CoreConfig:
    with open(path, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError("Config root must be a mapping")
    return core_config_from_dict(data)
