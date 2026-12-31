"""Data for agent tests: every price, order, and setting is chosen by the test."""

from __future__ import annotations

import threading
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np

import services.agents.registry  # noqa: F401 - registers every agent
from core.contracts.market import CandleSeries, OrderBookSnapshot, TradePrint, series_from_arrays
from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass, Timeframe
from core.exceptions import NoMarketDataError
from services.agents.framework import AGENTS, AgentContext, AgentOutput, AgentRequest, clean, parse_params
from services.markets.instruments import get_instrument
from services.risk.analytics import Holding
from services.risk.policy import RiskPolicy

NOW = datetime(2026, 6, 10, 5, 30, tzinfo=UTC)


def prices(
    symbol: str,
    closes: Sequence[float] | np.ndarray,
    *,
    timeframe: Timeframe = Timeframe.D1,
    wick: float = 0.002,
    volumes: Sequence[float] | np.ndarray | None = None,
    data_class: DataClass = DataClass.END_OF_DAY,
    highs: Sequence[float] | np.ndarray | None = None,
    lows: Sequence[float] | np.ndarray | None = None,
    opens: Sequence[float] | np.ndarray | None = None,
) -> CandleSeries:
    """Bars that end just before NOW, each opening at the previous close unless told otherwise."""
    c = np.asarray(closes, dtype=float)
    o = np.asarray(opens, dtype=float) if opens is not None else np.concatenate([[c[0]], c[:-1]])
    h = np.asarray(highs, dtype=float) if highs is not None else np.maximum(o, c) * (1 + wick)
    low = np.asarray(lows, dtype=float) if lows is not None else np.minimum(o, c) * (1 - wick)
    v = np.asarray(volumes, dtype=float) if volumes is not None else np.full(len(c), 1e6)
    start = (NOW - timeframe.delta * (len(c) + 1)).replace(hour=0, minute=0)
    if timeframe.is_intraday:
        start = NOW - timeframe.delta * (len(c) + 1)
    return series_from_arrays(
        symbol, timeframe, o, h, low, c, v, start=start, source="test source", data_class=data_class
    )


def walk(
    symbol: str, count: int = 600, *, drift: float = 0.0, volatility: float = 0.012, **options: Any
) -> CandleSeries:
    """A random walk that is always the same for the same symbol."""
    rng = np.random.default_rng(zlib.crc32(f"{symbol}{count}".encode()))
    closes = 100.0 * np.exp(np.cumsum(rng.normal(drift, volatility, count)))
    volumes = rng.lognormal(13.0, 0.4, count)
    return prices(symbol, closes, volumes=volumes, wick=volatility / 3, **options)


@dataclass
class FakeAccount:
    portfolio_data: dict[str, Any] = field(default_factory=dict)
    holdings_data: list[Holding] = field(default_factory=list)
    policy: RiskPolicy = field(default_factory=RiskPolicy)
    order_rows: list[dict[str, Any]] = field(default_factory=list)
    fill_rows: list[dict[str, Any]] = field(default_factory=list)
    analytics_data: dict[str, Any] = field(default_factory=dict)
    ledger_rows: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    rates: dict[str, float] = field(default_factory=dict)

    def rate(self, currency: str) -> float:
        """Account currency for one unit of ``currency``. The test account is in rupees."""
        return 1.0 if currency == "INR" else self.rates.get(currency, 90.0)

    def portfolio(self) -> dict[str, Any]:
        base = {
            "currency": "INR", "equity": 1_000_000.0, "starting_balance": 1_000_000.0, "peak_equity": 1_000_000.0,
            "day_start_equity": 1_000_000.0, "balance": 1_000_000.0, "emergency_stop": False, "drawdown_pct": 0.0,
            "daily_pnl": 0.0, "open_positions_count": 0, "pending_orders_count": 0, "gross_exposure": 0.0,
            "gross_exposure_multiple": 0.0, "open_risk": 0.0, "positions": [], "pending_orders": [],
            "data_classes": ["end_of_day"], "reconciled": True, "discrepancies": [], "unpriced_symbols": [],
            "stale_symbols": [], "total_realized_pnl": 0.0, "closed_trades_count": 0,
        }  # fmt: skip
        return {**base, **self.portfolio_data}

    def holdings(self) -> list[Holding]:
        return self.holdings_data

    def limits(self) -> RiskPolicy:
        return self.policy

    def orders(self) -> list[dict[str, Any]]:
        return self.order_rows

    def fills(self) -> list[dict[str, Any]]:
        return self.fill_rows

    def analytics(self) -> dict[str, Any]:
        return self.analytics_data

    def ledger(self) -> list[dict[str, Any]]:
        return self.ledger_rows

    def discrepancies(self) -> dict[str, Any]:
        return {"reconciled": not self.problems, "discrepancies": self.problems, "orders_checked": len(self.order_rows)}


