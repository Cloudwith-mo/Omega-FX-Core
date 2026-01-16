from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from omega.config.loader import load_config
from omega.execution.attribution import parse_comment_tags
from omega.market.mt5_utils import initialize_mt5
from omega.util.timeparse import parse_since


def run_report(config_path: str, since: str | None) -> dict[str, Any]:
    config = load_config(config_path)
    since_dt = parse_since(since)
    journal_path = config.runtime.journal_file
    edges: dict[str, dict[str, Any]] = {}
    blocked_global: Counter[str] = Counter()

    def bucket(edge_id: str | None) -> dict[str, Any]:
        key = (edge_id or "unknown").lower()
        if key not in edges:
            edges[key] = {
                "edge_id": key,
                "intents": 0,
                "attempts": 0,
                "rejects": 0,
                "fills": 0,
                "pnl": None,
                "blocked_by_reason": Counter(),
                "by_symbol": Counter(),
                "by_group": Counter(),
                "by_session": Counter(),
                "by_timeframe": Counter(),
                "_intent_ids": set(),
                "_intent_by_symbol": {},
                "_intent_by_group": {},
                "_intent_by_session": {},
                "_intent_by_timeframe": {},
            }
        return edges[key]

    if os.path.exists(journal_path):
        with open(journal_path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                time_utc = _parse_time(event.get("time_utc"))
                if time_utc is None or time_utc < since_dt:
                    continue
                payload = event.get("payload", {}) or {}
                edge_id = payload.get("edge_id")
                entry = bucket(edge_id)
                intent_id = payload.get("intent_id")
                symbol = payload.get("symbol")
                group_id = payload.get("group_id")
                session_id = payload.get("session_id")
                timeframe = payload.get("timeframe")
                if intent_id:
                    entry["_intent_ids"].add(intent_id)
                    _track_intent(entry["_intent_by_symbol"], symbol, intent_id)
                    _track_intent(entry["_intent_by_group"], group_id, intent_id)
                    _track_intent(entry["_intent_by_session"], session_id, intent_id)
                    _track_intent(entry["_intent_by_timeframe"], timeframe, intent_id)
                if event.get("type") == "blocked_intent":
                    reason = payload.get("reason") or "unknown"
                    entry["blocked_by_reason"][reason] += 1
                    blocked_global[reason] += 1
                if event.get("type") == "order":
                    status = payload.get("status") or ""
                    reason = payload.get("reason") or ""
                    if reason != "duplicate":
                        entry["attempts"] += 1
                    if status == "rejected":
                        entry["rejects"] += 1
                        if reason:
                            entry["blocked_by_reason"][reason] += 1
                            blocked_global[reason] += 1

    for entry in edges.values():
        entry["intents"] = len(entry["_intent_ids"])
        entry["blocked_by_reason"] = dict(entry["blocked_by_reason"])
        entry["by_symbol"] = _finalize_counter(entry["_intent_by_symbol"])
        entry["by_group"] = _finalize_counter(entry["_intent_by_group"])
        entry["by_session"] = _finalize_counter(entry["_intent_by_session"])
        entry["by_timeframe"] = _finalize_counter(entry["_intent_by_timeframe"])
        for key in list(entry.keys()):
            if key.startswith("_"):
                entry.pop(key, None)

    ledger_entries = _load_ledger_entries(config.execution.ledger_file)
    ledger_intents = {entry.get("intent_id") for entry in ledger_entries if entry.get("intent_id")}
    mt5_result = _mt5_deals_report(config, since_dt, ledger_entries)
    if mt5_result.get("ok"):
        for edge_id, stats in mt5_result.get("by_edge", {}).items():
            entry = bucket(edge_id)
            entry["fills"] = stats.get("fills", 0)
            entry["pnl"] = stats.get("pnl")

    report = {
        "since_utc": since_dt.isoformat(),
        "journal_path": journal_path,
        "edges": sorted(edges.values(), key=lambda item: item["edge_id"]),
        "top_blocked_reasons": _top_reasons(blocked_global),
        "ledger_path": config.execution.ledger_file,
        "ledger_intents": len(ledger_intents),
        "mt5": mt5_result,
        "definitions": {
            "fills": "closed deals matched to Omega intents (open positions are tracked separately)",
            "open_positions": "current open positions matched to Omega intents",
            "open_pnl": "current PnL on matched open positions",
        },
    }
    return report


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _mt5_deals_report(config, since_dt: datetime, ledger_entries: list[dict[str, Any]]) -> dict[str, Any]:
    if config.runtime.market_source != "mt5":
        return {"ok": False, "reason": "market_source_not_mt5"}
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return {"ok": False, "reason": "mt5_package_missing"}

    ok, reason, detail = initialize_mt5(mt5)
    if not ok:
        detail_text = f" ({detail})" if detail else ""
        return {"ok": False, "reason": f"mt5_init_failed:{reason}{detail_text}"}

    now = datetime.now(timezone.utc)
    deals = mt5.history_deals_get(since_dt, now)
    if deals is None:
        mt5.shutdown()
        return {"ok": False, "reason": "history_deals_unavailable"}
    positions = mt5.positions_get()
    if positions is None:
        positions = []

    entry_in = getattr(mt5, "DEAL_ENTRY_IN", None)
    deal_type_buy = getattr(mt5, "DEAL_TYPE_BUY", None)
    deal_type_sell = getattr(mt5, "DEAL_TYPE_SELL", None)

    by_edge: dict[str, dict[str, Any]] = {}
    by_symbol: dict[str, dict[str, int]] = {}
    by_group: dict[str, dict[str, int]] = {}
    by_session: dict[str, dict[str, int]] = {}
    matched = 0
    positions_matched = 0
    open_positions_total = 0
    open_pnl_total = 0.0

    ledger_by_order: dict[int, dict[str, Any]] = {}
    ledger_by_deal: dict[int, dict[str, Any]] = {}
    ledger_by_short: dict[str, dict[str, Any]] = {}
    for entry in ledger_entries:
        attr = entry.get("attribution") or {}
        order_id = entry.get("order_id")
        deal_id = entry.get("deal_id")
        if isinstance(order_id, int) and order_id > 0:
            ledger_by_order[order_id] = attr
        if isinstance(deal_id, int) and deal_id > 0:
            ledger_by_deal[deal_id] = attr
        intent_id = entry.get("intent_id")
        short_id = _short_intent_id(intent_id)
        if short_id and attr:
            ledger_by_short[short_id] = attr

    for deal in deals:
        comment = getattr(deal, "comment", "") or ""
        tags = parse_comment_tags(comment)
        edge_id = (tags.get("edge_id") or "").lower()
        symbol = (getattr(deal, "symbol", "") or "").upper()
        group_id = ""
        session_id = ""
        attr = _match_ledger_attr(deal, ledger_by_order, ledger_by_deal)
        if attr:
            edge_id = (attr.get("edge_id") or edge_id or "").lower()
            symbol = (attr.get("symbol") or symbol or "").upper()
            group_id = (attr.get("group_id") or "").lower()
            session_id = (attr.get("session_id") or "").lower()
        if not attr:
            attr = _match_short_attr(tags, ledger_by_short)
            if attr:
                edge_id = (attr.get("edge_id") or edge_id or "").lower()
                symbol = (attr.get("symbol") or symbol or "").upper()
                group_id = (attr.get("group_id") or "").lower()
                session_id = (attr.get("session_id") or "").lower()
        if not _is_omega_trade(config, deal_magic=deal.magic if hasattr(deal, "magic") else None, tags=tags, attr=attr):
            continue
        if attr:
            matched += 1
        if entry_in is not None and getattr(deal, "entry", None) != entry_in:
            continue
        if deal_type_buy is not None and deal_type_sell is not None:
            if deal.type not in (deal_type_buy, deal_type_sell):
                continue
        edge_id = edge_id or "unknown"
        edge_bucket = _edge_bucket(by_edge, edge_id)
        edge_bucket["fills"] += 1
        profit = float(getattr(deal, "profit", 0.0))
        swap = float(getattr(deal, "swap", 0.0))
        commission = float(getattr(deal, "commission", 0.0))
        edge_bucket["pnl"] += profit + swap + commission
        if symbol:
            _metric_bucket(by_symbol, symbol)["fills"] += 1
        if group_id:
            _metric_bucket(by_group, group_id)["fills"] += 1
        if session_id:
            _metric_bucket(by_session, session_id)["fills"] += 1

    for position in positions:
        comment = getattr(position, "comment", "") or ""
        tags = parse_comment_tags(comment)
        edge_id = (tags.get("edge_id") or "").lower()
        symbol = (getattr(position, "symbol", "") or "").upper()
        group_id = ""
        session_id = ""
        attr = _match_position_attr(position, ledger_by_order, ledger_by_deal)
        if attr:
            edge_id = (attr.get("edge_id") or edge_id or "").lower()
            symbol = (attr.get("symbol") or symbol or "").upper()
            group_id = (attr.get("group_id") or "").lower()
            session_id = (attr.get("session_id") or "").lower()
        if not attr:
            attr = _match_short_attr(tags, ledger_by_short)
            if attr:
                edge_id = (attr.get("edge_id") or edge_id or "").lower()
                symbol = (attr.get("symbol") or symbol or "").upper()
                group_id = (attr.get("group_id") or "").lower()
                session_id = (attr.get("session_id") or "").lower()
        if not _is_omega_trade(config, deal_magic=position.magic if hasattr(position, "magic") else None, tags=tags, attr=attr):
            continue
        if attr:
            positions_matched += 1
        edge_id = edge_id or "unknown"
        edge_bucket = _edge_bucket(by_edge, edge_id)
        edge_bucket["open_positions"] += 1
        open_pnl = float(getattr(position, "profit", 0.0))
        edge_bucket["open_pnl"] += open_pnl
        open_positions_total += 1
        open_pnl_total += open_pnl
        if symbol:
            _metric_bucket(by_symbol, symbol)["open_positions"] += 1
        if group_id:
            _metric_bucket(by_group, group_id)["open_positions"] += 1
        if session_id:
            _metric_bucket(by_session, session_id)["open_positions"] += 1

    realized_today_by_edge = _realized_today_by_edge(config, mt5, now, ledger_by_order, ledger_by_deal, ledger_by_short)

    mt5.shutdown()
    return {
        "ok": True,
        "by_edge": by_edge,
        "by_symbol": by_symbol,
        "by_group": by_group,
        "by_session": by_session,
        "deals_matched_to_ledger": matched,
        "positions_matched_to_ledger": positions_matched,
        "open_positions_total": open_positions_total,
        "open_pnl_total": open_pnl_total,
        "realized_pnl_today_by_edge": realized_today_by_edge,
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


def _match_ledger_attr(deal, by_order: dict[int, dict[str, Any]], by_deal: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    order_id = getattr(deal, "order", None)
    deal_id = getattr(deal, "deal", None)
    if isinstance(order_id, int) and order_id in by_order:
        return by_order[order_id]
    if isinstance(deal_id, int) and deal_id in by_deal:
        return by_deal[deal_id]
    return None


def _realized_today_by_edge(config, mt5, now: datetime, ledger_by_order, ledger_by_deal, ledger_by_short) -> dict[str, float]:
    tz = _get_zoneinfo(getattr(config.prop, "day_tz", "") or "")
    if tz is None:
        return {}
    day_start = _day_start_utc(now, tz)
    deals = mt5.history_deals_get(day_start, now)
    if deals is None:
        return {}
    entry_in = getattr(mt5, "DEAL_ENTRY_IN", None)
    deal_type_buy = getattr(mt5, "DEAL_TYPE_BUY", None)
    deal_type_sell = getattr(mt5, "DEAL_TYPE_SELL", None)
    realized: dict[str, float] = {}
    for deal in deals:
        comment = getattr(deal, "comment", "") or ""
        tags = parse_comment_tags(comment)
        edge_id = (tags.get("edge_id") or "").lower()
        attr = _match_ledger_attr(deal, ledger_by_order, ledger_by_deal)
        if not attr:
            attr = _match_short_attr(tags, ledger_by_short)
        if attr:
            edge_id = (attr.get("edge_id") or edge_id or "").lower()
        if not _is_omega_trade(config, deal_magic=deal.magic if hasattr(deal, "magic") else None, tags=tags, attr=attr):
            continue
        if entry_in is not None and getattr(deal, "entry", None) != entry_in:
            continue
        if deal_type_buy is not None and deal_type_sell is not None:
            if deal.type not in (deal_type_buy, deal_type_sell):
                continue
        edge_id = edge_id or "unknown"
        profit = float(getattr(deal, "profit", 0.0))
        swap = float(getattr(deal, "swap", 0.0))
        commission = float(getattr(deal, "commission", 0.0))
        realized[edge_id] = realized.get(edge_id, 0.0) + profit + swap + commission
    return realized


def _get_zoneinfo(name: str) -> ZoneInfo | None:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return None


def _day_start_utc(now_utc: datetime, tz: ZoneInfo) -> datetime:
    local = now_utc.astimezone(tz)
    local_midnight = datetime(local.year, local.month, local.day, tzinfo=tz)
    return local_midnight.astimezone(timezone.utc)


def _match_position_attr(position, by_order: dict[int, dict[str, Any]], by_deal: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    ticket = getattr(position, "ticket", None)
    if isinstance(ticket, int) and ticket in by_order:
        return by_order[ticket]
    if isinstance(ticket, int) and ticket in by_deal:
        return by_deal[ticket]
    return None


def _match_short_attr(tags: dict[str, Any], ledger_by_short: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    short_id = tags.get("intent_id")
    if not short_id:
        return None
    return ledger_by_short.get(short_id)


def _short_intent_id(intent_id: str | None) -> str | None:
    if not intent_id:
        return None
    parts = str(intent_id).split("_")
    value = parts[-1] if parts else str(intent_id)
    return value[:8] if value else None


def _edge_bucket(store: dict[str, dict[str, Any]], edge_id: str) -> dict[str, Any]:
    if edge_id not in store:
        store[edge_id] = {"fills": 0, "pnl": 0.0, "open_positions": 0, "open_pnl": 0.0}
    return store[edge_id]


def _metric_bucket(store: dict[str, dict[str, int]], key: str) -> dict[str, int]:
    if key not in store:
        store[key] = {"fills": 0, "open_positions": 0}
    return store[key]


def _is_omega_trade(config, deal_magic: int | None, tags: dict[str, Any], attr: dict[str, Any] | None) -> bool:
    if attr:
        return True
    if tags.get("edge_id") or tags.get("intent_id"):
        return True
    if deal_magic is None:
        return False
    try:
        return int(deal_magic) == int(config.execution.magic)
    except (TypeError, ValueError):
        return False


def _track_intent(store: dict[str, set[str]], key: str | None, intent_id: str) -> None:
    if not key:
        return
    value = str(key)
    if value not in store:
        store[value] = set()
    store[value].add(intent_id)


def _finalize_counter(store: dict[str, set[str]]) -> dict[str, int]:
    return {key: len(values) for key, values in store.items()}


def _top_reasons(reasons: Counter[str]) -> list[dict[str, int | str]]:
    return [{"reason": reason, "count": count} for reason, count in reasons.most_common(5)]
