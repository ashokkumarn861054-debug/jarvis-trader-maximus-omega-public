"""What the agents of one request may read, for one person. Each thing is fetched once per request.

Agents reach the application only through :class:`PlatformData`. It has no method that places, changes, or cancels
an order, or that writes anything at all.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import make_url

from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.contracts.market import CandleSeries, OrderBookSnapshot, TradePrint
from core.contracts.schemas import DemoOrderRequest, MarketQuote
from core.contracts.vocabulary import Timeframe
from core.exceptions import InvalidRequestError, NoMarketDataError
from core.observability.metrics import METRICS
from infrastructure.database.models import AgentRunRecord, AuditLogRecord
from infrastructure.database.session import DatabaseManager
from services.accounts.service import AccountService
from services.agents.framework import AccountData
from services.execution.live_boundary import LiveExecutionBoundary, readiness_summary
from services.execution.paper import PaperTradingEngine
from services.jobs.leases import JobLeases
from services.market_data.service import MAX_BARS, MarketDataService
from services.markets.instruments import MarketCategory, get_instrument
from services.monitoring.monitor import MonitoringService
from services.monitoring.notifications import NotificationCenter
from services.news.service import NewsService
from services.research.forecasts import ForecastBook
from services.research.lab import StrategyLab
from services.risk.analytics import Holding
from services.risk.dashboard import holdings_from
from services.risk.policy import RiskPolicy

log = logging.getLogger(__name__)

#: History is fetched in a few sizes, so that agents asking for 60 and 500 bars share one download.
_SIZES = (750, 1_600, 3_100)
_SHARES = (MarketCategory.INDIAN_EQUITIES, MarketCategory.GLOBAL_EQUITIES, MarketCategory.INTERNATIONAL_EQUITIES)


@dataclass(frozen=True)
class Caller:
    """The person who asks, with the permissions of this request."""

    user_id: str
    role: str
    scopes: frozenset[str]


class _Memo:
    """Each value is made once, also when several agents ask at the same time. A failure is remembered too."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._locks: dict[Any, threading.Lock] = {}
        self._values: dict[Any, tuple[bool, Any]] = {}

    def get(self, key: Any, make: Callable[[], Any]) -> Any:
        with self._lock:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self._values:
                try:
                    self._values[key] = (True, make())
                except Exception as exc:  # re-raised for every agent that asks
                    self._values[key] = (False, exc)
        ok, value = self._values[key]
        if not ok:
            raise value
        return value


@dataclass
class AgentPlatform:
    """The application's services, as far as agents may read them."""

    settings: Settings
    db: DatabaseManager
    market_data: MarketDataService
    paper: PaperTradingEngine
    lab: StrategyLab
    monitoring: MonitoringService
    notifications: NotificationCenter
    accounts: AccountService
    leases: JobLeases
    live_boundary: LiveExecutionBoundary
    forecasts: ForecastBook
    health: Callable[[], dict[str, Any]]
    last_audit: Callable[[], Any]
    news: NewsService
    ai_status: Callable[[], dict[str, Any]]
    clock: Callable[[], datetime]

    def session(self, caller: Caller, *, simulated: bool = False) -> PlatformData:
        return PlatformData(self, caller, simulated)


