from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
import sys

from omega.config.loader import load_config
from omega.core.clock import DeterministicClock, SystemUTCClock, utc_iso
from omega.core.lifecycle import RuntimeState
from omega.execution.orders import OrderIntent
from omega.execution.positions import StopLossEnforcer
from omega.ftmo_governor import FTMOGovernor
from omega.market.bars import floor_time
from omega.market.snapshot import DeterministicMarketDataProvider
from omega.market.mt5 import MT5MarketDataProvider
from omega.risk.guards import BasicRiskManager
from omega.strategies.registry import build_strategies
from omega.util.ids import new_id


@dataclass
class TruthRunMetrics:
    signals_candidate: int = 0
    signals_eligible: int = 0
    intents_emitted: int = 0
    sltp_missing: int = 0
    risk_unknown: int = 0
    min_bar_closed_violations: int = 0


def run_truth_run(
    edge: str,
    minutes: int,
    config_path: str,
    start_utc: str | None = None,
    session: str | None = None,
    market_source: str | None = None,
    warmup_bars: int | None = None,
    require_bars: str | None = None,
    until_bar_close: str | None = None,
    until_bars: int | None = None,
    heartbeat_sec: float = 30.0,
    no_ticks_timeout_sec: float = 60.0,
    progress: bool = False,
) -> dict:
    config = load_config(config_path)
    config_market_source = config.runtime.market_source
    _apply_edge_selection(config, edge)
    config.trading.enabled = True
    config.runtime.armed = True
    config.runtime.dry_run = True
    config.runtime.realtime = False
    if config.runtime.tick_seconds <= 0:
        config.runtime.tick_seconds = 1.0
    if market_source:
        config.runtime.market_source = market_source
    market_source_warning = None
    if market_source and config_market_source != market_source:
        market_source_warning = (
            f"config.runtime.market_source is {config_market_source}, truth-run override is {market_source}"
        )

    total_ticks = int((minutes * 60) / config.runtime.tick_seconds)
    symbols = _market_symbols(config)
    start_label = _resolve_start_label(config, edge, start_utc, session)
    start_time_used = start_label
    start_time_mode = "label" if config.runtime.market_source == "mt5" else "clock"

    require_bars_cfg = _parse_require_bars(require_bars)
    require_bars_met = True
    decision_tf = _decision_timeframe(edge)
    until_tf = _resolve_until_timeframe(until_bar_close, until_bars, decision_tf)
    until_bars_value = None
    until_target_close = None

    warmup_bars_value = warmup_bars
    if config.runtime.market_source == "mt5":
        clock = SystemUTCClock()
        max_tick_age_sec = max(10.0, config.runtime.tick_seconds * 3.0)
        warmup = 50 if warmup_bars is None else warmup_bars
        warmup_bars_value = warmup
        market = MT5MarketDataProvider(
            symbols,
            max_tick_age_sec=max_tick_age_sec,
            warmup_bars=warmup,
            clock=clock,
        )
    else:
        start_time = start_label or _default_start_time()
        start_time_used = start_time
        clock = DeterministicClock(start=start_time, step_seconds=config.runtime.tick_seconds, realtime=False)
        market = DeterministicMarketDataProvider(clock, symbols)
    strategies = build_strategies(config)
    risk_manager = BasicRiskManager(config)
    position_manager = StopLossEnforcer()
    runtime = RuntimeState(state="running", armed=True)
    governor = FTMOGovernor(config) if config.prop.enabled else None

    metrics = TruthRunMetrics()
    blocked_reasons: Counter[str] = Counter()
    tick_status_rejects: Counter[str] = Counter()
    disarm_reason: str | None = None
    last_snapshot = None
    prop_status: dict[str, object] = {}
    would_disarm_reason: str | None = None
    run_id = new_id("truth")
    start_loop_time = clock.now()
    last_heartbeat_time = start_loop_time
    last_tick_seen_total = 0
    last_tick_seen_at = start_loop_time
    no_ticks_timeout_hit = False
    until_bar_close_met = False

    if until_tf:
        until_bars_value = max(1, int(until_bars) if until_bars is not None else 1)
        minutes_per = 5 if until_tf == "M5" else 15
        next_close, _ = _next_close(start_loop_time, minutes_per)
        until_target_close = next_close + timedelta(minutes=minutes_per * (until_bars_value - 1))

    for _ in range(total_ticks):
        snapshot = market.get_snapshot()
        last_snapshot = snapshot
        require_bars_met = _bars_requirement_met(snapshot, require_bars_cfg) if require_bars_cfg else True
        total_ticks_seen = sum(snapshot.ticks_seen.values()) if snapshot.ticks_seen else 0
        if total_ticks_seen > last_tick_seen_total:
            last_tick_seen_total = total_ticks_seen
            last_tick_seen_at = clock.now()
        for status in snapshot.tick_status.values():
            if status != "ok":
                tick_status_rejects[status] += 1
        intents = []
        for strategy in strategies:
            intents.extend(strategy.generate(snapshot))

        metrics.signals_candidate += len(intents)

        filtered, blocked_positions = position_manager.filter_intents(intents)
        for blocked in blocked_positions:
            blocked_reasons[blocked.reason] += 1
            if blocked.reason == "stop_loss_required":
                disarm_reason = "stop_loss_required"

        risk_decision = risk_manager.evaluate(filtered, snapshot)
        for blocked in risk_decision.blocked:
            blocked_reasons[blocked.reason] += 1
            if blocked.reason == "risk_unknown":
                metrics.risk_unknown += 1
                disarm_reason = "risk_unknown"

        for intent in risk_decision.allowed:
            if intent.stop_loss is None:
                metrics.sltp_missing += 1
                disarm_reason = "stop_loss_missing"
            if config.risk.tp_policy == "rr_fixed" and intent.take_profit is None:
                metrics.sltp_missing += 1
            if not _intent_uses_closed_bar(intent, snapshot):
                metrics.min_bar_closed_violations += 1

        governor_allowed = list(risk_decision.allowed)
        if governor is not None:
            decision = governor.evaluate(governor_allowed, snapshot, clock.now())
            governor_allowed = list(decision.allowed)
            prop_status = decision.status
            if decision.disarm_reason:
                would_disarm_reason = decision.disarm_reason
                if disarm_reason is None:
                    disarm_reason = decision.disarm_reason
                runtime.disarm()
            for blocked in decision.blocked:
                blocked_reasons[blocked.reason] += 1

        metrics.signals_eligible += len(governor_allowed)

        if runtime.can_trade(config.trading.enabled):
            metrics.intents_emitted += len(governor_allowed)

        if disarm_reason:
            runtime.disarm()

        if config.runtime.market_source == "mt5" and no_ticks_timeout_sec > 0:
            elapsed_no_ticks = (clock.now() - last_tick_seen_at).total_seconds()
            if last_tick_seen_total == 0 and elapsed_no_ticks >= no_ticks_timeout_sec:
                no_ticks_timeout_hit = True
                disarm_reason = disarm_reason or "NO_TICKS_TIMEOUT"
                runtime.disarm()
                break

        if progress and heartbeat_sec > 0:
            elapsed = (clock.now() - last_heartbeat_time).total_seconds()
            if elapsed >= heartbeat_sec:
                _print_heartbeat(
                    snapshot,
                    config.runtime.market_source,
                    blocked_reasons,
                    tick_status_rejects,
                    strategies,
                    metrics.signals_candidate,
                    heartbeat_sec,
                    start_loop_time,
                    require_bars_cfg,
                    decision_tf,
                )
                last_heartbeat_time = clock.now()

        if until_target_close and clock.now() >= until_target_close:
            until_bar_close_met = True
            break

        clock.sleep(config.runtime.tick_seconds)
        clock.advance()

    strategy_counts = _collect_strategy_stats(strategies)
    session_rejects = strategy_counts.get("session_rejects", 0)
    cap_rejects = strategy_counts.get("cap_rejects", 0)
    cooldown_rejects = strategy_counts.get("cooldown_rejects", 0)

    bars_built = _bars_built(last_snapshot)
    bars_warmed = last_snapshot.bars_warmed if last_snapshot else False
    warm_bars_count = last_snapshot.warm_bars_count if last_snapshot else {}
    ticks_seen = last_snapshot.ticks_seen if last_snapshot else {}
    tick_age_sec = last_snapshot.tick_age_sec if last_snapshot else {}
    tick_status = last_snapshot.tick_status if last_snapshot else {}
    now_utc = utc_iso(last_snapshot.as_of) if last_snapshot else None
    next_m5_close, secs_m5 = _next_close(last_snapshot.as_of, 5) if last_snapshot else (None, None)
    next_m15_close, secs_m15 = _next_close(last_snapshot.as_of, 15) if last_snapshot else (None, None)
    if decision_tf == "M5":
        next_bar_close, secs_next_bar = next_m5_close, secs_m5
    else:
        next_bar_close, secs_next_bar = next_m15_close, secs_m15
    tick_age_summary = _tick_age_summary(tick_age_sec)
    market_label = "mt5" if config.runtime.market_source == "mt5" else "stub"
    truth_claimed = _truth_claimed(config.runtime.market_source, ticks_seen, tick_status)

    blocked_by_reason = Counter()
    blocked_by_reason.update(blocked_reasons)
    blocked_by_reason.update(tick_status_rejects)
    if session_rejects:
        blocked_by_reason["session"] += session_rejects
    if cap_rejects:
        blocked_by_reason["cap"] += cap_rejects
    if cooldown_rejects:
        blocked_by_reason["cooldown"] += cooldown_rejects
    if no_ticks_timeout_hit:
        blocked_by_reason["no_ticks_timeout"] += 1
    if require_bars_cfg and not require_bars_met:
        blocked_by_reason["WAITING_FOR_BAR_CLOSE"] += 1
    if metrics.signals_candidate > 0 and not blocked_by_reason:
        blocked_by_reason["none"] = 0

    report_status = "fail" if no_ticks_timeout_hit else "ok"
    exit_code = 2 if no_ticks_timeout_hit else 0
    if require_bars_cfg and not require_bars_met and not no_ticks_timeout_hit:
        report_status = "fail"
        exit_code = 2
        if disarm_reason is None:
            disarm_reason = "WAITING_FOR_BAR_CLOSE"

    report = {
        "edge": edge,
        "minutes": minutes,
        "ticks": total_ticks,
        "market_source": market_label,
        "config_market_source": config_market_source,
        "market_source_warning": market_source_warning,
        "truth_claimed": truth_claimed,
        "truth_note": None if truth_claimed else "NOT A LIVE TRUTH RUN",
        "start_utc": utc_iso(start_time_used) if start_time_used else None,
        "start_utc_mode": start_time_mode,
        "run_id": run_id,
        "status": report_status,
        "exit_code": exit_code,
        "no_ticks_timeout_sec": no_ticks_timeout_sec,
        "warmup_bars": warmup_bars_value,
        "require_bars": require_bars_cfg,
        "require_bars_met": require_bars_met,
        "decision_timeframe": decision_tf,
        "signals_candidate": metrics.signals_candidate,
        "signals_eligible": metrics.signals_eligible,
        "intents_emitted": metrics.intents_emitted,
        "intents_blocked": dict(blocked_reasons),
        "blocked_by_reason": dict(blocked_by_reason),
        "top_blocked_reasons": _top_reasons(blocked_by_reason),
        "session_rejects": session_rejects,
        "cap_rejects": cap_rejects,
        "cooldown_rejects": cooldown_rejects,
        "sl_tp_missing": metrics.sltp_missing,
        "risk_unknown": metrics.risk_unknown,
        "min_bar_closed_violations": metrics.min_bar_closed_violations,
        "runtime_disarmed": runtime.armed is False,
        "disarm_reason": disarm_reason,
        "would_disarm_reason": would_disarm_reason or prop_status.get("disarm_reason"),
        "governor_state": prop_status.get("governor_state"),
        "would_block_reason": prop_status.get("would_block_reason"),
        "daily_start_equity": prop_status.get("day_start_equity"),
        "equity_now": prop_status.get("equity_now"),
        "daily_drawdown_pct": prop_status.get("daily_drawdown_pct"),
        "max_drawdown_pct": prop_status.get("max_drawdown_pct"),
        "headroom_daily_pct": prop_status.get("headroom_daily_pct"),
        "headroom_max_pct": prop_status.get("headroom_max_pct"),
        "now_utc": now_utc,
        "next_m5_close_utc": utc_iso(next_m5_close) if next_m5_close else None,
        "secs_to_next_m5_close": secs_m5,
        "next_m15_close_utc": utc_iso(next_m15_close) if next_m15_close else None,
        "secs_to_next_m15_close": secs_m15,
        "next_bar_utc": utc_iso(next_bar_close) if next_bar_close else None,
        "secs_to_next_bar_close": secs_next_bar,
        "until_bar_close_tf": until_tf,
        "until_bar_close_target_utc": utc_iso(until_target_close) if until_target_close else None,
        "until_bar_close_met": until_bar_close_met,
        "until_bars": until_bars_value,
        "bars_warmed": bars_warmed,
        "warm_bars_count": warm_bars_count,
        "bars_built": bars_built,
        "ticks_seen": ticks_seen,
        "tick_age_sec": tick_age_sec,
        "tick_age_sec_summary": tick_age_summary,
        "tick_status": tick_status,
        "journal_path": config.runtime.journal_file,
        "status_path": config.runtime.status_file,
    }
    report_path = _write_report(report, edge, start_time_used, run_id)
    report["report_path"] = report_path
    return report


