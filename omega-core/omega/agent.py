from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
import os
from typing import Sequence

from omega.config.schema import CoreConfig
from omega.core.clock import DeterministicClock, SystemUTCClock, utc_iso, utc_now
from omega.core.lifecycle import RuntimeState
from omega.execution.adapter import build_executor
from omega.execution.attribution import intent_attribution
from omega.execution.orders import OrderEvent, OrderIntent
from omega.execution.positions import StopLossEnforcer
from omega.ftmo_governor import FTMOGovernor
from omega.market.snapshot import DeterministicMarketDataProvider, MarketSnapshot
from omega.market.mt5 import MT5MarketDataProvider
from omega.risk.guards import BasicRiskManager, BlockedIntent
from omega.status.model import Status, StatusStore
from omega.strategies.registry import build_strategies
from omega.util.journal import FileJournal, JournalEvent


@dataclass
class AgentMetrics:
    ticks: int = 0
    intents: int = 0
    allowed: int = 0
    blocked: int = 0
    orders: int = 0


class Agent:
    def __init__(
        self,
        config: CoreConfig,
        clock,
        market,
        strategies: Sequence,
        risk_manager,
        position_manager,
        executor,
        prop_governor: FTMOGovernor | None,
        journal: FileJournal,
        status_store: StatusStore,
    ) -> None:
        self.config = config
        self.clock = clock
        self.market = market
        self.strategies = list(strategies)
        self.risk_manager = risk_manager
        self.position_manager = position_manager
        self.executor = executor
        self.prop_governor = prop_governor
        self.journal = journal
        self.status_store = status_store
        self.runtime = RuntimeState(armed=config.runtime.armed)
        self.metrics = AgentMetrics()
        self._logger = logging.getLogger("omega.agent")
        self._running = False
        self._start_time: datetime | None = None
        self._last_snapshot: MarketSnapshot | None = None
        self._last_event_time: datetime | None = None
        self._last_error: str | None = None
        self._prop_status: dict | None = None
        self._kill_switch_seen = False
        self._executor_disarmed = False
        self._deadman_warning: str | None = None
        self._deadman_last_warn: datetime | None = None
        self._positions_summary: dict | None = None

    def run(self, max_ticks: int | None = None) -> None:
        if self._running:
            return
        self._running = True
        self.runtime.start()
        self._start_time = self.clock.now()

        try:
            while self._running:
                self.tick()
                if max_ticks is not None and self.metrics.ticks >= max_ticks:
                    break
                if self.config.runtime.max_ticks is not None and self.metrics.ticks >= self.config.runtime.max_ticks:
                    break
                self.clock.sleep(self.config.runtime.tick_seconds)
        finally:
            self.runtime.stop()
            self._update_status(self.clock.now())
            self._running = False

    def stop(self) -> None:
        self._running = False
        self.runtime.stop()
        self._update_status(self.clock.now())

    def tick(self) -> None:
        now = self.clock.now()
        self.metrics.ticks += 1

        snapshot = self.market.get_snapshot()
        self._last_snapshot = snapshot

        self._check_deadman(snapshot, now)

        if self._check_kill_switch(now):
            self._update_status(now)
            self.clock.advance()
            return

        intents: list[OrderIntent] = []
        for strategy in self.strategies:
            try:
                intents.extend(strategy.generate(snapshot))
            except Exception as exc:
                self._last_error = f"strategy_error:{strategy.name}:{exc}"
                self._logger.exception("Strategy failed: %s", strategy.name)
        self.metrics.intents += len(intents)

        filtered, blocked_positions = self.position_manager.filter_intents(intents)
        disarm_reasons = {"stop_loss_required", "risk_unknown", "sl_policy_unavailable"}
        if any(blocked.reason == "stop_loss_required" for blocked in blocked_positions):
            self.runtime.disarm()
            self._last_error = "stop_loss_required"
        risk_decision = self.risk_manager.evaluate(filtered, snapshot)
        if any(blocked.reason in disarm_reasons for blocked in risk_decision.blocked):
            self.runtime.disarm()
            self._last_error = "risk_policy_failure"

        allowed = list(risk_decision.allowed)
        blocked = list(blocked_positions) + list(risk_decision.blocked)

        if self.prop_governor is not None:
            decision = self.prop_governor.evaluate(allowed, snapshot, now)
            allowed = list(decision.allowed)
            blocked.extend(decision.blocked)
            self._prop_status = decision.status
            if decision.disarm_reason:
                self.runtime.disarm()
                self._last_error = decision.disarm_reason
                self._write_event("prop_disarm", now, {"reason": decision.disarm_reason})
            for warning in decision.warnings:
                self._write_event("prop_warning", now, {"warning": warning})

        can_trade = self.runtime.can_trade(self.config.trading.enabled)
        if not can_trade and allowed:
            reason = "trading_disabled" if not self.config.trading.enabled else "runtime_disarmed"
            blocked.extend([BlockedIntent(intent=intent, reason=reason) for intent in allowed])
            allowed = []

        self.metrics.allowed += len(allowed)
        self.metrics.blocked += len(blocked)

        order_events: list[OrderEvent] = []
        if can_trade:
            order_events = self.executor.submit_intents(allowed)
        self.metrics.orders += len(order_events)

        executor_disarm = getattr(self.executor, "disarm_reason", None)
        if executor_disarm and not self._executor_disarmed:
            self._executor_disarmed = True
            self.runtime.disarm()
            self._last_error = executor_disarm
            self._write_event("executor_disarm", now, {"reason": executor_disarm})

        self._write_event("tick", now, {"tick": self.metrics.ticks, "intents": len(intents), **_prop_fields(self._prop_status)})
        for blocked_intent in blocked:
            attr = intent_attribution(blocked_intent.intent)
            self._write_event(
                "blocked_intent",
                now,
                {"intent_id": blocked_intent.intent.intent_id, "reason": blocked_intent.reason, **attr},
            )
        intent_lookup = {intent.intent_id: intent for intent in allowed}
        for order_event in order_events:
            attr = {}
            intent = intent_lookup.get(order_event.intent_id)
            if intent is not None:
                attr = intent_attribution(intent)
            details = order_event.details or {}
            self._write_event(
                "order",
                order_event.time,
                {
                    "intent_id": order_event.intent_id,
                    "status": order_event.status.value,
                    "reason": order_event.reason,
                    **attr,
                    **details,
                },
            )

        self._update_status(now)
        self.clock.advance()

    def _check_kill_switch(self, now: datetime) -> bool:
        path = self.config.runtime.kill_switch_file
        if not path:
            return False
        if not os.path.exists(path):
            return False
        if not self._kill_switch_seen:
            self._kill_switch_seen = True
            self.runtime.disarm()
            self._last_error = "kill_switch"
            flattened = None
            if hasattr(self.executor, "flatten_omega_positions"):
                try:
                    flattened = self.executor.flatten_omega_positions()
                except Exception as exc:  # pragma: no cover - safety net
                    self._last_error = f"kill_switch_flatten_error:{exc}"
            payload = {"path": path}
            if flattened is not None:
                if isinstance(flattened, dict):
                    payload.update({"flatten_summary": flattened, "positions_closed": flattened.get("closed")})
                else:
                    payload["positions_closed"] = flattened
            self._write_event("kill_switch", now, payload)
        return True

    def _check_deadman(self, snapshot: MarketSnapshot, now: datetime) -> None:
        threshold = self.config.runtime.deadman_tick_sec
        if threshold <= 0:
            return
        ages = snapshot.tick_age_sec or {}
        statuses = snapshot.tick_status or {}
        all_stale = False
        if ages:
            all_stale = all(age >= threshold for age in ages.values() if age is not None)
        elif statuses:
            all_stale = all(status in {"no_ticks", "tick_stale"} for status in statuses.values())
        if not ages and not statuses:
            return
        if all_stale:
            if self._deadman_warning != "tick_stale":
                self._deadman_warning = "tick_stale"
                self._deadman_last_warn = now
                self._write_event("deadman_warning", now, {"reason": "tick_stale", "threshold_sec": threshold})
            return
        if self._deadman_warning is not None:
            self._deadman_warning = None
            self._deadman_last_warn = None

    def _write_event(self, event_type: str, time: datetime, payload: dict) -> None:
        merged = dict(payload)
        for key, value in _prop_fields(self._prop_status).items():
            merged.setdefault(key, value)
        self.journal.write(JournalEvent(event_type=event_type, time=time, payload=merged))
        self._last_event_time = time

    def _update_status(self, now: datetime) -> None:
        if self._start_time is None:
            self._start_time = now
        self._positions_summary = self._positions_snapshot()
        snapshot_time = utc_iso(self._last_snapshot.as_of) if self._last_snapshot else None
        status = Status(
            schema_version=1,
            engine_time_utc=utc_iso(now),
            runtime={
                "state": self.runtime.state,
                "armed": self.runtime.armed,
                "dry_run": self.config.runtime.dry_run,
                "tick_seconds": self.config.runtime.tick_seconds,
                "uptime_s": int((now - self._start_time).total_seconds()),
                "last_heartbeat_utc": utc_iso(now),
                "deadman_warning": self._deadman_warning,
            },
            execution={
                "mode": self.config.execution.mode,
            },
            trading={"enabled": self.config.trading.enabled},
            market={
                "symbols": sorted(self._last_snapshot.symbols.keys()) if self._last_snapshot else [],
                "last_snapshot_utc": snapshot_time,
            },
            counts={
                "ticks": self.metrics.ticks,
                "intents": self.metrics.intents,
                "allowed": self.metrics.allowed,
                "blocked": self.metrics.blocked,
                "orders": self.metrics.orders,
            },
            journal={
                "path": self.journal.path,
                "last_event_utc": utc_iso(self._last_event_time) if self._last_event_time else None,
            },
            last_error=self._last_error,
            prop=self._prop_status,
            positions=self._positions_summary,
        )
        self.status_store.update(status)

    def _positions_snapshot(self) -> dict | None:
        if self.config.execution.mode != "mt5":
            return None
        if not hasattr(self.executor, "positions_summary"):
            return None
        try:
            return self.executor.positions_summary()
        except Exception as exc:  # pragma: no cover - safety net
            self._logger.warning("Positions summary failed: %s", exc)
            return {"error": str(exc)}


