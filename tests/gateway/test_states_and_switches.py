"""What a broker's message may change, which emergency stop covers what, and the report before real money."""

from __future__ import annotations

from decimal import Decimal

import pytest

from core.contracts.broker import BrokerOrder, BrokerOrderStatus
from core.exceptions import ConflictError, InvalidRequestError, NotFoundError, PermissionDeniedError
from services.execution.gateway.states import FINAL, OPEN, UNRESOLVED, OrderState, can_step, follow, require_step
from services.execution.gateway.switches import OPEN_ORDER_POLICY, KillSwitches
from services.markets.compliance import live_route, live_routes
from services.markets.instruments import get_instrument
from tests.support.broker import make_broker_desk
from tests.support.database import add_user
from tests.support.trading import USER

S, B = OrderState, BrokerOrderStatus
TEN = Decimal(10)


def report(status: BrokerOrderStatus, filled: float = 0, raw: str = "") -> BrokerOrder:
    return BrokerOrder("1", status, raw or status.value, Decimal(str(filled)), TEN)


@pytest.mark.parametrize(
    ("state", "filled", "message", "after", "known"),
    [
        (S.SENDING, 0, report(B.PENDING), S.ACCEPTED, 0),
        (S.ACCEPTED, 0, report(B.WORKING), S.WORKING, 0),
        # "Open" with some shares traded is a partial fill, whatever the word says.
        (S.WORKING, 0, report(B.WORKING, 4), S.PARTIALLY_FILLED, 4),
        (S.PARTIALLY_FILLED, 4, report(B.FILLED, 10), S.FILLED, 10),
        # "Complete" with fewer shares than ordered is not believed.
        (S.WORKING, 0, report(B.FILLED, 6), S.PARTIALLY_FILLED, 6),
        # Messages that arrive out of order never take shares away again.
        (S.PARTIALLY_FILLED, 6, report(B.WORKING, 4), S.PARTIALLY_FILLED, 6),
        (S.WORKING, 0, report(B.PENDING), S.WORKING, 0),
        # A cancellation can lose the race against a fill.
        (S.CANCEL_PENDING, 0, report(B.FILLED, 10), S.FILLED, 10),
        (S.CANCEL_PENDING, 0, report(B.CANCELLED), S.CANCELLED, 0),
        # An order that ended stays ended, but shares that traded before are counted.
        (S.CANCELLED, 0, report(B.WORKING), S.CANCELLED, 0),
        (S.CANCELLED, 0, report(B.CANCELLED, 3), S.CANCELLED, 3),
        (S.FILLED, 10, report(B.REJECTED), S.FILLED, 10),
        # A word nobody has seen before changes nothing.
        (S.WORKING, 0, report(B.UNKNOWN, raw="half open"), S.WORKING, 0),
    ],
)
def test_a_brokers_message_moves_an_order_only_forwards(
    state: OrderState, filled: float, message: BrokerOrder, after: OrderState, known: float
) -> None:
    step = follow(state, Decimal(str(filled)), TEN, message)
    assert (step.state, step.filled) == (after, Decimal(str(known)))
    assert step.state is state or can_step(state, step.state)


def test_orders_that_ended_cannot_start_again() -> None:
    for end in FINAL:
        assert not any(can_step(end, other) for other in OrderState)
        with pytest.raises(ConflictError):
            require_step(end, S.SENDING)
    assert not (OPEN & FINAL) and not (UNRESOLVED & FINAL) and not (OPEN & UNRESOLVED)
    # Nothing goes from a draft to the broker without passing through "sending".
    assert not any(can_step(S.DRAFT, state) for state in OPEN | UNRESOLVED - {S.SENDING})


