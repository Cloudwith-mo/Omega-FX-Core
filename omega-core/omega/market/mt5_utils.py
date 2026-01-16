from __future__ import annotations

import os
from typing import Any


def read_mt5_env() -> dict[str, str | None]:
    return {
        "login": os.environ.get("MT5_LOGIN"),
        "password": os.environ.get("MT5_PASSWORD"),
        "server": os.environ.get("MT5_SERVER"),
        "path": os.environ.get("MT5_PATH"),
    }


def initialize_mt5(mt5: Any) -> tuple[bool, str, str | None]:
    env = read_mt5_env()
    login = env["login"]
    password = env["password"]
    server = env["server"]
    path = env["path"]

    use_env = any([login, password, server])
    if use_env and not (login and password and server):
        kwargs: dict[str, object] = {}
        if path:
            kwargs["path"] = path
        ok = mt5.initialize(**kwargs) if kwargs else mt5.initialize()
        if ok:
            return True, "mt5_env_incomplete_fallback", None
        return False, "mt5_env_incomplete", None

    kwargs: dict[str, object] = {}
    if path:
        kwargs["path"] = path

    used = "default"
    if use_env:
        try:
            login_int = int(login)
        except (TypeError, ValueError):
            return False, "mt5_env_login_invalid", None
        kwargs.update({"login": login_int, "password": password, "server": server})
        used = "env"
    elif path:
        used = "path"

    ok = mt5.initialize(**kwargs) if kwargs else mt5.initialize()
    if not ok:
        return False, "mt5_initialize_failed", str(mt5.last_error())
    return True, "ok", used