def _prop_fields(status: dict | None) -> dict[str, object]:
    if not status:
        return {
            "governor_state": None,
            "headroom_daily_pct": None,
            "headroom_max_pct": None,
            "would_block_reason": None,
        }
    return {
        "governor_state": status.get("governor_state"),
        "headroom_daily_pct": status.get("headroom_daily_pct"),
        "headroom_max_pct": status.get("headroom_max_pct"),
        "would_block_reason": status.get("would_block_reason"),
    }


def build_agent(config: CoreConfig) -> Agent:
    if config.runtime.market_source == "mt5":
        clock = SystemUTCClock()
    elif config.runtime.dry_run:
        clock = DeterministicClock(
            start=utc_now(),
            step_seconds=config.runtime.tick_seconds,
            realtime=config.runtime.realtime,
        )
    else:
        clock = SystemUTCClock()

    if config.runtime.market_source == "mt5":
        symbols = _market_symbols(config)
        max_tick_age_sec = max(10.0, config.runtime.tick_seconds * 3.0)
        market = MT5MarketDataProvider(symbols, max_tick_age_sec=max_tick_age_sec, clock=clock)
    else:
        market = DeterministicMarketDataProvider(clock, config.market.symbols)

    strategies = build_strategies(config)

    risk_manager = BasicRiskManager(config)
    position_manager = StopLossEnforcer()
    executor = build_executor(config, clock=clock)
    journal = FileJournal(config.runtime.journal_file)
    status_store = StatusStore(config.runtime.status_file)
    prop_governor = FTMOGovernor(config) if config.prop.enabled else None

    return Agent(
        config=config,
        clock=clock,
        market=market,
        strategies=strategies,
        risk_manager=risk_manager,
        position_manager=position_manager,
        executor=executor,
        prop_governor=prop_governor,
        journal=journal,
        status_store=status_store,
    )


def _market_symbols(config: CoreConfig) -> list[str]:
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
