from __future__ import annotations

from typing import Mapping

from omega.execution.orders import OrderIntent


def intent_attribution(intent: OrderIntent) -> dict[str, str | None]:
    tags = intent.tags or {}
    return {
        "intent_id": intent.intent_id,
        "edge_id": _clean(tags.get("edge_id")),
        "strategy_id": _clean(tags.get("strategy_id")),
        "symbol": intent.symbol.upper(),
        "timeframe": _clean(tags.get("timeframe")),
        "session_id": _clean(tags.get("session_id")),
        "group_id": _clean(intent.group_id or tags.get("group_id")),
    }


def format_comment_tags(intent: OrderIntent, max_len: int) -> str:
    edge_code = _edge_code(intent.tags.get("edge_id"))
    short_id = _short_id(intent.intent_id)
    comment = f"o:{short_id}:{edge_code}"
    return sanitize_comment(comment, max_len=max_len)


def parse_comment_tags(comment: str | None) -> dict[str, str | None]:
    if not comment:
        return {}
    text = comment.strip()
    if text.startswith("o:"):
        parts = text.split(":")
        if len(parts) >= 3:
            short_id = parts[1]
            edge_id = _edge_from_code(parts[2])
            return {
                "intent_id": short_id,
                "edge_id": edge_id,
                "strategy_id": None,
                "symbol": None,
                "timeframe": None,
                "session_id": None,
                "group_id": None,
            }
    if text.startswith("omega:"):
        text = text[len("omega:") :]
        pairs = _split_pairs(text)
        return _normalize_pairs(pairs)
    if text.startswith("omega|"):
        text = text[len("omega|") :]
        pairs = _split_pairs(text, sep="|")
        return _normalize_pairs(pairs, legacy=True)
    return {}


def _split_pairs(text: str, sep: str = "|") -> dict[str, str]:
    pairs: dict[str, str] = {}
    for part in text.split(sep):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        pairs[key.strip()] = value.strip()
    return pairs


def _normalize_pairs(pairs: Mapping[str, str], legacy: bool = False) -> dict[str, str | None]:
    if legacy:
        return {
            "intent_id": pairs.get("i"),
            "edge_id": pairs.get("e"),
            "strategy_id": pairs.get("s"),
            "symbol": pairs.get("y"),
            "timeframe": None,
            "session_id": None,
            "group_id": pairs.get("g"),
        }
    return {
        "intent_id": pairs.get("intent"),
        "edge_id": pairs.get("edge"),
        "strategy_id": pairs.get("sid"),
        "symbol": pairs.get("sym"),
        "timeframe": pairs.get("tf"),
        "session_id": pairs.get("sess"),
        "group_id": pairs.get("grp"),
    }


def _clean(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def sanitize_comment(text: str | None, max_len: int = 31) -> str:
    if not text:
        return ""
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:._-|")
    cleaned = "".join(ch for ch in text if ch in allowed and ord(ch) < 128)
    if max_len > 0:
        cleaned = cleaned[:max_len]
    return cleaned


def _short_id(intent_id: str) -> str:
    if not intent_id:
        return "unknown"
    parts = intent_id.split("_")
    value = parts[-1] if parts else intent_id
    return value[:8]


def _edge_code(edge_id: str | None) -> str:
    edge = (edge_id or "").lower()
    return {
        "curry": "C",
        "klay": "K",
        "westbrook": "W",
        "smoke": "S",
    }.get(edge, "X")


def _edge_from_code(code: str | None) -> str | None:
    value = (code or "").upper()
    return {
        "C": "curry",
        "K": "klay",
        "W": "westbrook",
        "S": "smoke",
    }.get(value)
