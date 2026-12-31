"""The contract that every broker adapter has to keep, tested with the documented message shapes in ``shapes.py``."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest

from core.contracts.broker import Capability, Environment, OrderChange, OrderTicket
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import (
    BrokerCannotError,
    BrokerError,
    BrokerNotSentError,
    BrokerRejectedError,
    BrokerSignInError,
    BrokerUncertainError,
    LiveTradingDisabledError,
    PermissionDeniedError,
)
from services.brokers.adapter import BrokerAdapter
from services.brokers.catalog import BROKERS, adapter_entry, broker_info, make_adapter
from services.brokers.permits import PermitOffice
from services.markets.instruments import get_instrument
from tests.brokers.shapes import ALPACA, OANDA, SAMPLES, SECRET, UPSTOX, ZERODHA, Recorder, Sample

NOW = datetime(2026, 6, 10, 5, 30, tzinfo=UTC)
REF = "apexref01"
each = pytest.mark.parametrize("sample", SAMPLES, ids=lambda s: s.id)


class Bench:
    """One adapter with its office and the requests it made."""

    def __init__(self, sample: Sample, **answers: Any) -> None:
        self.sample = sample
        self.now = NOW
        self.office = PermitOffice(lambda: self.now)
        orders = {(m, p): a for m, p, a in (sample.place, sample.modify, sample.cancel)}
        self.recorder = Recorder({**sample.reads, **orders, **answers.get("answers", {})})
        self.adapter: BrokerAdapter = sample.adapter(self.office, self.recorder)

    def ticket(self, **changes: Any) -> OrderTicket:
        item = get_instrument(self.sample.symbol)
        price = Decimal("149.500") if self.sample.symbol == "USDJPY" else Decimal("995.0")
        ticket = OrderTicket(
            REF, item.symbol, self.adapter.symbol_for(item), OrderSide.BUY, Decimal(self.sample.quantity),
            OrderType.LIMIT, price, None, "DAY", "delivery",
        )  # fmt: skip
        return replace(ticket, **changes)

    def change(self, **changes: Any) -> OrderChange:
        t = self.ticket()
        made = OrderChange(
            self.sample.order_number, REF, t.symbol, t.broker_symbol, t.side, t.order_type, t.quantity,
            Decimal("990.0"), None, "DAY", "delivery",
        )  # fmt: skip
        return replace(made, **changes)

    def place(self, ticket: OrderTicket | None = None) -> Any:
        ticket = ticket or self.ticket()
        return self.adapter.place(ticket, self.office.issue("place", "acc_1", "ord_1", ticket))

    def modify(self, change: OrderChange | None = None) -> Any:
        change = change or self.change()
        return self.adapter.modify(change, self.office.issue("modify", "acc_1", "ord_1", change))

    def cancel(self) -> Any:
        number = self.sample.order_number
        return self.adapter.cancel(number, self.office.issue("cancel", "acc_1", "ord_1", number))


# Reading ------------------------------------------------------------------------------------------------------


@each
def test_the_profile_names_the_account_and_says_how_the_system_is_known(sample: Sample) -> None:
    found = Bench(sample).adapter.profile()
    numbers = {"upstox": "4XAB12", "zerodha": "AB1234", "alpaca": "PA3EXAMPLE1", "oanda": "101-001-1234567-001"}
    assert found.account_number == numbers[sample.broker] and found.environment is sample.environment
    assert found.active and found.currency and "accepted" in found.evidence


@each
def test_balances_are_exact_decimals(sample: Sample) -> None:
    found = Bench(sample).adapter.balances()
    expected = {
        "upstox": ("INR", "90000.5", "90000.5", "500"),
        # Pledged shares add 5,000 to what can be used. They are not cash.
        "zerodha": ("INR", "94725.05", "99725.05", "500"),
        "alpaca": ("USD", "90000.5", "90000.5", "0"),
        "oanda": ("USD", "90000.5", "89512.5", "500"),
    }[sample.broker]
    assert (found.currency, found.cash, found.margin_used) == (expected[0], Decimal(expected[1]), Decimal(expected[3]))
    assert found.available == Decimal(expected[2])
    assert all(isinstance(v, Decimal) for v in (found.cash, found.available, found.margin_used))


@each
def test_holdings_name_our_symbols_and_mark_what_is_not_known(sample: Sample) -> None:
    found = {h.symbol: h for h in Bench(sample).adapter.holdings()}
    if sample is OANDA:
        # 10,000 units are a tenth of a lot, and a short position is negative.
        assert found["USDJPY"].quantity == Decimal("-0.1") and found["USDJPY"].is_margin
        return
    ours = found[sample.symbol]
    assert ours.quantity == 7 and ours.recognised and not ours.is_margin
    if sample in (UPSTOX, ZERODHA):
        future = found["NIFTY26JUNFUT"]
        assert future.quantity == -75 and not future.recognised and future.is_margin
        assert "TCS.NS" not in found, "a position of zero is not a holding"


@pytest.mark.parametrize("sample", [UPSTOX, ALPACA, OANDA], ids=lambda s: s.id)
def test_a_quote_has_both_sides_and_the_brokers_time(sample: Sample) -> None:
    found = Bench(sample).adapter.quote(get_instrument(sample.symbol))
    assert found.bid < found.last <= found.ask and found.time.tzinfo is UTC
    assert found.time.replace(microsecond=0, second=0).minute in (0, 30)
    if sample is UPSTOX:
        assert (found.lower_limit, found.upper_limit) == (Decimal(900), Decimal(1100))


@pytest.mark.parametrize("sample", [UPSTOX, ALPACA, OANDA], ids=lambda s: s.id)
def test_a_quote_without_a_price_is_an_error_and_never_a_zero(sample: Sample) -> None:
    empty: dict[str, Any] = {
        "upstox": {"status": "success", "data": {}},
        "alpaca": {"symbol": "AAPL", "quote": {"t": "2026-06-10T15:00:05Z", "ap": 0, "bp": 0}},
        "oanda": {"prices": [{"instrument": "USD_JPY", "tradeable": False}]},
    }
    path = {
        "upstox": "/v2/market-quote/quotes",
        "alpaca": "/v2/stocks/AAPL/quotes/latest",
        "oanda": "/v3/accounts/101-001-1234567-001/pricing",
    }[sample.broker]
    bench = Bench(sample, answers={("GET", path): empty[sample.broker]})
    with pytest.raises(BrokerError, match="price"):
        bench.adapter.quote(get_instrument(sample.symbol))


STATUSES = [(sample, word) for sample in SAMPLES for word in sample.statuses]


@pytest.mark.parametrize(("sample", "word"), STATUSES, ids=[f"{s.broker}-{w}" for s, w in STATUSES])
def test_every_documented_status_is_understood_and_a_new_one_is_unknown(sample: Sample, word: str) -> None:
    bench = Bench(sample, answers=sample.with_status(word))
    found = bench.adapter.order(sample.order_number)
    assert found.status is sample.statuses[word] and found.raw_status == word
    assert found.client_ref == REF and found.side is OrderSide.BUY and found.symbol == sample.symbol
    assert found.quantity == Decimal(sample.quantity)


@each
def test_an_order_is_found_by_our_own_name_for_it(sample: Sample) -> None:
    found = Bench(sample).adapter.find(REF)
    assert found is not None and found.broker_order_id == sample.order_number


@each
def test_only_a_clear_answer_means_that_the_broker_does_not_have_an_order(sample: Sample) -> None:
    assert Bench(sample, answers=sample.without_order).adapter.find(REF) is None

    def silent(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    for trouble in (silent, lambda _r: httpx.Response(503), lambda _r: httpx.Response(200, text="<html>")):
        with pytest.raises(BrokerError):
            Bench(sample, answers=dict.fromkeys(sample.without_order, trouble)).adapter.find(REF)


@each
def test_fills_belong_to_the_order_and_have_exact_prices(sample: Sample) -> None:
    bench = Bench(sample, answers=sample.with_status("FILLED") if sample is OANDA else {})
    fills = bench.adapter.fills(sample.order_number)
    prices = {"upstox": "994.95", "zerodha": "994.95", "alpaca": "199.45", "oanda": "149.499"}
    assert [(f.price, f.trade_id != "") for f in fills] == [(Decimal(prices[sample.broker]), True)]
    assert fills[0].quantity == (Decimal("0.1") if sample is OANDA else 4)
    assert fills[0].time is not None and fills[0].time.astimezone(UTC).day == 10


@each
def test_the_order_book_is_read_without_other_kinds_of_orders(sample: Sample) -> None:
    assert [o.broker_order_id for o in Bench(sample).adapter.orders()] == [sample.order_number]


# Ordering -----------------------------------------------------------------------------------------------------

EXPECTED: dict[str, dict[str, Any]] = {
    "upstox": {
        "quantity": 10, "product": "D", "validity": "DAY", "price": 995.0, "tag": REF, "order_type": "LIMIT",
        "instrument_token": "NSE_EQ|INE002A01018", "transaction_type": "BUY", "disclosed_quantity": 0,
        "trigger_price": 0.0, "is_amo": False, "slice": False,
    },
    "zerodha": {
        "exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "order_type": "LIMIT",
        "quantity": "10", "product": "CNC", "validity": "DAY", "price": "995.0", "tag": REF,
    },
    "alpaca": {
        "symbol": "AAPL", "qty": "10", "side": "buy", "type": "limit", "time_in_force": "day", "limit_price": "995.0",
        "client_order_id": REF,
    },
    "oanda": {"order": {
        "type": "LIMIT", "instrument": "USD_JPY", "units": "10000", "price": "149.500", "timeInForce": "GFD",
        "positionFill": "DEFAULT", "clientExtensions": {"id": REF},
    }},
}  # fmt: skip


@each
def test_an_order_is_sent_once_in_the_documented_form_to_the_right_system(sample: Sample) -> None:
    bench = Bench(sample)
    assert bench.place().broker_order_id == sample.order_number
    assert len(bench.recorder.seen) == 1
    request = bench.recorder.seen[0]
    assert (request.method, request.url.path, request.url.host) == (*sample.place[:2], sample.order_host)
    assert bench.recorder.bodies("POST") == [EXPECTED[sample.broker]]


@each
def test_a_stop_order_always_carries_the_worst_price_it_may_trade_at(sample: Sample) -> None:
    bench = Bench(sample)
    trigger = Decimal("149.000") if sample is OANDA else Decimal("990.0")
    bench.place(bench.ticket(order_type=OrderType.STOP, side=OrderSide.SELL, trigger_price=trigger))
    body = bench.recorder.bodies("POST")[0]
    if sample is OANDA:
        assert body["order"]["type"] == "STOP" and body["order"]["units"] == "-10000"
        assert (body["order"]["price"], body["order"]["priceBound"]) == ("149.000", "149.500")
    else:
        kind = {"upstox": ("order_type", "SL"), "zerodha": ("order_type", "SL"), "alpaca": ("type", "stop_limit")}
        name, word = kind[sample.broker]
        assert body[name] == word
        assert Decimal(str(body["stop_price" if sample is ALPACA else "trigger_price"])) == trigger


@each
def test_an_order_without_a_price_limit_never_leaves(sample: Sample) -> None:
    bench = Bench(sample)
    with pytest.raises(BrokerCannotError, match="without a price limit"):
        bench.place(bench.ticket(order_type=OrderType.MARKET, limit_price=None))
    assert bench.recorder.seen == []


@each
def test_changes_and_cancellations_go_to_the_documented_places(sample: Sample) -> None:
    bench = Bench(sample)
    changed, cancelled = bench.modify(), bench.cancel()
    # Alpaca and OANDA give a changed order a new number.
    numbers = {"alpaca": "a-new-number", "oanda": "6377"}
    assert changed.broker_order_id == numbers.get(sample.broker, sample.order_number)
    assert cancelled.broker_order_id == sample.order_number
    assert [(r.method, r.url.path) for r in bench.recorder.seen] == [sample.modify[:2], sample.cancel[:2]]
    assert {r.url.host for r in bench.recorder.seen} == {sample.order_host}


@pytest.mark.parametrize("sample", [ALPACA, OANDA], ids=lambda s: s.id)
def test_attached_stops_are_sent_with_the_order(sample: Sample) -> None:
    bench = Bench(sample)
    assert bench.adapter.can(Capability.ATTACHED_STOPS)
    bench.place(bench.ticket(stop_loss=Decimal("148.000"), take_profit=Decimal("152.000")))
    body = bench.recorder.bodies("POST")[0]
    if sample is OANDA:
        assert body["order"]["stopLossOnFill"] == {"price": "148.000", "timeInForce": "GTC"}
        assert body["order"]["takeProfitOnFill"] == {"price": "152.000", "timeInForce": "GTC"}
    else:
        assert body["order_class"] == "bracket"
        assert (body["stop_loss"], body["take_profit"]) == ({"stop_price": "148.000"}, {"limit_price": "152.000"})


@pytest.mark.parametrize("sample", [UPSTOX, ZERODHA], ids=lambda s: s.id)
def test_brokers_that_cannot_attach_a_stop_say_so(sample: Sample) -> None:
    assert not Bench(sample).adapter.can(Capability.ATTACHED_STOPS)


# Permits ------------------------------------------------------------------------------------------------------


@each
def test_nothing_is_sent_without_a_genuine_current_and_matching_permit(sample: Sample) -> None:
    bench = Bench(sample)
    ticket, adapter = bench.ticket(), bench.adapter
    issue: Callable[..., Any] = bench.office.issue
    with pytest.raises(PermissionDeniedError, match="needs a permit"):
        adapter.place(ticket, None)
    with pytest.raises(PermissionDeniedError, match="not made by"):
        adapter.place(ticket, PermitOffice(lambda: NOW).issue("place", "acc_1", "ord_1", ticket))
    with pytest.raises(PermissionDeniedError, match="something else"):
        adapter.place(ticket, issue("place", "acc_2", "ord_1", ticket))
    with pytest.raises(PermissionDeniedError, match="something else"):
        adapter.cancel(sample.order_number, issue("place", "acc_1", "ord_1", ticket))
    with pytest.raises(PermissionDeniedError, match="changed after"):
        adapter.place(replace(ticket, quantity=ticket.quantity * 2), issue("place", "acc_1", "ord_1", ticket))
    late = issue("place", "acc_1", "ord_1", ticket)
    bench.now = NOW + timedelta(minutes=1)
    with pytest.raises(PermissionDeniedError, match="expired"):
        adapter.place(ticket, late)
    assert bench.recorder.seen == []
    once = issue("place", "acc_1", "ord_1", ticket)
    adapter.place(ticket, once)
    with pytest.raises(PermissionDeniedError, match="already used"):
        adapter.place(ticket, once)
    assert len(bench.recorder.seen) == 1


# Trouble ------------------------------------------------------------------------------------------------------


def _raise(kind: type[httpx.HTTPError]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise kind(f"trouble with {request.url} {SECRET}", request=request)  # type: ignore[call-arg]

    return handler


TROUBLE: dict[str, tuple[Callable[[httpx.Request], httpx.Response], type[Exception]]] = {
    "no connection": (_raise(httpx.ConnectError), BrokerNotSentError),
    "connect timeout": (_raise(httpx.ConnectTimeout), BrokerNotSentError),
    "no answer": (_raise(httpx.ReadTimeout), BrokerUncertainError),
    "cut off": (_raise(httpx.RemoteProtocolError), BrokerUncertainError),
    "server error": (lambda _r: httpx.Response(500, text=f"failure {SECRET}"), BrokerUncertainError),
    "gateway error": (lambda _r: httpx.Response(504, text="<html>"), BrokerUncertainError),
    "moved": (lambda _r: httpx.Response(302, headers={"location": "https://elsewhere.test"}), BrokerUncertainError),
    "unreadable": (lambda _r: httpx.Response(200, text="<html>"), BrokerUncertainError),
    "no number": (lambda _r: httpx.Response(200, json={"status": "success", "data": {}}), BrokerUncertainError),
    "a list": (lambda _r: httpx.Response(200, json=[]), BrokerUncertainError),
    "too many": (lambda _r: httpx.Response(429), BrokerNotSentError),
    "signed out": (lambda _r: httpx.Response(401, json={"message": f"bad token {SECRET}"}), BrokerSignInError),
}


@each
@pytest.mark.parametrize("name", TROUBLE)
def test_what_happened_to_an_order_is_never_guessed(sample: Sample, name: str) -> None:
    """Certainly not sent, certainly refused, or unknown: each case has its own error, and nothing is sent twice."""
    handler, expected = TROUBLE[name]
    if name == "signed out" and sample is ZERODHA:
        # Zerodha says it with a word: an expired session is a TokenException with status 403.
        body = {"status": "error", "message": f"bad token {SECRET}", "error_type": "TokenException"}
        handler = lambda _r: httpx.Response(403, json=body)  # noqa: E731
    bench = Bench(sample, answers={sample.place[:2]: handler})
    with pytest.raises(expected) as caught:
        bench.place()
    assert type(caught.value) is expected and len(bench.recorder.seen) == 1
    shown = f"{caught.value} {caught.value.__cause__} {caught.value.__context__ if expected is None else ''}"
    assert SECRET not in shown and "1234567" not in shown


@each
def test_a_refusal_is_reported_in_the_brokers_own_words(sample: Sample) -> None:
    answer = lambda _r: httpx.Response(sample.refusal_status, json=dict(sample.refusal))  # noqa: E731
    bench = Bench(sample, answers={sample.place[:2]: answer})
    with pytest.raises(BrokerRejectedError, match=r"(?i)insufficient"):
        bench.place()


@each
def test_a_price_request_that_fails_is_an_ordinary_error(sample: Sample) -> None:
    path = next(p for m, p in sample.reads if m == "GET")
    for handler in (_raise(httpx.ReadTimeout), lambda _r: httpx.Response(500), lambda _r: httpx.Response(200, json=[])):
        bench = Bench(sample, answers={("GET", path): handler})
        with pytest.raises(BrokerError) as caught:
            bench.adapter.profile()
        assert not isinstance(caught.value, BrokerUncertainError | BrokerNotSentError)
        assert SECRET not in str(caught.value) and "1234567" not in str(caught.value)


@each
def test_an_adapter_never_shows_its_keys(sample: Sample) -> None:
    adapter = Bench(sample).adapter
    assert SECRET not in repr(adapter) and SECRET not in repr(vars(adapter)["_http"])


@each
def test_keys_travel_only_in_headers(sample: Sample) -> None:
    bench = Bench(sample)
    bench.adapter.profile()
    bench.place()
    for request in bench.recorder.seen:
        assert SECRET not in str(request.url) and SECRET not in request.content.decode()
        assert request.url.scheme == "https"
        assert any(SECRET in value for value in request.headers.values())


@each
def test_an_adapter_without_keys_asks_for_them_and_calls_nobody(sample: Sample) -> None:
    recorder = Recorder({})
    client = httpx.Client(transport=httpx.MockTransport(recorder))
    bare = make_adapter(sample.broker, sample.environment, "acc_1", {}, PermitOffice(lambda: NOW), client)
    with pytest.raises(BrokerSignInError):
        bare.profile()
    assert recorder.seen == []


# Instruments and conditions -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sample", "symbol"),
    [(UPSTOX, "AAPL"), (UPSTOX, "USDJPY"), (ZERODHA, "BTCUSDT"), (ZERODHA, "AAPL"), (ALPACA, "RELIANCE.NS"),
     (ALPACA, "EURUSD"), (OANDA, "AAPL"), (OANDA, "RELIANCE.NS")],
    ids=lambda v: v if isinstance(v, str) else v.id,
)  # fmt: skip
def test_an_instrument_the_broker_does_not_trade_here_is_refused(sample: Sample, symbol: str) -> None:
    with pytest.raises(BrokerCannotError):
        Bench(sample).adapter.symbol_for(get_instrument(symbol))


@each
def test_quantities_and_conditions_are_checked_before_anything_is_sent(sample: Sample) -> None:
    adapter, item = Bench(sample).adapter, get_instrument(sample.symbol)
    assert adapter.quantity_error(item, Decimal(sample.quantity)) == ""
    assert adapter.quantity_error(item, Decimal("0.0000015")) != ""
    assert adapter.terms_error("delivery", "DAY") == ""
    assert (adapter.terms_error("delivery", "GTC") == "") == (sample in (ALPACA, OANDA))
    assert (adapter.terms_error("intraday", "DAY") == "") == (sample is not ALPACA)


# Systems ------------------------------------------------------------------------------------------------------


def test_the_upstox_sandbox_accepts_only_a_token_that_the_real_system_refuses() -> None:
    office = PermitOffice(lambda: NOW)

    def sandbox(answer: Any) -> tuple[BrokerAdapter, Recorder]:
        recorder = Recorder({("GET", "/v2/user/profile"): answer, UPSTOX.place[:2]: UPSTOX.place[2]})
        client = httpx.Client(transport=httpx.MockTransport(recorder))
        return make_adapter("upstox", Environment.PRACTICE, "acc_1", {"access_token": SECRET}, office, client), recorder

    adapter, recorder = sandbox(lambda _r: httpx.Response(401, json={"errors": [{"error_code": "UDAPI100050"}]}))
    found = adapter.profile()
    assert found.environment is Environment.PRACTICE and found.account_number == "sandbox"
    item = get_instrument("RELIANCE.NS")
    ticket = OrderTicket(REF, item.symbol, adapter.symbol_for(item), OrderSide.BUY, Decimal(1), OrderType.LIMIT,
                         Decimal(995), None, "DAY", "delivery")  # fmt: skip
    adapter.place(ticket, office.issue("place", "acc_1", "ord_1", ticket))
    assert recorder.seen[-1].url.host == "api-sandbox.upstox.com"
    for question in (adapter.balances, adapter.holdings, adapter.orders, lambda: adapter.order("1")):
        with pytest.raises(BrokerCannotError):
            question()
    # A token for a real account must not be used as a practice account.
    real, _ = sandbox(UPSTOX.reads[("GET", "/v2/user/profile")])
    with pytest.raises(BrokerRejectedError, match="real Upstox account"):
        real.profile()


def test_practice_and_real_systems_use_their_own_addresses() -> None:
    office = PermitOffice(lambda: NOW)
    for environment, host in [
        (Environment.PRACTICE, "paper-api.alpaca.markets"),
        (Environment.LIVE, "api.alpaca.markets"),
    ]:
        recorder = Recorder(dict(ALPACA.reads))
        client = httpx.Client(transport=httpx.MockTransport(recorder))
        made = make_adapter("alpaca", environment, "acc_1", ALPACA.credentials, office, client).profile()
        assert made.environment is environment and recorder.seen[0].url.host == host


def test_a_blocked_account_is_not_active() -> None:
    account = {**ALPACA.reads[("GET", "/v2/account")], "trading_blocked": True}
    assert not Bench(ALPACA, answers={("GET", "/v2/account"): account}).adapter.profile().active


def test_real_systems_without_an_adapter_cannot_be_reached() -> None:
    office = PermitOffice(lambda: NOW)
    with pytest.raises(LiveTradingDisabledError):
        adapter_entry("oanda", Environment.PRACTICE).make("acc_1", Environment.LIVE, {}, office, None)
    with pytest.raises(BrokerCannotError):
        adapter_entry("zerodha", Environment.LIVE).make("acc_1", Environment.PRACTICE, {}, office, None)
    for broker, info in BROKERS.items():
        for environment in Environment:
            if environment not in info.systems:
                with pytest.raises(Exception, match="cannot be connected"):
                    adapter_entry(broker, environment)


def test_the_catalog_lists_exactly_what_each_adapter_says_it_can_do() -> None:
    for sample in SAMPLES:
        assert adapter_entry(sample.broker, sample.environment).capabilities == Bench(sample).adapter.capabilities
    for info in BROKERS.values():
        for entry in info.systems.values():
            assert {Capability.PLACE, Capability.CANCEL} <= entry.capabilities and entry.steps
            assert all(f.secret for f in entry.fields if "secret" in f.name or "token" in f.name)
    assert broker_info(" Upstox ").id == "upstox"
