from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from typing import Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from omega.config.schema import CoreConfig, PropConfig
from omega.execution.orders import OrderIntent, OrderSide
from omega.risk.guards import BlockedIntent
from omega.market.mt5_utils import initialize_mt5
from omega.strategies.types import get_pip_size


@dataclass(frozen=True)
class PositionInfo:
    symbol: str
    volume: float
    price_open: float
    stop_loss: float | None
    side: OrderSide


@dataclass
class AccountSnapshot:
    equity: float | None
    balance: float | None
    open_positions: list[PositionInfo]
    open_pnl: float | None
    realized_pnl_today: float | None
    trades_today: int | None
    trading_days: int | None
    server_time_utc: datetime | None
    errors: list[str] = field(default_factory=list)


@dataclass
class GovernorDecision:
    allowed: list[OrderIntent]
    blocked: list[BlockedIntent]
    disarm_reason: str | None
    status: dict[str, object]
    warnings: list[str]


class FTMOGovernor:
    def __init__(self, config: CoreConfig) -> None:
        self._config = config
        self._prop = config.prop
        self._market_source = config.runtime.market_source
        self._day_key: str | None = None
        self._day_start_equity: float | None = None
        self._start_balance: float | None = None
        self._warnings_emitted: set[str] = set()
        self.last_status: dict[str, object] = {}
        self.last_warnings: list[str] = []
        self._logger = logging.getLogger("omega.ftmo")

    def evaluate(
        self,
        intents: Sequence[OrderIntent],
        snapshot,
        now_utc: datetime,
    ) -> GovernorDecision:
        if not self._prop.enabled:
            status = {
                "enabled": False,
                "provider": self._prop.provider,
                "governor_state": "disabled",
                "would_block_reason": None,
            }
            self.last_status = status
            self.last_warnings = []
            return GovernorDecision(list(intents), [], None, status, [])

        try:
            return self._evaluate_enabled(intents, snapshot, now_utc)
        except Exception as exc:  # pragma: no cover - safety net
            self._logger.exception("FTMO governor failed")
            reason = "GOVERNOR_ERROR"
            blocked = [BlockedIntent(intent=intent, reason=reason) for intent in intents]
            status = {
                "enabled": True,
                "provider": self._prop.provider,
                "disarm_reason": reason,
                "error": str(exc),
                "governor_state": "error",
                "would_block_reason": reason,
            }
            self.last_status = status
            self.last_warnings = []
            return GovernorDecision([], blocked, reason, status, [])

    def _evaluate_enabled(
        self,
        intents: Sequence[OrderIntent],
        snapshot,
        now_utc: datetime,
    ) -> GovernorDecision:
        reason = None
        warnings: list[str] = []
        prop = self._prop

        if prop.provider.lower() != "ftmo":
            reason = "PROP_PROVIDER_UNSUPPORTED"

        tz = _get_zoneinfo(prop.day_tz)
        if tz is None:
            reason = reason or "DAY_TZ_INVALID"

        account = self._account_snapshot(now_utc, tz)
        if account.errors:
            reason = reason or account.errors[0].upper()

        day_key = _day_key(now_utc, tz) if tz else None
        if day_key and day_key != self._day_key:
            self._day_key = day_key
            if account.equity is not None:
                self._day_start_equity = account.equity
            self._warnings_emitted.clear()

        if self._start_balance is None and account.balance is not None:
            self._start_balance = account.balance

        equity = account.equity
        balance = account.balance
        day_start_equity = self._day_start_equity

        if equity is None or equity <= 0:
            reason = reason or "ACCOUNT_EQUITY_UNAVAILABLE"
        if balance is None or balance <= 0:
            reason = reason or "ACCOUNT_BALANCE_UNAVAILABLE"
        if day_start_equity is None or day_start_equity <= 0:
            reason = reason or "DAY_START_EQUITY_UNAVAILABLE"
        if self._start_balance is None or self._start_balance <= 0:
            reason = reason or "START_BALANCE_UNAVAILABLE"

        daily_drawdown_pct = _drawdown_pct(day_start_equity, equity) if day_start_equity and equity else None
        max_drawdown_pct = _drawdown_pct(self._start_balance, equity) if self._start_balance and equity else None
        headroom_daily = _headroom_pct(prop.daily_loss_limit_pct, daily_drawdown_pct)
        headroom_max = _headroom_pct(prop.max_total_loss_limit_pct, max_drawdown_pct)

        if prop.daily_loss_limit_pct > 0 and daily_drawdown_pct is not None:
            if daily_drawdown_pct >= prop.daily_loss_limit_pct:
                reason = reason or "DAILY_LOSS_CAP"

        if prop.max_total_loss_limit_pct > 0 and max_drawdown_pct is not None:
            if max_drawdown_pct >= prop.max_total_loss_limit_pct:
                reason = reason or "MAX_LOSS_CAP"

        open_positions = account.open_positions or []
        open_positions_total = len(open_positions)
        if prop.max_open_positions_total > 0 and open_positions_total > prop.max_open_positions_total:
            reason = reason or "MAX_OPEN_POSITIONS"

        open_risk_pct = None
        if prop.max_open_risk_pct > 0:
            open_risk_pct = _open_risk_pct(open_positions, equity)
            if open_risk_pct is None:
                reason = reason or "OPEN_RISK_UNKNOWN"
            elif open_risk_pct > prop.max_open_risk_pct:
                reason = reason or "MAX_OPEN_RISK"

        if prop.max_trades_per_day > 0:
            if account.trades_today is None:
                reason = reason or "TRADES_TODAY_UNAVAILABLE"
            elif account.trades_today >= prop.max_trades_per_day:
                reason = reason or "MAX_TRADES_PER_DAY"

        if prop.min_trading_days > 0 and account.trading_days is None:
            reason = reason or "MIN_DAYS_UNKNOWN"

        in_blackout, blackout_error = _in_news_blackout(now_utc, prop.news_blackout)
        if blackout_error:
            reason = reason or "NEWS_WINDOW_INVALID"
        elif in_blackout:
            reason = reason or "NEWS_BLACKOUT"

        profit_pct = _profit_pct(self._start_balance, equity) if self._start_balance and equity else None
        min_days_met = account.trading_days is not None and account.trading_days >= prop.min_trading_days
        if prop.profit_target_pct > 0 and profit_pct is not None:
            if profit_pct >= prop.profit_target_pct and min_days_met:
                reason = reason or "PROFIT_TARGET_REACHED"

        warnings_active = []
        warnings_active.extend(_warn_headroom("daily_loss", prop.daily_loss_limit_pct, daily_drawdown_pct, prop.headroom_warn_pct))
        warnings_active.extend(_warn_headroom("max_loss", prop.max_total_loss_limit_pct, max_drawdown_pct, prop.headroom_warn_pct))
        new_warnings = [warn for warn in warnings_active if warn not in self._warnings_emitted]
        if new_warnings:
            self._warnings_emitted.update(new_warnings)
            warnings.extend(new_warnings)

        min_days_remaining = None
        if account.trading_days is not None:
            min_days_remaining = max(0, prop.min_trading_days - account.trading_days)

        status = {
            "enabled": True,
            "provider": prop.provider,
            "day_tz": prop.day_tz,
            "day_key": self._day_key,
            "day_start_equity": self._day_start_equity,
            "start_balance": self._start_balance,
            "equity_now": equity,
            "balance_now": balance,
            "daily_drawdown_pct": daily_drawdown_pct,
            "max_drawdown_pct": max_drawdown_pct,
            "headroom_daily_pct": headroom_daily,
            "headroom_max_pct": headroom_max,
            "open_positions_total": open_positions_total,
            "open_risk_pct": open_risk_pct,
            "open_pnl": account.open_pnl,
            "realized_pnl_today": account.realized_pnl_today,
            "trades_today": account.trades_today,
            "trading_days": account.trading_days,
            "min_trading_days": prop.min_trading_days,
            "min_trading_days_remaining": min_days_remaining,
            "profit_pct": profit_pct,
            "warnings_active": warnings_active,
            "disarm_reason": reason,
            "governor_state": "blocked" if reason else "ok",
            "would_block_reason": reason,
            "server_time_utc": account.server_time_utc.isoformat() if account.server_time_utc else None,
        }

        self.last_status = status
        self.last_warnings = warnings_active

        if reason:
            blocked = [BlockedIntent(intent=intent, reason=reason) for intent in intents]
            return GovernorDecision([], blocked, reason, status, warnings)

        return GovernorDecision(list(intents), [], None, status, warnings)

    def _account_snapshot(self, now_utc: datetime, tz: ZoneInfo | None) -> AccountSnapshot:
        if self._market_source == "mt5":
            return _mt5_account_snapshot(now_utc, tz, self._prop)
        return _sim_account_snapshot(now_utc, self._config)


