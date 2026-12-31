"""A pretend Upstox for tests: it keeps orders, positions, and money, and it can be told to misbehave.

It answers in the shapes that Upstox's public documentation shows. It proves that this application behaves correctly
when a broker behaves in a certain way. It proves nothing about the real Upstox.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx

from core.configuration.settings import Settings
from core.contracts.broker import BrokerOrderRequest, Environment
from core.contracts.schemas import OrderSide, OrderType
from infrastructure.database.models import (
    BrokerAccountRecord,
    SecondFactorRecord,
    StrategyTrialRecord,
    StrategyVersionRecord,
)
from services.execution.gateway.assembly import BrokerTrading, assemble
from services.execution.gateway.authorizations import PHRASE, PROOF, LiveBounds
from services.execution.gateway.switches import KillSwitches
from services.research.trials import StrategyTrials
from tests.support.market import NSE_OPEN, Clock
from tests.support.trading import USER, Desk, make_desk

RELIANCE, KEY = "RELIANCE.NS", "NSE_EQ|INE002A01018"
TOKEN = "token-for-tests-only"  # noqa: S105
SECRET = "secret-for-tests-only"  # noqa: S105


@dataclass
class FakeUpstox:
    clock: Clock
    user: str = "4XAB12"
    active: bool = True
    cash: Decimal = Decimal(1_000_000)
    #: Long-term holdings and today's positions: symbol key to (quantity, average price).
    holdings: dict[str, tuple[int, float]] = field(default_factory=dict)
    positions: dict[str, tuple[int, float]] = field(default_factory=dict)
    prices: dict[str, tuple[float, float]] = field(default_factory=dict)
    limits: tuple[float, float] | None = None
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    trades: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str]] = field(default_factory=list)
    #: What happens to new orders: "open", "fill", "part", "reject".
    policy: str = "fill"
    #: Trouble for the next order request: "refused" (never arrives), "lost" (arrives, no answer), "vanished" (does not
    #: arrive, no answer), "error" (server error), "strange" (an answer without a number).
    trouble: str = ""
    #: Trouble for reads: "down" fails them all, "orders" fails the order book only.
    reading: str = ""
    signed_out: bool = False
    quote_age: float = 0.0
    #: Reports for each symbol key, and the dates of the company, in the documented shapes.
    news: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    company_dates: list[dict[str, Any]] = field(default_factory=list)

    # Requests ------------------------------------------------------------------------------------------------

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def sent(self, method: str) -> int:
        """How many order requests of one kind arrived or were attempted."""
        return sum(1 for m, path in self.calls if m == method and path.startswith("/v3/order/"))

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/v2/login/authorization/token":
            return httpx.Response(200, json={"access_token": TOKEN})
        if self.signed_out or request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return _error(401, "UDAPI100050", "Invalid token used to access API")
        if path.startswith("/v3/order/"):
            return self._order_request(request, path)
        if self.reading == "down" or (self.reading == "orders" and path.startswith("/v2/order/")):
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(200, json={"status": "success", "data": self._read(path, dict(request.url.params))})

    def _order_request(self, request: httpx.Request, path: str) -> httpx.Response:
        trouble, self.trouble = self.trouble, ""
        if trouble == "refused":
            raise httpx.ConnectError("no route", request=request)
        if trouble == "vanished":
            raise httpx.ReadTimeout("no answer", request=request)
        if request.method == "DELETE":
            reply = self._cancel(request.url.params["order_id"])
        else:
            body = json.loads(request.content)
            reply = self._place(body) if request.method == "POST" else self._modify(body)
        if trouble == "lost":
            raise httpx.ReadTimeout("no answer", request=request)
        if trouble == "error":
            return httpx.Response(502, text="<html>bad gateway</html>")
        if trouble == "strange":
            return httpx.Response(200, json={"status": "success", "data": {}})
        return reply

    # State ---------------------------------------------------------------------------------------------------

    def _place(self, body: dict[str, Any]) -> httpx.Response:
        if self.policy == "refuse":
            return _error(400, "UDAPI100011", "Insufficient funds")
        number = f"2606100{len(self.orders) + 1:05d}"
        self.orders[number] = {**body, "order_id": number, "status": "open", "filled_quantity": 0, "average_price": 0,
                               "status_message": "", "exchange_order_id": f"13{number}"}  # fmt: skip
        if self.policy == "reject":
            self.orders[number] |= {"status": "rejected", "status_message": "RMS: margin exceeds"}
        elif self.policy == "fill":
            self.fill(number)
        elif self.policy == "part":
            self.fill(number, max(1, body["quantity"] // 2))
        return httpx.Response(200, json={"status": "success", "data": {"order_ids": [number]}})

    def fill(self, number: str, quantity: int | None = None, price: float | None = None) -> None:
        """Let an order trade, completely or in part."""
        order = self.orders[number]
        rest = order["quantity"] - order["filled_quantity"]
        amount = rest if quantity is None else min(rest, quantity)
        bid, ask = self.prices[order["instrument_token"]]
        buying = order["transaction_type"] == "BUY"
        at = price if price is not None else (ask if buying else bid)
        before = order["filled_quantity"]
        order["average_price"] = (order["average_price"] * before + at * amount) / (before + amount)
        order["filled_quantity"] = before + amount
        order["status"] = "complete" if order["filled_quantity"] == order["quantity"] else "open"
        self.trades.append({"trade_id": f"T{len(self.trades) + 1}", "order_id": number, "quantity": amount,
                            "average_price": at, "exchange_timestamp": "10-Jun-2026 11:00:05"})  # fmt: skip
        self.move(order["instrument_token"], amount if buying else -amount, at)

    def move(self, key: str, quantity: int, price: float) -> None:
        held, average = self.positions.get(key, (0, 0.0))
        total = held + quantity
        self.positions[key] = (total, price if held == 0 or total * held <= 0 else average)
        self.cash -= Decimal(repr(round(quantity * price, 2)))

    def _modify(self, body: dict[str, Any]) -> httpx.Response:
        order = self.orders.get(body["order_id"])
        if order is None or order["status"] != "open":
            return _error(400, "UDAPI100041", "Order cannot be modified")
        order |= {"quantity": body["quantity"], "price": body["price"], "trigger_price": body["trigger_price"]}
        return httpx.Response(200, json={"status": "success", "data": {"order_id": body["order_id"]}})

    def _cancel(self, number: str) -> httpx.Response:
        order = self.orders.get(number)
        if order is None or order["status"] not in ("open", "cancel pending"):
            return _error(400, "UDAPI100040", "Order cannot be cancelled")
        order["status"] = "cancelled"
        return httpx.Response(200, json={"status": "success", "data": {"order_id": number}})

    # Reads ---------------------------------------------------------------------------------------------------

    def _read(self, path: str, query: dict[str, str]) -> Any:
        if path == "/v2/user/profile":
            return {"user_id": self.user, "is_active": self.active, "exchanges": ["NSE", "BSE"], "products": ["D", "I"],
                    "order_types": ["LIMIT", "SL"]}  # fmt: skip
        if path == "/v3/user/get-funds-and-margin":
            total = float(self.cash)
            used = {"total": 0, "delivery_margin": {"total": 0}}
            return {
                "available_to_trade": {"total": total}, "cash_available_to_trade": {"total": total, "margin_used": used}
            }  # fmt: skip
        if path == "/v2/portfolio/long-term-holdings":
            return [self._row(key, *row) for key, row in self.holdings.items()]
        if path == "/v2/portfolio/short-term-positions":
            return [self._row(key, *row) | {"product": "D"} for key, row in self.positions.items()]
        if path == "/v2/market-quote/quotes":
            return self._quote(query["instrument_key"])
        if path == "/v2/order/details":
            return self._shown(self.orders[query["order_id"]])
        if path == "/v2/order/retrieve-all":
            return [self._shown(order) for order in self.orders.values()]
        if path == "/v2/order/trades":
            return [t for t in self.trades if t["order_id"] == query["order_id"]]
        if path == "/v2/charges/margin":
            return {"final_margin": 1234.5}
        if path == "/v2/charges/brokerage":
            return {"charges": {"total": 21.4}}
        if path == "/v2/news":
            key = query["instrument_keys"]
            return {key: self.news.get(key, [])}
        if path.startswith("/v2/fundamentals/"):
            return self.company_dates
        raise AssertionError(f"The pretend broker does not know {path}.")

    def _row(self, key: str, quantity: int, average: float) -> dict[str, Any]:
        bid, ask = self.prices.get(key, (average, average))
        last = (bid + ask) / 2
        name = {KEY: "RELIANCE"}.get(key, key.rsplit("|", 1)[-1])
        return {"instrument_token": key, "trading_symbol": name, "quantity": quantity, "average_price": average,
                "last_price": last, "close_price": last, "pnl": (last - average) * quantity}  # fmt: skip

    def _quote(self, key: str) -> dict[str, Any]:
        if key not in self.prices:
            return {}
        bid, ask = self.prices[key]
        at = self.clock.now - timedelta(seconds=self.quote_age)
        row: dict[str, Any] = {
            "instrument_token": key, "last_price": (bid + ask) / 2, "timestamp": at.isoformat(),
            "depth": {"buy": [{"price": bid, "quantity": 100}], "sell": [{"price": ask, "quantity": 100}]},
        }  # fmt: skip
        if self.limits is not None:
            row |= {"lower_circuit_limit": self.limits[0], "upper_circuit_limit": self.limits[1]}
        return {"NSE_EQ:RELIANCE": row}

    @staticmethod
    def _shown(order: dict[str, Any]) -> dict[str, Any]:
        name = "RELIANCE" if order["instrument_token"] == KEY else "OTHER"
        return {**order, "trading_symbol": name}


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"status": "error", "errors": [{"error_code": code, "message": message}]})


@dataclass
class BrokerDesk:
    """The complete order gateway on a pretend broker, with a clock and prices that the test sets."""

    desk: Desk
    broker: FakeUpstox
    settings: Settings
    trading: BrokerTrading
    account_id: str = ""
    counter: int = 0

    @property
    def gateway(self) -> Any:
        return self.trading.gateway

    @property
    def sync(self) -> Any:
        return self.trading.sync

    def account(self) -> BrokerAccountRecord:
        return self.trading.accounts.get(USER, self.account_id)

    def price(self, bid: float, ask: float | None = None, *, broker: tuple[float, float] | None = None) -> None:
        """Set the price in the application's own source and, unless told otherwise, at the broker."""
        ask = bid if ask is None else ask
        self.desk.price(RELIANCE, bid, ask)
        self.broker.prices[KEY] = broker or (bid, ask)

    def order(self, quantity: float = 10, stop: float | None = 980.0, **extra: Any) -> BrokerOrderRequest:
        self.counter += 1
        fields: dict[str, Any] = {
            "instrument": RELIANCE, "side": OrderSide.BUY, "quantity_lots": quantity, "stop_loss": stop,
            "order_type": OrderType.MARKET, "idempotency_key": f"key-{self.counter:06d}", "account_id": self.account_id,
        }  # fmt: skip
        return BrokerOrderRequest(**{**fields, **extra})

    def sell(self, quantity: float, **extra: Any) -> BrokerOrderRequest:
        return self.order(quantity, None, side=OrderSide.SELL, **extra)

    def prepare(self, quantity: float = 10, stop: float | None = 980.0, **extra: Any) -> dict[str, Any]:
        found: dict[str, Any] = self.gateway.prepare(USER, self.order(quantity, stop, **extra))
        return found

    def confirm(self, prepared: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = self.gateway.confirm(USER, prepared["id"], prepared["digest"])
        return found

    def buy(self, quantity: float = 10, stop: float | None = 980.0, **extra: Any) -> dict[str, Any]:
        return self.confirm(self.prepare(quantity, stop, **extra))

    def authorize(self, **changes: Any) -> Any:
        bounds: dict[str, Any] = {
            "max_order_value": Decimal(20_000), "max_day_value": Decimal(50_000), "max_orders": 5,
            "max_quantity": Decimal(20), "symbols": (RELIANCE,),
        }  # fmt: skip
        return self.trading.authorizations.grant(
            USER, self.account_id, LiveBounds(**{**bounds, **changes}), PHRASE, PROOF
        )

    def prove(self, name: str, instrument: str = RELIANCE, **changes: Any) -> None:
        """A saved strategy that passed its paper trial on this share a moment ago."""
        now, key = self.desk.clock(), f"stv_{name}"
        with self.desk.db.session() as db:
            db.add(
                StrategyVersionRecord(
                    id=key, user_id=USER, name=name, version=1, template_id="ema_crossover", params_json={},
                    fingerprint="f", stage="ready", created_at=now,
                )
            )  # fmt: skip
            db.flush()
            fields: dict[str, Any] = {
                "id": f"trl_{name}", "user_id": USER, "version_id": key, "experiment_id": "exp_1",
                "instrument": instrument, "timeframe": "D1", "status": "passed", "code_version": "c", "config_json": {},
                "expected_json": {}, "counts_from_ts": 0, "result_json": {}, "started_at": now, "checked_at": now,
            }  # fmt: skip
            db.add(StrategyTrialRecord(**{**fields, **changes}))

    def wait(self, seconds: float) -> None:
        self.desk.clock.advance(seconds=seconds)
        self.desk.market.clear_cache()

    def restart(self, process_id: str = "second-run", **settings: Any) -> None:
        """What a restart of the program leaves: the same database, and nothing that was only in memory."""
        self.settings = replace(self.settings, **settings)
        self.trading = build(self.desk, self.settings, self.broker, process_id)


def build(desk: Desk, settings: Settings, broker: FakeUpstox, process_id: str = "first-run") -> BrokerTrading:
    return assemble(
        desk.db, settings, desk.clock, desk.market, desk.authority, KillSwitches(desk.db, desk.clock),
        desk.engine.user_limits, StrategyTrials(desk.db, desk.market, desk.clock).ready, client=broker.client(),
        process_id=process_id,
    )  # fmt: skip


def make_broker_desk(*, live: bool = True, authorize: bool = True, connect: bool = True, **settings: Any) -> BrokerDesk:
    """A connected, compared, and (for a live account) authorized Upstox account, at 11:00 in Mumbai."""
    desk = make_desk(now=NSE_OPEN, currency="INR", balance=1_000_000.0, jurisdiction="IN")
    with desk.db.session() as db:
        # The owner has an authenticator app. Its codes are tested with the accounts, not here.
        db.add(SecondFactorRecord(user_id=USER, secret_blob=b"sealed", confirmed_at=NSE_OPEN))
    options = Settings(env="test", **{"live_trading_enabled": True, **settings})
    broker = FakeUpstox(desk.clock)
    made = BrokerDesk(desk, broker, options, build(desk, options, broker))
    desk.history(RELIANCE, 1000.0)
    made.price(999.9, 1000.1)
    if connect:
        accounts = made.trading.accounts
        environment = Environment.LIVE if live else Environment.PRACTICE
        row = accounts.connect(USER, "upstox", environment, {"api_key": "app-key", "api_secret": SECRET})
        address = accounts.begin_sign_in(USER, row.id, "http://127.0.0.1:8000/brokers/callback")
        state = httpx.URL(address).params["state"]
        accounts.finish_sign_in(USER, state, {"code": "one-time-code"})
        made.account_id = row.id
        report = made.sync.sync(made.account())
        assert report.ok and not report.differences, report
        if authorize:
            made.authorize()
    return made