def test_each_stop_covers_what_it_says() -> None:
    desk = make_broker_desk()
    switches: KillSwitches = desk.trading.switches
    db = desk.desk.db

    def on(user: str = USER, account: str | None = None, strategy: str | None = None) -> set[str]:
        with db.read_session() as session:
            return {s.scope for s in switches.active(session, user, account_id=account, strategy=strategy)}

    switches.set(USER, "account", "acc_1")
    switches.set(USER, "strategy", "breakout")
    assert on() == set() and on(account="acc_1") == {"account"} and on(account="acc_2") == set()
    assert on(strategy="breakout") == {"strategy"} and on(strategy="trend") == set()
    switches.set(USER, "all")
    assert on() == {"all"} and on("someone_else") == set()
    with pytest.raises(PermissionDeniedError):
        switches.set(USER, "server")
    switches.set(USER, "server", is_admin=True)
    assert on("someone_else") == {"server"}
    with pytest.raises(InvalidRequestError):
        switches.set(USER, "account")
    with pytest.raises(InvalidRequestError):
        switches.set(USER, "galaxy")


def test_a_stop_is_turned_off_only_by_its_owner_and_only_once() -> None:
    desk = make_broker_desk()
    switches: KillSwitches = desk.trading.switches
    add_user(desk.desk.db, "user_2")
    stop = switches.set(USER, "all", reason="testing")
    assert switches.set(USER, "all").id == stop.id, "turning it on twice changes nothing"
    with pytest.raises(NotFoundError):
        switches.clear("user_2", stop.id)
    switches.clear(USER, stop.id)
    with pytest.raises(NotFoundError):
        switches.clear(USER, stop.id)
    assert "never sells anything by itself" in OPEN_ORDER_POLICY and "stop-loss, stay" in OPEN_ORDER_POLICY


def test_a_real_money_route_is_shut_unless_a_rule_clearly_opens_it() -> None:
    share = get_instrument("RELIANCE.NS")
    route = live_route(share, "upstox", "IN")
    assert route.permitted and route.conditions and all(s.url.startswith("https://") for s in route.sources)
    assert route.as_dict()["reviewed_on"] == "2026-12-29"
    assert not live_route(share, "alpaca", "IN").permitted
    for symbol, broker in [("AAPL", "alpaca"), ("USDJPY", "oanda"), ("BTCUSDT", "")]:
        shut = live_route(get_instrument(symbol), broker, "IN")
        assert not shut.permitted and shut.reason
    for jurisdiction in ("US", "GB", "XX"):
        assert not live_route(share, "upstox", jurisdiction).permitted
    assert [r["broker"] for r in live_routes(share, "IN")] == ["upstox", "zerodha"]


def test_the_readiness_report_names_every_open_point_and_opens_nothing() -> None:
    desk = make_broker_desk()
    overview = desk.trading.overview
    ready = overview.readiness(USER, audit_valid=True)
    assert ready["ready"] is True and [a["id"] for a in ready["accounts_open_for_orders"]] == [desk.account_id]
    for audit in (False, None):
        shut = overview.readiness(USER, audit_valid=audit)
        assert shut["ready"] is False and shut["checks"]["audit_log"] is False
    desk.trading.switches.set(USER, "all", reason="lunch")
    stopped = overview.readiness(USER, audit_valid=True)
    assert stopped["ready"] is False and "lunch" in " ".join(stopped["blocking_reasons"])

    nobody = make_broker_desk(connect=False, live_trading_enabled=False)
    empty = nobody.trading.overview.readiness(USER, audit_valid=True)
    assert empty["ready"] is False and empty["accounts_open_for_orders"] == []
    assert not any(empty["checks"][k] for k in ("operator_switch", "real_account", "records_agree", "owner_permission"))
    assert nobody.trading.overview.for_agents(USER)["status"] == "paper_only"


def test_agents_learn_the_state_of_an_account_and_no_amounts() -> None:
    desk = make_broker_desk()
    seen = desk.trading.overview.for_agents(USER)
    assert seen["accounts"][0]["mode"] == "live_trading" and seen["status"] == "connected"
    assert set(seen["accounts"][0]) == {"broker", "mode", "status", "reconciled", "last_synced_at"}