def _apply_edge_selection(config, edge: str) -> None:
    edge = edge.lower()
    enable_all = edge == "all"
    config.edges.curry.enabled = enable_all or edge == "curry"
    config.edges.klay.enabled = enable_all or edge == "klay"
    config.edges.westbrook.enabled = enable_all or edge == "westbrook"


def _market_symbols(config) -> list[str]:
    symbols: list[str] = []
    if config.edges.curry.enabled:
        symbols.extend(config.edges.curry.symbols)
    if config.edges.klay.enabled:
        symbols.extend(config.edges.klay.symbols)
    if config.edges.westbrook.enabled:
        symbols.extend(config.edges.westbrook.symbols)
    if not symbols:
        symbols = config.market.symbols or ["EURUSD"]
    return sorted({sym.upper() for sym in symbols})


def _collect_strategy_stats(strategies) -> Counter[str]:
    counts: Counter[str] = Counter()
    for strategy in strategies:
        stats = getattr(strategy, "stats", None)
        if stats is None:
            continue
        counts["session_rejects"] += getattr(stats, "session_rejects", 0)
        counts["cap_rejects"] += getattr(stats, "cap_rejects", 0)
        counts["cooldown_rejects"] += getattr(stats, "cooldown_rejects", 0)
    return counts


def _top_reasons(reasons: Counter[str]) -> list[dict]:
    return [
        {"reason": reason, "count": count}
        for reason, count in reasons.most_common(5)
    ]


