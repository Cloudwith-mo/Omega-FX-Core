from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import time

import yaml

from omega.agent import build_agent
from omega.config.loader import load_config
from omega.config.schema import CoreConfig
from omega.doctor import run_doctor
from omega.explain import run_explain
from omega.flatten import run_flatten
from omega.kill_switch import run_kill
from omega.ready import run_ready
from omega.smoke_exec import run_smoke_exec
from omega.status.model import FileStatusProvider, validate_status
from omega.truth_run import run_truth_run
from omega.report import run_report
from omega.ticket import run_ticket_lookup
from omega.util.logging import configure_logging


def _apply_overrides(config: CoreConfig, args: argparse.Namespace) -> None:
    if args.dry_run:
        config.runtime.dry_run = True
        config.execution.mode = "dry_run"
    if args.arm:
        config.runtime.armed = True
    if args.disarm:
        config.runtime.armed = False
    if args.status_file:
        config.runtime.status_file = args.status_file
    if args.journal_file:
        config.runtime.journal_file = args.journal_file
    if args.max_ticks is not None:
        config.runtime.max_ticks = args.max_ticks
    if args.tick_seconds is not None:
        config.runtime.tick_seconds = args.tick_seconds
    if args.realtime is not None:
        config.runtime.realtime = args.realtime


