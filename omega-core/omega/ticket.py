from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import json
from typing import Any

from omega.config.loader import load_config
from omega.execution.attribution import parse_comment_tags
from omega.market.mt5_utils import initialize_mt5


def run_ticket_lookup(config_path: str, ticket: int) -> dict[str, Any]:
    config = load_config(config_path)
    ledger_entries = _load_ledger_entries(config.execution.ledger_file)
    matches = _match_ledger_entries(ledger_entries, ticket)

    mt5_info = _mt5_lookup(config.runtime.market_source, ticket)
    short_id = mt5_info.get("comment_tags", {}).get("intent_id")
    if short_id:
        _extend_matches_by_short_id(matches, ledger_entries, short_id)

    return {
        "ticket": ticket,
        "ledger_path": config.execution.ledger_file,
        "ledger_matches": matches,
        "mt5": mt5_info,
    }


def _load_ledger_entries(path: str) -> list[dict[str, Any]]:
    if not path or not os.path.exists(path):
        return []
    entries: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                entries.append(entry)
    except OSError:
        return entries
    return entries


def _match_ledger_entries(entries: list[dict[str, Any]], ticket: int) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    seen: set[tuple[object, ...]] = set()
    for entry in entries:
        if not _ticket_matches(entry, ticket):
            continue
        _append_match(matches, seen, entry, source="ledger_ticket")
    return matches


def _extend_matches_by_short_id(
    matches: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    short_id: str,
) -> None:
    seen = {_match_key(match) for match in matches}
    for entry in entries:
        intent_id = entry.get("intent_id") or ""
        if not intent_id or not str(intent_id).endswith(short_id):
            continue
        _append_match(matches, seen, entry, source="ledger_short_id")


def _ticket_matches(entry: dict[str, Any], ticket: int) -> bool:
    if ticket <= 0:
        return False
    for key in ("ticket", "order_id", "deal_id"):
        value = _int_value(entry.get(key))
        if value == ticket:
            return True
    return False


def _append_match(
    matches: list[dict[str, Any]],
    seen: set[tuple[object, ...]],
    entry: dict[str, Any],
    source: str,
) -> None:
    match = _format_match(entry, source)
    key = _match_key(match)
    if key in seen:
        return
    seen.add(key)
    matches.append(match)


def _match_key(match: dict[str, Any]) -> tuple[object, ...]:
    return (
        match.get("intent_id"),
        match.get("status"),
        match.get("ticket"),
        match.get("order_id"),
        match.get("deal_id"),
        match.get("source"),
    )


def _format_match(entry: dict[str, Any], source: str) -> dict[str, Any]:
    attr = entry.get("attribution") or {}
    return {
        "source": source,
        "time_utc": entry.get("time_utc"),
        "status": entry.get("status"),
        "reason": entry.get("reason"),
        "intent_id": entry.get("intent_id"),
        "edge_id": attr.get("edge_id"),
        "strategy_id": attr.get("strategy_id"),
        "symbol": attr.get("symbol"),
        "timeframe": attr.get("timeframe"),
        "session_id": attr.get("session_id"),
        "group_id": attr.get("group_id"),
        "ticket": entry.get("ticket"),
        "order_id": entry.get("order_id"),
        "deal_id": entry.get("deal_id"),
        "comment": entry.get("comment"),
        "fill_mode": entry.get("fill_mode"),
        "fill_mode_name": entry.get("fill_mode_name"),
        "retcode": entry.get("retcode"),
    }


def _int_value(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mt5_lookup(market_source: str, ticket: int) -> dict[str, Any]:
    if market_source != "mt5":
        return {"ok": False, "reason": "market_source_not_mt5"}
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return {"ok": False, "reason": "mt5_package_missing"}

    ok, reason, detail = initialize_mt5(mt5)
    if not ok:
        detail_text = f" ({detail})" if detail else ""
        return {"ok": False, "reason": f"mt5_init_failed:{reason}{detail_text}"}

    try:
        position = _find_position(mt5, ticket)
        deal = _find_history_deal(mt5, ticket)
        order = _find_history_order(mt5, ticket)
        comment = ""
        if position and position.get("comment"):
            comment = str(position.get("comment") or "")
        elif deal and deal.get("comment"):
            comment = str(deal.get("comment") or "")
        elif order and order.get("comment"):
            comment = str(order.get("comment") or "")
        tags = parse_comment_tags(comment) if comment else {}
        return {
            "ok": True,
            "position": position,
            "deal": deal,
            "order": order,
            "comment_tags": tags,
        }
    finally:
        mt5.shutdown()


def _find_position(mt5, ticket: int) -> dict[str, Any] | None:
    positions = mt5.positions_get(ticket=ticket)
    if not positions:
        return None
    pos = positions[0]
    return {
        "ticket": int(getattr(pos, "ticket", 0) or 0),
        "symbol": getattr(pos, "symbol", ""),
        "volume": float(getattr(pos, "volume", 0.0)),
        "type": int(getattr(pos, "type", 0) or 0),
        "price_open": float(getattr(pos, "price_open", 0.0)),
        "sl": float(getattr(pos, "sl", 0.0)),
        "tp": float(getattr(pos, "tp", 0.0)),
        "comment": getattr(pos, "comment", ""),
        "magic": int(getattr(pos, "magic", 0) or 0),
        "profit": float(getattr(pos, "profit", 0.0)),
    }


def _find_history_deal(mt5, ticket: int) -> dict[str, Any] | None:
    deals = mt5.history_deals_get(ticket=ticket)
    if deals is None:
        since = datetime.now(timezone.utc) - timedelta(days=7)
        deals = mt5.history_deals_get(since, datetime.now(timezone.utc))
    if not deals:
        return None
    for deal in deals:
        deal_id = int(getattr(deal, "deal", 0) or 0)
        order_id = int(getattr(deal, "order", 0) or 0)
        if ticket in (deal_id, order_id):
            return _format_deal(deal)
    return None


def _find_history_order(mt5, ticket: int) -> dict[str, Any] | None:
    orders = mt5.history_orders_get(ticket=ticket)
    if orders is None:
        since = datetime.now(timezone.utc) - timedelta(days=7)
        orders = mt5.history_orders_get(since, datetime.now(timezone.utc))
    if not orders:
        return None
    for order in orders:
        order_id = int(getattr(order, "ticket", 0) or 0)
        if order_id == ticket:
            return _format_order(order)
    return None


def _format_deal(deal) -> dict[str, Any]:
    return {
        "deal": int(getattr(deal, "deal", 0) or 0),
        "order": int(getattr(deal, "order", 0) or 0),
        "symbol": getattr(deal, "symbol", ""),
        "volume": float(getattr(deal, "volume", 0.0)),
        "price": float(getattr(deal, "price", 0.0)),
        "comment": getattr(deal, "comment", ""),
        "profit": float(getattr(deal, "profit", 0.0)),
        "time": _format_mt5_time(getattr(deal, "time", None)),
    }


def _format_order(order) -> dict[str, Any]:
    return {
        "ticket": int(getattr(order, "ticket", 0) or 0),
        "symbol": getattr(order, "symbol", ""),
        "volume": float(getattr(order, "volume_current", 0.0)),
        "price": float(getattr(order, "price_open", 0.0)),
        "comment": getattr(order, "comment", ""),
        "time": _format_mt5_time(getattr(order, "time_setup", None)),
    }


def _format_mt5_time(value: object) -> str | None:
    if value is None:
        return None
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()