def _intent_uses_closed_bar(intent: OrderIntent, snapshot) -> bool:
    key = intent.idempotency_key or ""
    if ":" not in key:
        return True
    _, ts = key.split(":", 1)
    try:
        bar_time = datetime.fromisoformat(ts)
    except ValueError:
        return True
    edge_id = intent.tags.get("edge_id", "").lower()
    timeframe = "M5" if edge_id == "westbrook" else "M15"
    bars = snapshot.bars.get(timeframe, {}).get(intent.symbol.upper(), [])
    if not bars:
        return True
    return bar_time == bars[-1].time


def _parse_utc(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _resolve_start_label(config, edge: str, start_utc: str | None, session: str | None) -> datetime | None:
    if start_utc:
        return _parse_utc(start_utc)
    if session:
        session_name = session.lower()
        base_date = datetime(2025, 1, 6, tzinfo=timezone.utc)
        if session_name == "london":
            if edge == "westbrook":
                session_cfg = config.edges.westbrook.session
            else:
                session_cfg = config.edges.curry.session or config.edges.klay.session
        else:
            raise ValueError(f"unsupported session override: {session}")
        start_hour = session_cfg.start_hour if session_cfg else 7
        return base_date.replace(hour=start_hour)
    return None


def _default_start_time() -> datetime:
    return datetime(2025, 1, 6, 6, 0, tzinfo=timezone.utc)


def _bars_built(snapshot) -> dict[str, dict[str, dict[str, object]]]:
    if snapshot is None:
        return {}
    report: dict[str, dict[str, dict[str, object]]] = {}
    for timeframe, symbols in snapshot.bars.items():
        report[timeframe] = {}
        for symbol, bars in symbols.items():
            last_bar = bars[-1] if bars else None
            report[timeframe][symbol] = {
                "count": len(bars),
                "last_bar_utc": utc_iso(last_bar.time) if last_bar else None,
            }
    return report


def _tick_age_summary(tick_age_sec: dict[str, float]) -> dict[str, float]:
    if not tick_age_sec:
        return {}
    values = list(tick_age_sec.values())
    avg = sum(values) / len(values)
    return {"min": min(values), "max": max(values), "avg": avg}


def _truth_claimed(market_source: str, ticks_seen: dict[str, int], tick_status: dict[str, str]) -> bool:
    if market_source != "mt5":
        return False
    if not ticks_seen:
        return False
    if not any(count > 0 for count in ticks_seen.values()):
        return False
    return any(status == "ok" for status in tick_status.values())


def _blocked_by_reason(
    blocked_reasons: Counter[str],
    tick_status_rejects: Counter[str],
    strategies,
    signals_candidate: int,
) -> Counter[str]:
    blocked = Counter()
    blocked.update(blocked_reasons)
    blocked.update(tick_status_rejects)
    counts = _collect_strategy_stats(strategies)
    if counts.get("session_rejects"):
        blocked["session"] += counts["session_rejects"]
    if counts.get("cap_rejects"):
        blocked["cap"] += counts["cap_rejects"]
    if counts.get("cooldown_rejects"):
        blocked["cooldown"] += counts["cooldown_rejects"]
    if signals_candidate > 0 and not blocked:
        blocked["none"] = 0
    return blocked


def _print_heartbeat(
    snapshot,
    market_source: str,
    blocked_reasons: Counter[str],
    tick_status_rejects: Counter[str],
    strategies,
    signals_candidate: int,
    heartbeat_sec: float,
    start_time: datetime,
    require_bars_cfg: dict[str, int],
    decision_tf: str,
) -> None:
    bars_summary = {}
    for timeframe, symbols in snapshot.bars.items():
        bars_summary[timeframe] = {symbol: len(bars) for symbol, bars in symbols.items()}
    blocked = _blocked_by_reason(blocked_reasons, tick_status_rejects, strategies, signals_candidate)
    top_blocked = _top_reasons(blocked)
    truth_claimed = _truth_claimed(market_source, snapshot.ticks_seen, snapshot.tick_status)
    next_m5_close, secs_m5 = _next_close(snapshot.as_of, 5)
    next_m15_close, secs_m15 = _next_close(snapshot.as_of, 15)
    require_met = _bars_requirement_met(snapshot, require_bars_cfg) if require_bars_cfg else True
    if decision_tf == "M5":
        next_bar_close, secs_next_bar = next_m5_close, secs_m5
    else:
        next_bar_close, secs_next_bar = next_m15_close, secs_m15
    elapsed = (snapshot.as_of - start_time).total_seconds()
    payload = {
        "elapsed_s": int(elapsed),
        "now_utc": utc_iso(snapshot.as_of),
        "ticks_seen": snapshot.ticks_seen,
        "bars_built": bars_summary,
        "bars_warmed": snapshot.bars_warmed,
        "warm_bars_count": snapshot.warm_bars_count,
        "next_m5_close_utc": utc_iso(next_m5_close),
        "secs_to_next_m5_close": secs_m5,
        "next_m15_close_utc": utc_iso(next_m15_close),
        "secs_to_next_m15_close": secs_m15,
        "next_bar_utc": utc_iso(next_bar_close),
        "secs_to_next_bar_close": secs_next_bar,
        "require_bars_met": require_met,
        "truth_claimed": truth_claimed,
        "top_blocked_reasons": top_blocked,
    }
    print(f"heartbeat(+{heartbeat_sec:.0f}s): {json.dumps(payload, sort_keys=True)}", file=sys.stderr)


def _write_report(report: dict, edge: str, start_time: datetime | None, run_id: str) -> str:
    os.makedirs("reports", exist_ok=True)
    start_label = utc_iso(start_time) if start_time else utc_iso(datetime.now(timezone.utc))
    safe_label = start_label.replace(":", "").replace("-", "").replace("T", "_").replace("Z", "Z")
    filename = f"reports/truth_run_{edge}_{safe_label}_{run_id}.json"
    with open(filename, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
    return filename


def _next_close(now: datetime, minutes: int) -> tuple[datetime, float]:
    start = floor_time(now, minutes)
    next_close = start + timedelta(minutes=minutes)
    secs = (next_close - now).total_seconds()
    if secs < 0:
        secs = 0.0
    return next_close, secs


def _decision_timeframe(edge: str) -> str:
    return "M5" if edge == "westbrook" else "M15"


def _resolve_until_timeframe(until_bar_close: str | None, until_bars: int | None, decision_tf: str) -> str | None:
    if until_bar_close:
        return until_bar_close.strip().upper()
    if until_bars is not None:
        return decision_tf
    return None


def _parse_require_bars(value: str | None) -> dict[str, int]:
    if not value:
        return {}
    result: dict[str, int] = {}
    parts = [part.strip() for part in value.split(",") if part.strip()]
    for part in parts:
        if "=" not in part:
            raise ValueError("require-bars must be like m5=1,m15=1")
        key, raw = part.split("=", 1)
        tf = key.strip().upper()
        if tf not in {"M5", "M15"}:
            raise ValueError("require-bars supports M5 and M15 only")
        try:
            count = int(raw.strip())
        except ValueError as exc:
            raise ValueError("require-bars counts must be integers") from exc
        result[tf] = max(0, count)
    return result


def _bars_requirement_met(snapshot, require_bars_cfg: dict[str, int]) -> bool:
    if not require_bars_cfg:
        return True
    for timeframe, required in require_bars_cfg.items():
        if required <= 0:
            continue
        symbols = snapshot.bars.get(timeframe)
        if not symbols:
            return False
        for bars in symbols.values():
            if len(bars) < required:
                return False
    return True