def _cmd_start(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    _apply_overrides(config, args)
    configure_logging(
        config.logging.get("level", "INFO"),
        log_file=config.logging.get("file"),
        max_bytes=int(config.logging.get("max_bytes", 1_000_000)),
        backups=int(config.logging.get("backups", 3)),
    )
    agent = build_agent(config)
    try:
        agent.run(max_ticks=config.runtime.max_ticks)
    except KeyboardInterrupt:
        agent.stop()
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    report = run_doctor(config)
    print(report.format())
    return report.exit_code


def _cmd_status(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    status_path = args.status_file or config.runtime.status_file
    provider = FileStatusProvider(status_path)
    if args.pretty and args.one_line:
        print("choose only one: --pretty or --one-line", file=sys.stderr)
        return 2
    watch = args.watch
    first = True
    while True:
        try:
            status = provider.get_status()
        except FileNotFoundError:
            print(f"status file not found: {status_path}", file=sys.stderr)
            if watch:
                time.sleep(watch)
                continue
            return 2
        if not validate_status(status):
            print("invalid status schema", file=sys.stderr)
            if watch:
                time.sleep(watch)
                continue
            return 2
        journal_path = status.get("journal", {}).get("path")
        attribution = _summarize_attribution(journal_path)
        recent_intents = sum(stats.get("intents", 0) for stats in attribution.values())
        last_trade = _last_trade(journal_path)
        blocked_reasons = _summarize_blocked_reasons(journal_path)
        summary = _format_status_summary(
            status,
            config,
            last_trade=last_trade,
            blocked_reasons=blocked_reasons,
            recent_intents=recent_intents,
            one_line=args.one_line,
        )
        if not first:
            print("")
        print(summary)
        print(json.dumps(status, indent=2, sort_keys=True))
        if not watch:
            return 0
        first = False
        time.sleep(watch)


def _cmd_ready(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    report = run_ready(config)
    print(report.format())
    return report.exit_code


def _cmd_truth_run(args: argparse.Namespace) -> int:
    report = run_truth_run(
        edge=args.edge,
        minutes=args.minutes,
        config_path=args.config,
        start_utc=args.start_utc,
        session=args.session,
        market_source=args.market,
        warmup_bars=args.warmup_bars,
        require_bars=args.require_bars,
        until_bar_close=args.until_bar_close,
        until_bars=args.until_bars,
        heartbeat_sec=args.heartbeat_sec,
        no_ticks_timeout_sec=args.no_ticks_timeout_sec,
        progress=True,
    )
    warning = report.get("market_source_warning")
    if warning:
        print(f"WARN: {warning}", file=sys.stderr)
    print(json.dumps(report, indent=2, sort_keys=True))
    report_path = report.get("report_path")
    if report_path:
        print(f"report saved: {report_path}", file=sys.stderr)
    exit_code = report.get("exit_code")
    return int(exit_code) if exit_code is not None else 0


def _cmd_smoke_exec(args: argparse.Namespace) -> int:
    report = run_smoke_exec(
        config_path=args.config,
        market_source=args.market,
        dry_run=_parse_bool_arg(args.dry_run),
        trade_enabled=_parse_bool_arg(args.trade_enabled),
        symbol=args.symbol,
        side=args.side,
        volume=args.volume,
        sl_pips=args.sl_pips,
        risk_pct=args.risk_pct,
        one_trade=args.one_trade,
        repeat_intent=args.repeat_intent,
        restart_between=args.restart_between,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(report.get("exit_code") or 0)


def _cmd_kill(args: argparse.Namespace) -> int:
    if args.flatten and args.no_flatten:
        print("choose only one: --flatten or --no-flatten", file=sys.stderr)
        return 2
    flatten = True
    if args.no_flatten:
        flatten = False
    elif args.flatten:
        flatten = True
    report = run_kill(args.config, flatten=flatten, reason=args.reason)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(report.get("exit_code") or 0)


def _cmd_flatten(args: argparse.Namespace) -> int:
    report = run_flatten(args.config, dry_run=args.dry_run)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(report.get("exit_code") or 0)


def _cmd_report(args: argparse.Namespace) -> int:
    report = run_report(args.config, args.since)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def _cmd_explain(args: argparse.Namespace) -> int:
    report = run_explain(args.config, args.since, top=args.top)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def _cmd_ticket(args: argparse.Namespace) -> int:
    report = run_ticket_lookup(args.config, args.ticket)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def _cmd_config_set(args: argparse.Namespace) -> int:
    with open(args.config, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        print("config root must be a mapping", file=sys.stderr)
        return 2
    parts = args.key.split(".")
    target = data
    for part in parts[:-1]:
        node = target.get(part)
        if not isinstance(node, dict):
            node = {}
            target[part] = node
        target = node
    target[parts[-1]] = _parse_value(args.value)
    with open(args.config, "w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, sort_keys=False)
    print(f"OK: set {args.key}={args.value} in {args.config}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omega")
    subparsers = parser.add_subparsers(dest="command", required=True)

    start = subparsers.add_parser("start", help="run the Omega Core agent")
    start.add_argument("--config", default="config/core.yaml")
    start.add_argument("--dry-run", action="store_true")
    start.add_argument("--arm", action="store_true")
    start.add_argument("--disarm", action="store_true")
    start.add_argument("--status-file")
    start.add_argument("--journal-file")
    start.add_argument("--max-ticks", type=int)
    start.add_argument("--tick-seconds", type=float)
    start.add_argument("--realtime", action="store_true", default=None)
    start.add_argument("--no-realtime", action="store_true", default=None)

    doctor = subparsers.add_parser("doctor", help="validate config and environment")
    doctor.add_argument("--config", default="config/core.yaml")

    status = subparsers.add_parser("status", help="print current status JSON")
    status.add_argument("--config", default="config/core.yaml")
    status.add_argument("--status-file")
    status.add_argument("--pretty", action="store_true")
    status.add_argument("--one-line", action="store_true")
    status.add_argument("--watch", type=float, help="refresh every N seconds")

    config_cmd = subparsers.add_parser("config", help="config utilities")
    config_sub = config_cmd.add_subparsers(dest="config_command", required=True)
    config_set = config_sub.add_parser("set", help="set config key")
    config_set.add_argument("--config", default="config/core.yaml")
    config_set.add_argument("--key", required=True)
    config_set.add_argument("--value", required=True)

    ready = subparsers.add_parser("ready", help="validate prop readiness")
    ready.add_argument("--config", default="config/core.yaml")

    truth = subparsers.add_parser("truth-run", help="run deterministic truth-run report")
    truth.add_argument("--config", default="config/core.yaml")
    truth.add_argument("--edge", choices=["curry", "klay", "westbrook", "all"], required=True)
    truth.add_argument("--minutes", type=int, required=True)
    truth.add_argument("--start-utc", dest="start_utc")
    truth.add_argument("--at-utc", dest="start_utc")
    truth.add_argument("--session", choices=["london"])
    truth.add_argument("--market", choices=["sim", "mt5"])
    truth.add_argument("--warmup-bars", type=int)
    truth.add_argument("--require-bars")
    truth.add_argument("--until-bar-close", choices=["m5", "m15"])
    truth.add_argument("--bars", dest="until_bars", type=int)
    truth.add_argument("--heartbeat-sec", type=float, default=30.0)
    truth.add_argument("--no-ticks-timeout", dest="no_ticks_timeout_sec", type=float, default=60.0)

    smoke = subparsers.add_parser("smoke-exec", help="place one tiny trade and report")
    smoke.add_argument("--config", default="config/core.yaml")
    smoke.add_argument("--market", choices=["sim", "mt5"])
    smoke.add_argument("--dry-run", choices=["true", "false"])
    smoke.add_argument("--trade-enabled", choices=["true", "false"])
    smoke.add_argument("--symbol")
    smoke.add_argument("--side", choices=["buy", "sell"], default="buy")
    smoke.add_argument("--volume", type=float)
    smoke.add_argument("--sl-pips", type=float)
    smoke.add_argument("--risk-pct", type=float)
    smoke.add_argument("--one-trade", action="store_true")
    smoke.add_argument("--repeat-intent", type=int, default=1)
    smoke.add_argument("--restart-between", action="store_true")

    kill = subparsers.add_parser("kill", help="disarm and flatten omega positions")
    kill.add_argument("--config", default="config/core.yaml")
    kill.add_argument("--flatten", action="store_true")
    kill.add_argument("--no-flatten", action="store_true")
    kill.add_argument("--reason")

    flatten = subparsers.add_parser("flatten", help="list or close omega positions")
    flatten.add_argument("--config", default="config/core.yaml")
    flatten.add_argument("--dry-run", action="store_true")

    report = subparsers.add_parser("report", help="attribution report")
    report.add_argument("--config", default="config/core.yaml")
    report.add_argument("--since", help="e.g. 24h, 2d, or ISO8601 UTC")

    explain = subparsers.add_parser("explain", help="explain top block reasons")
    explain.add_argument("--config", default="config/core.yaml")
    explain.add_argument("--since", help="e.g. 24h, 2d, or ISO8601 UTC")
    explain.add_argument("--top", type=int, default=3)

    ticket = subparsers.add_parser("ticket", help="lookup attribution by MT5 ticket")
    ticket.add_argument("--config", default="config/core.yaml")
    ticket.add_argument("--ticket", type=int, required=True)

    return parser


def _normalize_realtime(args: argparse.Namespace) -> None:
    if not hasattr(args, "realtime") or not hasattr(args, "no_realtime"):
        return
    if args.realtime and args.no_realtime:
        raise SystemExit("choose only one: --realtime or --no-realtime")
    if args.realtime is None and args.no_realtime is None:
        args.realtime = None
        return
    args.realtime = True if args.realtime else False


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "start":
        _normalize_realtime(args)

    if args.command == "start":
        return _cmd_start(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    if args.command == "status":
        return _cmd_status(args)
    if args.command == "config" and args.config_command == "set":
        return _cmd_config_set(args)
    if args.command == "ready":
        return _cmd_ready(args)
    if args.command == "truth-run":
        return _cmd_truth_run(args)
    if args.command == "smoke-exec":
        return _cmd_smoke_exec(args)
    if args.command == "kill":
        return _cmd_kill(args)
    if args.command == "flatten":
        return _cmd_flatten(args)
    if args.command == "report":
        return _cmd_report(args)
    if args.command == "explain":
        return _cmd_explain(args)
    if args.command == "ticket":
        return _cmd_ticket(args)

    return 2


def _parse_value(raw: str):
    text = raw.strip()
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"none", "null"}:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _parse_bool_arg(value: str | None) -> bool | None:
    if value is None:
        return None
    lowered = value.strip().lower()
    if lowered in {"true", "1", "yes", "y"}:
        return True
    if lowered in {"false", "0", "no", "n"}:
        return False
    return None


def _summarize_attribution(journal_path: str | None, minutes: int = 30) -> dict[str, dict[str, int]]:
    if not journal_path or not os.path.exists(journal_path):
        return {}
    since_dt = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    intents_by_edge: dict[str, set[str]] = {}
    orders_by_edge: Counter[str] = Counter()
    try:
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
                event_type = event.get("type")
                if event_type not in {"blocked_intent", "order"}:
                    continue
                payload = event.get("payload", {}) or {}
                edge_id = (payload.get("edge_id") or "unknown").lower()
                intent_id = payload.get("intent_id")
                if intent_id:
                    intents_by_edge.setdefault(edge_id, set()).add(str(intent_id))
                if event_type == "order":
                    reason = payload.get("reason") or ""
                    if reason != "duplicate":
                        orders_by_edge[edge_id] += 1
    except OSError:
        return {}
    summary: dict[str, dict[str, int]] = {}
    edges = set(intents_by_edge.keys()) | set(orders_by_edge.keys())
    for edge_id in edges:
        summary[edge_id] = {
            "intents": len(intents_by_edge.get(edge_id, set())),
            "orders": int(orders_by_edge.get(edge_id, 0)),
        }
    return summary


def _summarize_blocked_reasons(journal_path: str | None, minutes: int = 30) -> list[dict[str, int | str]]:
    if not journal_path or not os.path.exists(journal_path):
        return []
    since_dt = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    reasons: Counter[str] = Counter()
    try:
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
                event_type = event.get("type")
                if event_type not in {"blocked_intent", "order"}:
                    continue
                payload = event.get("payload", {}) or {}
                reason = payload.get("reason")
                if reason:
                    reasons[str(reason)] += 1
    except OSError:
        return []
    return [{"reason": reason, "count": count} for reason, count in reasons.most_common(3)]


def _last_trade(journal_path: str | None) -> dict[str, object] | None:
    if not journal_path or not os.path.exists(journal_path):
        return None
    latest_time: datetime | None = None
    latest_payload: dict[str, object] | None = None
    try:
        with open(journal_path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "order":
                    continue
                payload = event.get("payload", {}) or {}
                status = payload.get("status")
                if status not in {"submitted", "filled"}:
                    continue
                time_utc = _parse_time(event.get("time_utc"))
                if time_utc is None:
                    continue
                if latest_time is None or time_utc > latest_time:
                    latest_time = time_utc
                    latest_payload = payload
    except OSError:
        return None
    if latest_time is None or latest_payload is None:
        return None
    return {
        "time_utc": latest_time.isoformat(),
        "edge_id": latest_payload.get("edge_id"),
        "symbol": latest_payload.get("symbol"),
        "timeframe": latest_payload.get("timeframe"),
    }


def _format_status_summary(
    status: dict,
    config: CoreConfig,
    *,
    last_trade: dict[str, object] | None,
    blocked_reasons: list[dict[str, int | str]],
    recent_intents: int | None,
    one_line: bool = False,
) -> str:
    runtime = status.get("runtime", {}) or {}
    execution = status.get("execution", {}) or {}
    trading = status.get("trading", {}) or {}
    counts = status.get("counts", {}) or {}
    prop = status.get("prop", {}) or {}
    positions = status.get("positions", {}) or {}

    state = _state_label(runtime.get("state"))
    mode = execution.get("mode") or "unknown"
    armed = _flag(runtime.get("armed"))
    trading_enabled = _flag(trading.get("enabled"))
    dry_run = _flag(runtime.get("dry_run"))

    open_total = positions.get("open_total")
    open_pnl = positions.get("open_pnl")
    if open_total is None:
        open_total = prop.get("open_positions_total")
    if open_pnl is None:
        open_pnl = prop.get("open_pnl")
    open_total_text = str(open_total) if open_total is not None else "n/a"

    headroom_daily = _format_pct(prop.get("headroom_daily_pct"))
    headroom_max = _format_pct(prop.get("headroom_max_pct"))
    governor_state = prop.get("governor_state") or "n/a"

    equity = prop.get("equity_now")
    balance = prop.get("balance_now")

    last_edge_line = _format_last_trade(last_trade)
    why = _why_nothing_trading(counts, blocked_reasons, status, config, recent_intents)

    if one_line:
        base = (
            f"Omega Core - {state} | mode {mode} | armed {armed} | trading {trading_enabled} | "
            f"dry-run {dry_run} | open {open_total_text} | pnl {_format_money(open_pnl)} | "
            f"headroom {headroom_daily}/{headroom_max}"
        )
        if last_edge_line:
            base += f" | last {last_edge_line}"
        if why:
            base += f" | why {why}"
        return base

    lines = [
        f"Omega Core - {state}",
        f"Flags: Armed {armed} | Trading {trading_enabled} | Dry-run {dry_run} | Mode {mode}",
        f"Positions: open {open_total_text} | open PnL {_format_money(open_pnl)}",
        f"Today (FTMO): headroom daily {headroom_daily} | headroom max {headroom_max} | state {governor_state}",
    ]
    if equity is not None or balance is not None:
        lines.append(f"Equity: {_format_money(equity)} | Balance: {_format_money(balance)}")
    if last_edge_line:
        lines.append(f"Last trade: {last_edge_line}")
    if why:
        lines.append(f"Why nothing is trading: {why}")
    return "\n".join(lines)


def _format_last_trade(last_trade: dict[str, object] | None) -> str | None:
    if not last_trade:
        return None
    edge_id = last_trade.get("edge_id") or "unknown"
    symbol = last_trade.get("symbol") or "unknown"
    timeframe = last_trade.get("timeframe") or "n/a"
    time_utc = _format_time(last_trade.get("time_utc"))
    return f"{edge_id} {symbol} {timeframe} @ {time_utc}"


def _why_nothing_trading(
    counts: dict[str, int],
    blocked_reasons: list[dict[str, int | str]],
    status: dict,
    config: CoreConfig,
    recent_intents: int | None,
) -> str | None:
    if recent_intents is not None:
        if recent_intents > 0:
            return None
    elif counts.get("intents", 0) > 0:
        return None
    if blocked_reasons:
        top = blocked_reasons[0]
        return str(top.get("reason") or "blocked")
    now_utc = _parse_time(status.get("engine_time_utc"))
    if now_utc and _outside_all_sessions(now_utc, config):
        return "outside session"
    return "strategy filters/no signals"


def _outside_all_sessions(now_utc: datetime, config: CoreConfig) -> bool:
    edges = [
        ("curry", config.edges.curry),
        ("klay", config.edges.klay),
        ("westbrook", config.edges.westbrook),
    ]
    active = [edge for edge in edges if getattr(edge[1], "enabled", False)]
    if not active:
        return True
    for _, edge in active:
        session = edge.session
        if _in_session(now_utc, session):
            return False
    return True


def _in_session(now_utc: datetime, session) -> bool:
    hour = now_utc.hour
    weekday = now_utc.weekday()
    allowed = getattr(session, "allowed_weekdays", []) or []
    if allowed and weekday not in allowed:
        return False
    start = int(getattr(session, "start_hour", 0))
    end = int(getattr(session, "end_hour", 0))
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _state_label(value: object) -> str:
    text = str(value or "").strip().lower()
    if text == "running":
        return "RUNNING"
    if text == "stopped":
        return "STOPPED"
    if text:
        return text.upper()
    return "UNKNOWN"


def _flag(value: object) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "n/a"


def _format_uptime(value: object) -> str:
    if value is None:
        return "n/a"
    try:
        total = int(value)
    except (TypeError, ValueError):
        return "n/a"
    if total < 60:
        return f"{total}s"
    minutes = total // 60
    seconds = total % 60
    if minutes < 60:
        return f"{minutes}m{seconds:02d}s"
    hours = minutes // 60
    minutes = minutes % 60
    return f"{hours}h{minutes:02d}m{seconds:02d}s"


def _format_pct(value: object) -> str:
    try:
        if value is None:
            return "n/a"
        pct = float(value) * 100.0
        return f"{pct:.2f}%"
    except (TypeError, ValueError):
        return "n/a"


def _format_money(value: object) -> str:
    if value is None:
        return "n/a"
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return "n/a"
    sign = "+" if amount > 0 else ""
    return f"{sign}${amount:,.2f}"


def _format_time(value: object) -> str:
    if not value:
        return "n/a"
    text = str(value)
    if "T" in text:
        time_part = text.split("T", 1)[1]
        time_part = time_part.replace("Z", "")
        time_part = time_part.split(".", 1)[0]
        if time_part:
            suffix = "Z" if text.endswith("Z") else ""
            return f"{time_part}{suffix}"
    return text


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


if __name__ == "__main__":
    raise SystemExit(main())