def _sim_account_snapshot(now_utc: datetime, config: CoreConfig) -> AccountSnapshot:
    equity = config.risk.account_equity
    return AccountSnapshot(
        equity=equity,
        balance=equity,
        open_positions=[],
        open_pnl=0.0,
        realized_pnl_today=0.0,
        trades_today=0,
        trading_days=0,
        server_time_utc=now_utc,
    )


def _mt5_account_snapshot(now_utc: datetime, tz: ZoneInfo | None, prop: PropConfig) -> AccountSnapshot:
    errors: list[str] = []
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return AccountSnapshot(None, None, [], None, None, None, None, None, ["mt5_unavailable"])

    ok, reason, _detail = initialize_mt5(mt5)
    if not ok:
        errors.append(reason)

    account = mt5.account_info()
    if account is None:
        errors.append("account_info_unavailable")

    equity = float(account.equity) if account else None
    balance = float(account.balance) if account else None

    positions = mt5.positions_get()
    if positions is None:
        errors.append("positions_unavailable")
        positions_list: list[PositionInfo] = []
        open_pnl = None
    else:
        positions_list = []
        open_pnl = 0.0
        for pos in positions:
            side = OrderSide.BUY if pos.type == mt5.POSITION_TYPE_BUY else OrderSide.SELL
            positions_list.append(
                PositionInfo(
                    symbol=pos.symbol,
                    volume=float(pos.volume),
                    price_open=float(pos.price_open),
                    stop_loss=float(pos.sl) if pos.sl else None,
                    side=side,
                )
            )
            open_pnl += float(pos.profit)

    server_time = None
    try:
        server_ts = mt5.time_current()
        if server_ts:
            server_time = datetime.fromtimestamp(server_ts, tz=timezone.utc)
    except Exception:
        server_time = None

    day_start_utc = _day_start_utc(now_utc, tz) if tz else None
    realized_pnl_today = None
    trades_today = None
    trading_days = None
    if day_start_utc and tz:
        lookback_days = max(prop.min_trading_days * 3, 30)
        lookback_start = day_start_utc - timedelta(days=lookback_days)
        deals = mt5.history_deals_get(lookback_start, now_utc)
        if deals is None:
            errors.append("history_unavailable")
        else:
            realized_pnl_today = 0.0
            trades_today = 0
            trading_days_set: set[str] = set()
            for deal in deals:
                deal_time = datetime.fromtimestamp(deal.time, tz=timezone.utc)
                day_key = _day_key(deal_time, tz)
                if deal_time >= day_start_utc:
                    realized_pnl_today += float(getattr(deal, "profit", 0.0))
                    realized_pnl_today += float(getattr(deal, "swap", 0.0))
                    realized_pnl_today += float(getattr(deal, "commission", 0.0))
                entry_in = getattr(mt5, "DEAL_ENTRY_IN", None)
                if entry_in is not None:
                    if deal.entry == entry_in and _deal_is_trade(mt5, deal):
                        trades_today += 1 if deal_time >= day_start_utc else 0
                        trading_days_set.add(day_key)
                else:
                    if _deal_is_trade(mt5, deal):
                        trades_today += 1 if deal_time >= day_start_utc else 0
                        trading_days_set.add(day_key)
            trading_days = len(trading_days_set)

    return AccountSnapshot(
        equity=equity,
        balance=balance,
        open_positions=positions_list,
        open_pnl=open_pnl,
        realized_pnl_today=realized_pnl_today,
        trades_today=trades_today,
        trading_days=trading_days,
        server_time_utc=server_time or now_utc,
        errors=errors,
    )