class _PaperAccount:
    def __init__(self, data: PlatformData) -> None:
        self._data = data
        self._paper = data.platform.paper
        self._user = data.caller.user_id

    def _get(self, key: str, make: Callable[[], Any]) -> Any:
        def ready() -> Any:
            self._data.memo.get("account", lambda: self._paper.ensure_account(self._user))
            return make()

        return self._data.memo.get(("account", key), ready)

    def portfolio(self) -> dict[str, Any]:
        return dict(self._get("portfolio", lambda: self._paper.reports.portfolio(self._user)))

    def holdings(self) -> list[Holding]:
        return list(self._get("holdings", lambda: holdings_from(self._paper.reports.account_state(self._user))))

    def limits(self) -> RiskPolicy:
        limits: RiskPolicy = self._get("limits", lambda: self._paper.user_limits(self._user))
        return limits

    def orders(self) -> list[dict[str, Any]]:
        return list(self._get("orders", lambda: self._paper.reports.orders(self._user, limit=1_000)))

    def fills(self) -> list[dict[str, Any]]:
        return list(self._get("fills", lambda: self._paper.reports.all_fills(self._user)))

    def analytics(self) -> dict[str, Any]:
        return dict(self._get("analytics", lambda: self._paper.reports.analytics(self._user)))

    def ledger(self) -> list[dict[str, Any]]:
        return list(self._get("ledger", lambda: self._paper.reports.ledger(self._user, limit=1_000)))

    def discrepancies(self) -> dict[str, Any]:
        return dict(self._get("books", lambda: self._paper.reports.check_books(self._user)))

    def rate(self, currency: str) -> float:
        """Units of the account's currency for one unit of ``currency``."""
        own = str(self.portfolio()["currency"])

        def look_up() -> float:
            converter = self._data.platform.market_data.converter(simulated=self._data.simulated)
            return float(converter.rate(currency, own).rate)

        return float(self._data.memo.get(("rate", currency, own), look_up))


