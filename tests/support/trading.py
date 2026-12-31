"""A small paper-trading desk whose prices and clock the test controls."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts.market import Timeframe
from core.contracts.schemas import DemoOrderRequest, OrderSide, OrderType
from core.contracts.vocabulary import DataClass
from infrastructure.database.session import DatabaseManager
from services.execution.paper import PaperTradingEngine
from services.market_data.providers.base import RawBars
from services.market_data.service import MarketDataService
from services.risk.authority import IndependentRiskAuthority
from services.risk.policy import RiskPolicy
from tests.support.database import add_user, memory_database
from tests.support.market import NSE_OPEN, Clock, ScriptedProvider

USER = "user_1"


@dataclass
class Desk:
    clock: Clock
    provider: ScriptedProvider
    market: MarketDataService
    db: DatabaseManager
    authority: IndependentRiskAuthority
    engine: PaperTradingEngine
    counter: int = field(default=0)

    def price(self, symbol: str, bid: float, ask: float | None = None) -> None:
        """Set the current price and drop anything cached."""
        self.provider.set_price(symbol, bid, ask)
        self.market.clear_cache()

    def history(self, symbol: str, close: float, *, days: int = 60, swing: float = 0.01, volume: float = 1e6) -> None:
        """Daily closes that alternate around ``close`` and end on it."""
        closes = [close * (1 + swing * (0.5 if i % 2 else -0.5)) for i in range(days - 1)] + [close]
        self.provider.set_closes(symbol, Timeframe.D1, closes, volume=volume)

    def bar(
        self,
        symbol: str,
        start: datetime,
        o: float,
        h: float,
        low: float,
        c: float,
        *,
        timeframe: Timeframe = Timeframe.M1,
        volume: float = 1000.0,
    ) -> None:
        """Add one completed bar."""
        self.provider.series.setdefault((symbol, timeframe), RawBars()).add(start, o, h, low, c, volume)
        self.market.clear_cache()

    def flat_bars(self, symbol: str, start: datetime, end: datetime, price: float) -> None:
        """One-minute bars at one price, so that nothing happens in between."""
        at = start
        while at < end:
            self.bar(symbol, at, price, price, price, price)
            at += timedelta(minutes=1)

    def order(self, symbol: str, quantity: float, stop: float | None, **extra: Any) -> DemoOrderRequest:
        self.counter += 1
        fields: dict[str, Any] = {
            "instrument": symbol,
            "side": OrderSide.BUY,
            "quantity_lots": quantity,
            "stop_loss": stop,
            "order_type": OrderType.MARKET,
            "idempotency_key": f"key-{self.counter:06d}",
        }
        fields.update(extra)
        return DemoOrderRequest(**fields)

    def buy(self, symbol: str, quantity: float, stop: float | None, **extra: Any) -> dict[str, Any]:
        return self.engine.submit_order(USER, self.order(symbol, quantity, stop, **extra)).order

    def sell(self, symbol: str, quantity: float, stop: float | None, **extra: Any) -> dict[str, Any]:
        return self.engine.submit_order(USER, self.order(symbol, quantity, stop, side=OrderSide.SELL, **extra)).order

    def portfolio(self) -> dict[str, Any]:
        return self.engine.reports.portfolio(USER)


def make_desk(
    *,
    now: datetime = NSE_OPEN,
    policy: RiskPolicy | None = None,
    currency: str = "INR",
    balance: float = 1_000_000.0,
    jurisdiction: str = "IN",
    db: DatabaseManager | None = None,
    data_class: DataClass = DataClass.LIVE,
) -> Desk:
    clock = Clock(now)
    provider = ScriptedProvider(clock, data_class=data_class)
    database = db or memory_database()
    add_user(database, USER)
    market = MarketDataService([provider], stale_after_seconds=60, clock=clock, monotonic=clock.monotonic)
    authority = IndependentRiskAuthority(policy, jurisdiction=jurisdiction)
    engine = PaperTradingEngine(database, market, authority, currency=currency, starting_balance=balance, clock=clock)
    return Desk(clock, provider, market, database, authority, engine)


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)