def _deal_is_trade(mt5, deal) -> bool:
    deal_type_buy = getattr(mt5, "DEAL_TYPE_BUY", None)
    deal_type_sell = getattr(mt5, "DEAL_TYPE_SELL", None)
    if deal_type_buy is None or deal_type_sell is None:
        return True
    return deal.type in (deal_type_buy, deal_type_sell)


def _get_zoneinfo(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return None


def _day_key(now_utc: datetime, tz: ZoneInfo) -> str:
    local = now_utc.astimezone(tz)
    return local.date().isoformat()


def _day_start_utc(now_utc: datetime, tz: ZoneInfo) -> datetime:
    local = now_utc.astimezone(tz)
    local_midnight = datetime(local.year, local.month, local.day, tzinfo=tz)
    return local_midnight.astimezone(timezone.utc)


def _parse_utc(value: str) -> datetime | None:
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


def _in_news_blackout(now_utc: datetime, windows: list[dict[str, str]]) -> tuple[bool, bool]:
    for window in windows:
        start_raw = window.get("start_utc")
        end_raw = window.get("end_utc")
        start = _parse_utc(start_raw) if isinstance(start_raw, str) else None
        end = _parse_utc(end_raw) if isinstance(end_raw, str) else None
        if start is None or end is None:
            return False, True
        if start <= now_utc <= end:
            return True, False
    return False, False


def _drawdown_pct(start_value: float, current_value: float) -> float:
    if start_value <= 0:
        return 0.0
    drawdown = max(0.0, start_value - current_value)
    return drawdown / start_value


def _profit_pct(start_value: float, current_value: float) -> float:
    if start_value <= 0:
        return 0.0
    return (current_value - start_value) / start_value


def _headroom_pct(limit_pct: float, drawdown_pct: float | None) -> float | None:
    if limit_pct <= 0 or drawdown_pct is None:
        return None
    remaining = max(0.0, limit_pct - drawdown_pct)
    return remaining / limit_pct


def _warn_headroom(prefix: str, limit_pct: float, drawdown_pct: float | None, thresholds: list[float]) -> list[str]:
    if limit_pct <= 0 or drawdown_pct is None:
        return []
    usage = drawdown_pct / limit_pct if limit_pct > 0 else 0.0
    warnings: list[str] = []
    for threshold in thresholds:
        if usage >= threshold:
            warnings.append(f"{prefix}_{int(threshold * 100)}")
    return warnings


def _open_risk_pct(positions: list[PositionInfo], equity: float | None) -> float | None:
    if equity is None or equity <= 0:
        return None
    total_risk = 0.0
    for pos in positions:
        if pos.stop_loss is None:
            return None
        pip_size = get_pip_size(pos.symbol)
        if pip_size <= 0:
            return None
        if pos.side == OrderSide.BUY:
            distance = pos.price_open - pos.stop_loss
        else:
            distance = pos.stop_loss - pos.price_open
        if distance <= 0:
            return None
        pips = distance / pip_size
        pip_value = _pip_value_per_lot(pos.symbol, pos.price_open)
        total_risk += pips * pip_value * pos.volume
    return total_risk / equity if equity > 0 else None


def _pip_value_per_lot(symbol: str, price: float) -> float:
    sym = (symbol or "").upper().strip()
    if len(sym) == 6 and sym.isalpha():
        pip_size = get_pip_size(sym)
        pip_value_quote = pip_size * 100000.0
        base = sym[:3]
        quote = sym[3:]
        if quote == "USD":
            return pip_value_quote
        if base == "USD":
            return pip_value_quote / price if price else pip_value_quote
        return pip_value_quote / price if price else pip_value_quote
    return 1.0