class PlatformData:
    def __init__(self, platform: AgentPlatform, caller: Caller, simulated: bool) -> None:
        self.platform, self.caller, self.simulated = platform, caller, simulated
        self.memo = _Memo()
        self.account: AccountData = _PaperAccount(self)

    # Market data ------------------------------------------------------------------------------------------

    def bars(self, symbol: str, timeframe: Timeframe, count: int) -> CandleSeries:
        # Shares are compared over 260 and over 1,000 days: one long download each is quicker than two.
        shares = timeframe is Timeframe.D1 and get_instrument(symbol).category in _SHARES
        wanted = min(MAX_BARS, next((n for n in (_SIZES[1:] if shares else _SIZES) if count <= n), count))
        md, simulated = self.platform.market_data, self.simulated
        series: CandleSeries = self.memo.get(
            ("bars", symbol, timeframe, wanted),
            lambda: md.get_candles(symbol, timeframe, wanted, allow_simulated=simulated, simulated_only=simulated),
        )
        return series.tail(count)

    def quote(self, symbol: str) -> MarketQuote:
        md, simulated = self.platform.market_data, self.simulated
        quote: MarketQuote = self.memo.get(
            ("quote", symbol), lambda: md.get_quote(symbol, allow_simulated=simulated, simulated_only=simulated)
        )
        return quote

    def order_books(self, symbol: str, samples: int) -> list[OrderBookSnapshot]:
        if self.simulated:
            raise NoMarketDataError("There is no simulated order book.")

        def take() -> list[OrderBookSnapshot]:
            books = []
            for i in range(min(5, max(1, samples))):
                if i:
                    time.sleep(0.25)  # two snapshots at the same instant would say nothing about change
                books.append(self.platform.market_data.get_order_book(symbol))
            return books

        return list(self.memo.get(("books", symbol, samples), take))

    def trades(self, symbol: str) -> list[TradePrint]:
        if self.simulated:
            raise NoMarketDataError("There are no simulated trades.")
        return list(self.memo.get(("trades", symbol), lambda: self.platform.market_data.get_trades(symbol, 500)))

    # Orders and research ----------------------------------------------------------------------------------

    def preview_order(self, order: Mapping[str, Any]) -> dict[str, Any]:
        fields = dict(order)
        for name in ("side", "order_type"):
            if name in fields:
                fields[name] = str(fields[name]).upper()
        try:
            request = DemoOrderRequest(**fields, idempotency_key=f"preview-{uuid.uuid4().hex}")
        except ValidationError as exc:
            first = exc.errors()[0]
            place = str(first["loc"][0]).replace("_", " ") if first["loc"] else "order"
            raise InvalidRequestError(f"This is not a valid order. {place.capitalize()}: {first['msg']}.") from exc
        self.account.portfolio()  # makes sure the account exists
        return self.platform.paper.preview_order(self.caller.user_id, request)

    def experiments(self) -> list[dict[str, Any]]:
        lab = self.platform.lab
        return list(self.memo.get("experiments", lambda: lab.experiments(self.caller.user_id, limit=200)))

    def experiment(self, run_id: str) -> dict[str, Any]:
        lab = self.platform.lab
        return dict(self.memo.get(("experiment", run_id), lambda: lab.experiment(self.caller.user_id, run_id)))

    def repeat_experiment(self, run_id: str) -> dict[str, Any]:
        lab = self.platform.lab
        return dict(self.memo.get(("repeat", run_id), lambda: lab.repeat(self.caller.user_id, run_id)))

    def forecasts(self) -> list[dict[str, Any]]:
        book = self.platform.forecasts
        return list(self.memo.get("forecasts", lambda: book.rows(self.caller.user_id)))

    def news(self, symbol: str) -> dict[str, Any]:
        book = self.platform.news
        item = get_instrument(symbol)
        return dict(self.memo.get(("news", item.symbol), lambda: book.for_instrument(self.caller.user_id, item)))

    # The application ----------------------------------------------------------------------------------------

    def system(self, part: str) -> Any:
        makers: dict[str, Callable[[], Any]] = {
            "health": self.platform.health,
            "providers": self.platform.market_data.provider_status,
            "jobs": self.platform.leases.status,
            "metrics": _metrics,
            "settings": lambda: settings_view(self.platform.settings),
            "live": self._live,
            "broker": lambda: broker_view(self.platform.settings),
            "ai": self.platform.ai_status,
            "audit": self._audit,
            "audit_events": self._audit_events,
            "notifications": self._notifications,
            "rules": self._rules,
            "keys": lambda: self.platform.accounts.keys(self.caller.user_id),
            "user": lambda: {"role": self.caller.role, "scopes": sorted(self.caller.scopes)},
            "agent_runs": self._agent_runs,
            "resources": lambda: resources(self.platform.settings),
        }
        if part not in makers:
            raise InvalidRequestError(f"There is no system part called '{part[:40]}'.")
        return self.memo.get(("system", part), makers[part])

    def _live(self) -> dict[str, Any]:
        audit = self.platform.last_audit()
        books = self.account.discrepancies()
        check = self.platform.live_boundary.evaluate_readiness(
            audit_chain_valid=bool(audit and audit.valid),
            emergency_stop_active=bool(self.account.portfolio()["emergency_stop"]),
            reconciled=bool(books["reconciled"]),
        )
        return readiness_summary(check, self.platform.live_boundary.broker_connection_procedure)

    def _audit(self) -> dict[str, Any]:
        audit = self.platform.last_audit()
        if audit is None:
            return {"valid": None, "checked_at": None, "detail": None}
        return {"valid": audit.valid, "checked_at": audit.verified_at.isoformat(), "detail": audit.detail}

    def _audit_events(self) -> list[dict[str, Any]]:
        query = (
            select(AuditLogRecord.event_type, AuditLogRecord.created_at)
            .where(AuditLogRecord.actor_id == self.caller.user_id)
            .order_by(AuditLogRecord.id.desc())
            .limit(500)
        )
        with self.platform.db.read_session() as db:
            return [{"event_type": e, "created_at": at.isoformat()} for e, at in db.execute(query).all()]

    def _notifications(self) -> list[dict[str, Any]]:
        return [
            {
                "severity": n.severity, "category": n.category, "title": n.title, "is_read": n.is_read,
                "created_at": n.created_at.isoformat() if n.created_at else None,
            }
            for n in self.platform.notifications.recent(self.caller.user_id, limit=200)
        ]  # fmt: skip

    def _rules(self) -> list[dict[str, Any]]:
        return [
            {
                "instrument": r.instrument, "condition_type": r.condition_type, "is_active": r.is_active,
                "triggered": r.triggered, "last_error": r.last_error,
            }
            for r in self.platform.monitoring.list_rules(self.caller.user_id)
        ]  # fmt: skip

    def _agent_runs(self) -> list[dict[str, Any]]:
        query = (
            select(AgentRunRecord.agent_id, AgentRunRecord.status, AgentRunRecord.duration_ms)
            .where(AgentRunRecord.user_id == self.caller.user_id)
            .order_by(AgentRunRecord.created_at.desc())
            .limit(500)
        )
        with self.platform.db.read_session() as db:
            return [{"agent_id": a, "status": s, "duration_ms": d} for a, s, d in db.execute(query).all()]