class FakeData:
    """Answers from what the test put in. With ``fill`` it makes a random walk for any other symbol."""

    def __init__(self, *series: CandleSeries, fill: bool = False) -> None:
        self.series = {(s.symbol, s.timeframe): s for s in series}
        self.fill = fill
        self.account = FakeAccount()
        self.quotes: dict[str, MarketQuote] = {}
        self.books: dict[str, list[OrderBookSnapshot]] = {}
        self.prints: dict[str, list[TradePrint]] = {}
        self.preview: dict[str, Any] | Exception = {}
        self.previewed: list[dict[str, Any]] = []
        self.experiment_rows: list[dict[str, Any]] = []
        self.repeated: dict[str, Any] = {}
        self.forecast_rows: list[dict[str, Any]] = []
        self.parts: dict[str, Any] = {}
        self.news_summary: dict[str, Any] = {"news": [], "events": [], "score": None, "high_impact_soon": False}

    def add(self, *series: CandleSeries) -> FakeData:
        self.series.update({(s.symbol, s.timeframe): s for s in series})
        return self

    def set_quote(self, symbol: str, bid: float, ask: float, **changes: Any) -> FakeData:
        item = get_instrument(symbol)
        fields: dict[str, Any] = {
            "instrument": symbol, "market": item.market, "bid": bid, "ask": ask, "spread": ask - bid, "timestamp": NOW,
            "provider": "test source", "data_class": DataClass.LIVE, "last": (bid + ask) / 2,
            "currency": item.quote_currency, "retrieved_at": NOW, "session_open": True, "is_verified_external": True,
            **changes,
        }  # fmt: skip
        self.quotes[symbol] = MarketQuote(**fields)
        return self

    def news(self, symbol: str) -> dict[str, Any]:
        return self.news_summary

    def bars(self, symbol: str, timeframe: Timeframe, count: int) -> CandleSeries:
        found = self.series.get((symbol, timeframe))
        if found is None and self.fill:
            found = self.series[(symbol, timeframe)] = walk(symbol, max(count, 700), timeframe=timeframe)
        if found is None:
            raise NoMarketDataError(f"The test has no {timeframe.value} prices for {symbol}.")
        return found.tail(count)

    def quote(self, symbol: str) -> MarketQuote:
        if symbol not in self.quotes:
            raise NoMarketDataError(f"The test has no quote for {symbol}.")
        return self.quotes[symbol]

    def order_books(self, symbol: str, samples: int) -> list[OrderBookSnapshot]:
        if symbol not in self.books:
            raise NoMarketDataError(f"No connected source has an order book for {symbol}.")
        return self.books[symbol][-samples:]

    def trades(self, symbol: str) -> list[TradePrint]:
        if symbol not in self.prints:
            raise NoMarketDataError(f"No connected source has trades for {symbol}.")
        return self.prints[symbol]

    def preview_order(self, order: Mapping[str, Any]) -> dict[str, Any]:
        self.previewed.append(dict(order))
        if isinstance(self.preview, Exception):
            raise self.preview
        return self.preview

    def experiments(self) -> list[dict[str, Any]]:
        return self.experiment_rows

    def experiment(self, run_id: str) -> dict[str, Any]:
        return next(e for e in self.experiment_rows if e["run_id"] == run_id)

    def repeat_experiment(self, run_id: str) -> dict[str, Any]:
        return self.repeated

    def forecasts(self) -> list[dict[str, Any]]:
        return self.forecast_rows

    def system(self, part: str) -> Any:
        return self.parts[part]


def run(
    agent_id: str, data: FakeData, instrument: str | None = "RELIANCE.NS", *, timeframe: Timeframe = Timeframe.D1,
    bars: int = 600, now: datetime = NOW, **params: Any,
) -> AgentOutput:  # fmt: skip
    """Run one agent directly. Errors reach the test instead of becoming a status."""
    spec = AGENTS[agent_id]
    request = AgentRequest("user_1", instrument, timeframe, bars)
    context = AgentContext(spec, request, data, now, threading.Event())
    output = spec.run(context, parse_params(spec, params))
    assert set(output.data) == set(spec.outputs), "the agent must return exactly what its description promises"
    output.data = clean(output.data)
    output.warnings += context.warnings
    if output.stance is not None:
        assert -1 <= output.stance <= 1 and output.confidence is not None and 0 <= output.confidence <= 1
    return output