def _metrics() -> dict[str, float]:
    statuses = METRICS.counter_by("http_requests_total", "status")
    return {
        "http_requests": sum(statuses.values()),
        "http_server_errors": sum(v for k, v in statuses.items() if k.startswith("5")),
        "market_data_successes": METRICS.counter_total("market_data_success_total"),
        "market_data_failures": METRICS.counter_total("market_data_failures_total"),
        "job_runs": METRICS.counter_total("job_runs_total"),
        "rate_limited": METRICS.counter_total("http_rate_limited_total"),
        "ai_calls": METRICS.counter_total("ai_calls_total"),
    }


def settings_view(settings: Settings) -> dict[str, Any]:
    """Facts about the configuration that are safe to show. No secret, key, or token is ever included."""
    env = environment()
    keys = {
        "anthropic": settings.anthropic_api_key, "openai": settings.openai_api_key,
        "gemini": settings.gemini_api_key,
    }  # fmt: skip
    return {
        "env": settings.env,
        "jurisdiction": settings.jurisdiction,
        "account_currency": settings.paper_account_currency,
        "secret_key_from_environment": bool(env.get("JARVIS_SECRET_KEY", "").strip()),
        "encryption_key_from_environment": bool(env.get("JARVIS_ENCRYPTION_KEY_B64", "").strip()),
        "cors_origins": list(settings.cors_origins),
        "live_trading_enabled": bool(settings.live_trading_enabled),
        "registration_open": settings.registration_open,
        "worker_enabled": settings.worker_enabled,
        "database_is_sqlite": settings.database_url.startswith("sqlite"),
        "ai_keys": sorted(name for name, value in keys.items() if value),
        "private_data_use": settings.upstox_private_use,
    }


def broker_view(settings: Settings) -> dict[str, Any]:
    if settings.broker_provider == "paper_simulator":
        return {
            "provider": "paper_simulator", "status": "paper_only",
            "detail": "Only the built-in paper account is used.",
        }  # fmt: skip
    configured = bool(settings.broker_api_key and settings.broker_account_id)
    return {
        "provider": settings.broker_provider,
        "status": "configured_not_tested" if configured else "not_configured",
        "detail": "A practice account only. No order from this application reaches a real market.",
    }


def resources(settings: Settings) -> dict[str, Any]:
    total = available = None
    try:
        fields = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        total = int(fields["MemTotal"].split()[0]) * 1024
        available = int(fields["MemAvailable"].split()[0]) * 1024
    except (OSError, KeyError, ValueError):
        log.debug("memory_figures_unavailable")
    folder = settings.storage_dir if settings.storage_dir.exists() else Path(".")
    disk = shutil.disk_usage(folder)
    size = None
    if settings.database_url.startswith("sqlite:///"):
        database = Path(make_url(settings.database_url).database or "")
        size = database.stat().st_size if database.exists() else None
    return {
        "cpu_count": os.cpu_count() or 1,
        "load_1m": os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
        "memory_total_bytes": total,
        "memory_available_bytes": available,
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "database_bytes": size,
        "threads": threading.active_count(),
    }