def populate(data: FakeData) -> FakeData:
    """Open positions, orders, fills, ledger entries, saved tests, and system facts for the agents that read them."""
    at = (NOW - timedelta(hours=2)).isoformat()
    account = data.account
    account.holdings_data = [
        Holding("RELIANCE.NS", 200_000.0, "stocks", "INR", "RELIANCE", "Energy", 1_600.0),
        Holding("TCS.NS", 100_000.0, "stocks", "INR", "TCS", "Technology", 30.0),
        Holding("INFY.NS", -50_000.0, "stocks", "INR", "INFY", "Technology", -40.0),
    ]
    account.portfolio_data = {
        "open_positions_count": 3, "open_risk": 6_000.0, "daily_pnl": -4_000.0, "drawdown_pct": 1.96,
        "peak_equity": 1_020_000.0, "balance": 999_000.0,
    }  # fmt: skip
    account.order_rows = [
        {"order_id": "o1", "instrument": "RELIANCE.NS", "side": "BUY", "status": "FILLED", "quantity_lots": 10,
         "initial_quantity": 10, "created_at": at, "rejection_reason": None, "order_type": "MARKET",
         "requested_price": 100.0},
        {"order_id": "o2", "instrument": "RELIANCE.NS", "side": "BUY", "status": "FILLED", "quantity_lots": 10,
         "initial_quantity": 10, "created_at": (NOW - timedelta(hours=2) + timedelta(seconds=40)).isoformat(),
         "rejection_reason": None, "order_type": "MARKET", "requested_price": 100.0},
    ]  # fmt: skip
    account.fill_rows = [
        {"fill_id": "f1", "kind": "open", "commission": 1.0, "fx_rate": 1.0,
         "order_id": "o1", "instrument": "RELIANCE.NS", "side": "BUY", "quantity": 10,
         "reference_price": 100.0, "fill_price": 100.05, "created_at": at},
        {"fill_id": "f2", "kind": "open", "commission": 1.0, "fx_rate": 1.0,
         "order_id": "o2", "instrument": "RELIANCE.NS", "side": "BUY", "quantity": 10,
         "reference_price": 100.0, "fill_price": 100.04, "created_at": at},
    ]  # fmt: skip
    account.ledger_rows = [
        {"kind": "commission", "amount": -1_000.0, "balance_after": 999_000.0, "epoch": 0, "created_at": at},
        {"kind": "opening_balance", "amount": 1_000_000.0, "balance_after": 1_000_000.0, "epoch": 0, "created_at": at},
    ]  # fmt: skip
    data.preview = {
        "decision": {
            "approved": False, "reasons": ["The order is larger than the limit."],
            "checks": [{"control": "order_value", "passed": False, "detail": "Too large.", "value": 1.0, "limit": 0.5}],
        },
        "estimated_fill_price": 100.05, "estimated_cost_in_account": 12.0,
    }  # fmt: skip
    data.parts = {
        "settings": {
            "env": "development", "jurisdiction": "IN", "secret_key_from_environment": True,
            "encryption_key_from_environment": True, "cors_origins": [], "live_trading_enabled": False,
            "registration_open": True,
            "worker_enabled": True, "database_is_sqlite": True, "ai_keys": [], "private_data_use": False,
        },
        "live": {"ready": False, "live_trading_enabled": False,
                 "gates": [{"id": "real_account", "passed": False, "detail": "No real account is connected."},
                           {"id": "audit_chain", "passed": True, "detail": "Met."}]},
        "broker": {"accounts": [], "status": "paper_only", "detail": "Only the built-in paper account is used."},
        "providers": [{"id": "upstox", "title": "Upstox", "status": "connected", "detail": None}],
        "health": {"status": "ok", "database": "ok", "audit_chain_valid": True, "worker": "running",
                   "version": "5.0.0"},
        "jobs": [{"name": "protective_orders", "last_status": "ok", "last_detail": "", "failures": 0, "runs": 5}],
        "metrics": {"http_requests": 100.0, "http_server_errors": 0.0},
        "ai": {"mode": "rules", "providers": [], "spent_today_usd": 0.0},
        "audit": {"valid": True, "checked_at": at},
        "audit_events": [{"event_type": "USER_LOGIN_FAILED", "created_at": at}],
        "notifications": [{"severity": "info", "category": "order", "is_read": False, "title": "Filled"}],
        "rules": [{"instrument": "TCS.NS", "condition_type": "price_above", "is_active": True, "last_error": None}],
        "keys": [{"name": "bot", "scopes": "read,analyze", "revoked": False, "expires_at": None}],
        "user": {"role": "trader", "scopes": ["analyze", "demo", "manage", "read"]},
        "agent_runs": [{"agent_id": "trend", "status": "ok", "duration_ms": 12.0}],
        "resources": {"cpu_count": 4, "load_1m": 0.5, "memory_total_bytes": 16e9, "memory_available_bytes": 12e9,
                      "disk_total_bytes": 100e9, "disk_free_bytes": 50e9, "database_bytes": 2e6, "threads": 9},
    }  # fmt: skip
    return data


def ramp(symbol: str, count: int = 300, rate: float = 0.003, *, start: float = 100.0, **options: Any) -> CandleSeries:
    """A straight climb (or fall) of the same share of the price on every bar."""
    return prices(symbol, start * (1 + rate) ** np.arange(count), **options)


def path(symbol: str, returns: Sequence[float] | np.ndarray, *, start: float = 100.0, **options: Any) -> CandleSeries:
    """Prices built from the chosen log returns."""
    return prices(symbol, start * np.exp(np.cumsum(np.asarray(returns, dtype=float))), **options)
