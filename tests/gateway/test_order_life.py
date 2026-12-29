"""What becomes of an order after it was confirmed: answers, lost answers, races, and restarts, on a pretend broker."""

from __future__ import annotations

import threading
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from core.contracts.broker import OrderOrigin
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import (
    BrokerNotSentError,
    BrokerRejectedError,
    ConflictError,
    InvalidRequestError,
    OrderRefusedError,
)
from infrastructure.database.models import (
    AuditLogRecord,
    BrokerFillRecord,
    NotificationRecord,
    OrderIntentRecord,
)
from tests.support.broker import KEY, make_broker_desk
from tests.support.trading import USER


def state_of(desk, order) -> str:
    return str(desk.gateway.detail(USER, order["id"])["state"])


def told(desk, category: str = "order") -> list[str]:
    with desk.desk.db.read_session() as db:
        rows = db.execute(select(NotificationRecord).order_by(NotificationRecord.created_at)).scalars()
        return [row.title for row in rows if row.category == category]


def limit_order(desk, price: float = 995.0, quantity: float = 10):
    """An order that waits at the broker."""
    desk.broker.policy = "open"
    return desk.buy(quantity, order_type=OrderType.LIMIT, limit_price=price)


# Answers --------------------------------------------------------------------------------------------------


def test_a_filled_order_is_stored_with_its_trades_and_every_step():
    desk = make_broker_desk()
    done = desk.buy()
    assert (done["state"], done["filled_quantity"], done["average_price"]) == ("filled", "10", "1000.1")
    assert [f["trade_id"] for f in done["fills"]] == ["T1"]
    steps = [(e["from"], e["to"]) for e in done["events"] if e["to"]]
    assert steps == [(None, "draft"), ("draft", "sending"), ("sending", "accepted"), ("accepted", "filled")]
    with desk.desk.db.read_session() as db:
        kinds = list(db.execute(select(AuditLogRecord.event_type).order_by(AuditLogRecord.id)).scalars())
        assert desk.desk.db.verify_audit(db).valid
    assert kinds.count("BROKER_ORDER_STATE") == 3 and "BROKER_ORDER_PREPARED" in kinds


def test_the_order_is_stored_as_sending_before_the_request_leaves():
    desk = make_broker_desk()
    seen = []
    original = desk.broker._place

    def place(body):
        with desk.desk.db.read_session() as db:
            seen.append(db.execute(select(OrderIntentRecord.state)).scalar_one())
        return original(body)

    desk.broker._place = place
    desk.buy()
    assert seen == ["sending"]


def test_a_partly_filled_order_is_followed_until_it_is_done():
    desk = make_broker_desk()
    desk.broker.policy = "part"
    done = desk.buy()
    assert (done["state"], done["filled_quantity"]) == ("partially_filled", "5")
    number = done["broker_order_id"]
    desk.price(1001.0, 1001.2)
    desk.broker.fill(number, 2)
    desk.sync.sync(desk.account())
    assert desk.gateway.detail(USER, done["id"])["filled_quantity"] == "7"
    desk.broker.fill(number)
    report = desk.sync.sync(desk.account())
    final = desk.gateway.detail(USER, done["id"])
    assert final["state"] == "filled" and len(final["fills"]) == 3 and report.differences == []


@pytest.mark.parametrize(("policy", "says"), [("refuse", "Insufficient funds"), ("reject", "RMS: margin exceeds")])
def test_a_refusal_by_the_broker_is_final_and_explained(policy, says):
    desk = make_broker_desk()
    desk.broker.policy = policy
    done = desk.buy()
    assert done["state"] == "rejected" and says in done["state_reason"]
    assert told(desk) == ["The broker refused an order"]


def test_confirming_twice_sends_one_order():
    desk = make_broker_desk()
    prepared = desk.prepare()
    first, second = desk.confirm(prepared), desk.confirm(prepared)
    assert first["state"] == second["state"] == "filled" and desk.broker.sent("POST") == 1


def test_two_confirmations_at_the_same_moment_send_one_order():
    desk = make_broker_desk()
    prepared = desk.prepare()
    results = []

    def click():
        try:
            results.append(desk.confirm(prepared)["state"])
        except ConflictError as exc:
            results.append(exc.message)

    threads = [threading.Thread(target=click) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert desk.broker.sent("POST") == 1 and results.count("filled") == 6


# Lost answers ---------------------------------------------------------------------------------------------


def test_a_request_that_never_left_is_known_not_to_have_been_placed():
    desk = make_broker_desk()
    desk.broker.trouble = "refused"
    done = desk.buy()
    assert done["state"] == "not_sent" and "Nothing was sent" in done["state_reason"]
    desk.wait(10)
    assert desk.buy()["state"] == "filled"


@pytest.mark.parametrize("trouble", ["lost", "error", "strange"])
def test_an_order_that_arrived_without_an_answer_is_found_again_and_never_sent_twice(trouble):
    desk = make_broker_desk()
    desk.broker.trouble = trouble
    done = desk.buy()
    assert done["state"] == "uncertain" and "will not be sent again" in done["state_reason"]
    assert told(desk) == ["An order got no clear answer"]
    desk.wait(6)
    report = desk.sync.sync(desk.account())
    final = desk.gateway.detail(USER, done["id"])
    assert final["state"] == "filled" and final["broker_order_id"] and report.differences == []
    assert desk.broker.sent("POST") == 1


def test_while_one_order_is_unclear_the_account_takes_no_other():
    desk = make_broker_desk()
    desk.broker.trouble = "lost"
    desk.broker.reading = "orders"
    desk.buy()
    desk.wait(10)
    with pytest.raises(OrderRefusedError) as found:
        desk.prepare(quantity=3)
    assert "NOTHING_UNRESOLVED" in found.value.codes and desk.broker.sent("POST") == 1


def test_an_order_that_vanished_is_written_off_only_after_several_clear_answers():
    desk = make_broker_desk()
    desk.broker.trouble = "vanished"
    done = desk.buy()
    states = []
    for _ in range(5):
        desk.wait(16)
        desk.sync.sync(desk.account())
        states.append(state_of(desk, done))
    assert states == ["uncertain", "uncertain", "uncertain", "not_sent", "not_sent"]
    assert "4 times" in desk.gateway.detail(USER, done["id"])["state_reason"]
    assert desk.broker.sent("POST") == 1


def test_a_broker_that_cannot_be_asked_leaves_the_order_unclear():
    desk = make_broker_desk()
    desk.broker.trouble = "vanished"
    done = desk.buy()
    desk.broker.reading = "orders"
    for _ in range(6):
        desk.wait(30)
        assert not desk.sync.sync(desk.account()).ok
    assert state_of(desk, done) == "uncertain"


def test_an_order_that_turns_up_after_it_was_written_off_blocks_the_account():
    desk = make_broker_desk()
    desk.broker.trouble = "vanished"
    done = desk.buy()
    for _ in range(5):
        desk.wait(16)
        desk.sync.sync(desk.account())
    assert state_of(desk, done) == "not_sent"
    desk.broker._place({"quantity": 10, "price": 1005.1, "tag": done["our_reference"], "instrument_token": KEY,
                        "transaction_type": "BUY", "order_type": "LIMIT", "trigger_price": 0})  # fmt: skip
    report = desk.sync.sync(desk.account())
    assert any("written off as not sent" in d for d in report.differences)
    with pytest.raises(OrderRefusedError):
        desk.prepare(quantity=3)


def test_an_order_with_our_mark_that_we_do_not_know_is_reported():
    desk = make_broker_desk()
    desk.broker.policy = "open"
    desk.broker._place({"quantity": 1, "price": 990.0, "tag": "AQ0000000000000000", "instrument_token": KEY,
                        "transaction_type": "BUY", "order_type": "LIMIT", "trigger_price": 0})  # fmt: skip
    assert "not in its records" in " ".join(desk.sync.sync(desk.account()).differences)


def test_a_program_that_stops_between_sending_and_storing_finds_the_order_again():
    desk = make_broker_desk()
    prepared = desk.prepare()

    def crash(*_args, **_kwargs):
        raise SystemExit

    desk.gateway._acknowledged = crash
    with pytest.raises(SystemExit):
        desk.confirm(prepared)
    assert state_of(desk, prepared) == "sending"
    desk.restart()
    desk.wait(61)
    desk.sync.sync(desk.account())
    assert state_of(desk, prepared) == "filled" and desk.broker.sent("POST") == 1


def test_a_failure_nobody_expected_counts_as_no_clear_answer():
    desk = make_broker_desk()
    adapter = desk.trading.accounts._adapter(desk.account())

    def broken(_ticket):
        raise ZeroDivisionError

    adapter._place = broken
    done = desk.buy()
    assert done["state"] == "uncertain" and "could not be read" in done["state_reason"]


# Late and mixed-up messages -------------------------------------------------------------------------------


def test_a_finished_order_never_opens_again():
    desk = make_broker_desk()
    done = desk.buy()
    order = desk.broker.orders[done["broker_order_id"]]
    order |= {"status": "open", "filled_quantity": 4}
    adapter = desk.trading.accounts._adapter(desk.account())
    desk.sync.look(adapter, done["id"])
    final = desk.gateway.detail(USER, done["id"])
    assert final["state"] == "filled" and final["filled_quantity"] == "10"
    assert any("late message" in e["detail"].get("text", "") for e in final["events"])


def test_an_unknown_status_changes_nothing_and_is_written_down_once():
    desk = make_broker_desk()
    done = limit_order(desk)
    desk.broker.orders[done["broker_order_id"]]["status"] = "gate crashed"
    for _ in range(3):
        desk.sync.sync(desk.account())
    final = desk.gateway.detail(USER, done["id"])
    assert final["state"] == "working"
    assert sum("does not know" in e["detail"].get("text", "") for e in final["events"]) == 1


def test_the_same_trade_is_stored_once():
    desk = make_broker_desk()
    desk.broker.policy = "part"
    done = desk.buy()
    desk.broker.fill(done["broker_order_id"], 1)
    desk.sync.sync(desk.account())
    desk.sync.sync(desk.account())
    with desk.desk.db.read_session() as db:
        assert len(list(db.execute(select(BrokerFillRecord)).scalars())) == 2


# Cancelling -----------------------------------------------------------------------------------------------


def test_an_open_order_can_be_cancelled_also_while_a_stop_is_on():
    desk = make_broker_desk()
    done = limit_order(desk)
    desk.gateway.stop(USER, "all")
    assert desk.gateway.cancel(USER, done["id"])["state"] == "cancelled"
    with pytest.raises(ConflictError, match="ended already"):
        desk.gateway.cancel(USER, done["id"])


def test_an_order_that_fills_while_it_is_being_cancelled_is_filled():
    desk = make_broker_desk()
    done = limit_order(desk)
    desk.broker.fill(done["broker_order_id"], price=995.0)
    final = desk.gateway.cancel(USER, done["id"])
    assert final["state"] == "filled"
    assert any(e["kind"] == "cancel_refused" for e in final["events"])


def test_a_cancellation_that_the_broker_refuses_while_the_order_stays_open_is_an_error():
    desk = make_broker_desk()
    done = limit_order(desk)
    desk.broker._cancel = lambda number: httpx.Response(
        400, json={"errors": [{"error_code": "X", "message": "Market is in pre-open"}]}
    )
    with pytest.raises(BrokerRejectedError, match="pre-open"):
        desk.gateway.cancel(USER, done["id"])
    assert state_of(desk, done) == "working"


def test_a_cancellation_without_an_answer_is_looked_up():
    desk = make_broker_desk()
    done = limit_order(desk)
    desk.broker.trouble = "vanished"
    assert desk.gateway.cancel(USER, done["id"])["state"] == "cancel_pending"
    desk.sync.sync(desk.account())
    assert state_of(desk, done) == "working"
    desk.broker.trouble = "lost"
    assert desk.gateway.cancel(USER, done["id"])["state"] == "cancelled"


def test_a_cancellation_that_never_left_changes_nothing():
    desk = make_broker_desk()
    done = limit_order(desk)
    desk.broker.trouble = "refused"
    with pytest.raises(BrokerNotSentError):
        desk.gateway.cancel(USER, done["id"])
    assert state_of(desk, done) == "working"


def test_an_order_whose_fate_is_unknown_cannot_be_cancelled_until_it_is_found():
    desk = make_broker_desk()
    desk.broker.policy = "open"
    desk.broker.trouble = "vanished"
    lost = desk.buy(order_type=OrderType.LIMIT, limit_price=995.0)
    with pytest.raises(ConflictError, match="not known yet"):
        desk.gateway.cancel(USER, lost["id"])
    desk = make_broker_desk()
    desk.broker.policy = "open"
    desk.broker.trouble = "lost"
    found = desk.buy(order_type=OrderType.LIMIT, limit_price=995.0)
    assert found["state"] == "uncertain"
    assert desk.gateway.cancel(USER, found["id"])["state"] == "cancelled"


# Changing -------------------------------------------------------------------------------------------------


def test_an_open_order_is_changed_in_two_steps():
    desk = make_broker_desk()
    done = limit_order(desk)
    asked = desk.gateway.change(USER, done["id"], limit=997.0, quantity=8)
    assert asked["change"]["account_value"] == "7976.00" and desk.broker.sent("PUT") == 0
    final = desk.gateway.change(USER, done["id"], limit=997.0, quantity=8, shown=asked["digest"])
    assert (final["limit_price"], final["quantity"], final["state"]) == ("997.0", "8.0", "working")
    order = desk.broker.orders[done["broker_order_id"]]
    assert (order["price"], order["quantity"]) == (997.0, 8)
    assert desk.sync.sync(desk.account()).differences == []


def test_a_change_goes_through_the_same_checks():
    desk = make_broker_desk()
    done = limit_order(desk)
    for change, code in (
        ({"limit": 1020.0}, "PRICE_COLLAR"),
        ({"limit": 997.03}, "PRICE_ON_TICK"),
        ({"quantity": 30}, "AUTHORIZATION_BOUNDS"),
        ({"quantity": 1.5}, "QUANTITY_VALID"),
    ):
        with pytest.raises(OrderRefusedError) as found:
            desk.gateway.change(USER, done["id"], **change)
        assert code in found.value.codes
    desk.gateway.stop(USER, "all")
    with pytest.raises(OrderRefusedError) as found:
        desk.gateway.change(USER, done["id"], limit=997.0)
    assert "EMERGENCY_STOP" in found.value.codes and desk.broker.sent("PUT") == 0


def test_only_the_change_that_was_shown_is_sent():
    desk = make_broker_desk()
    done = limit_order(desk)
    asked = desk.gateway.change(USER, done["id"], limit=997.0)
    with pytest.raises(ConflictError, match="not the change that was shown"):
        desk.gateway.change(USER, done["id"], limit=998.0, shown=asked["digest"])
    with pytest.raises(InvalidRequestError, match="Say what should change"):
        desk.gateway.change(USER, done["id"])
    with pytest.raises(InvalidRequestError, match="no stop price"):
        desk.gateway.change(USER, done["id"], trigger=990.0)
    assert desk.broker.sent("PUT") == 0


def test_a_change_that_loses_the_race_against_a_fill_is_refused():
    desk = make_broker_desk()
    done = limit_order(desk)
    asked = desk.gateway.change(USER, done["id"], limit=997.0)
    desk.broker.fill(done["broker_order_id"], price=995.0)
    with pytest.raises(ConflictError, match="Only an open order"):
        desk.gateway.change(USER, done["id"], limit=997.0, shown=asked["digest"])


def test_a_change_without_an_answer_blocks_new_orders_until_someone_has_looked():
    desk = make_broker_desk()
    done = limit_order(desk)
    asked = desk.gateway.change(USER, done["id"], limit=997.0)
    desk.broker.trouble = "lost"
    after = desk.gateway.change(USER, done["id"], limit=997.0, shown=asked["digest"])
    assert after["limit_price"] == "995.0" and after["state"] == "working"
    desk.wait(10)
    with pytest.raises(OrderRefusedError) as found:
        desk.prepare(quantity=3)
    assert "RECORDS_AGREE" in found.value.codes
    assert "last change" in " ".join(desk.sync.sync(desk.account()).differences)
    assert desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False).differences == []


# Emergency stops ------------------------------------------------------------------------------------------


def test_a_stop_cancels_what_would_add_risk_and_leaves_what_closes():
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_orders=10)
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    opening = limit_order(desk)
    desk.wait(5)
    closing = desk.confirm(desk.gateway.prepare(USER, desk.sell(4, order_type=OrderType.LIMIT, limit_price=1010.0)))
    desk.wait(5)
    draft = desk.prepare(quantity=2)
    desk.gateway.stop(USER, "all", reason="testing")
    report = desk.gateway.enforce_stops(desk.account())
    assert report["cancelled"] == [opening["id"]] and report["failed"] == []
    assert [state_of(desk, o) for o in (opening, closing, draft)] == ["cancelled", "working", "withdrawn"]


def test_a_cancellation_that_fails_during_a_stop_is_reported_and_tried_again():
    desk = make_broker_desk()
    opening = limit_order(desk)
    desk.gateway.stop(USER, "account", desk.account_id)
    desk.broker.trouble = "refused"
    report = desk.gateway.enforce_stops(desk.account())
    assert report["cancelled"] == [] and "Nothing was sent" in report["failed"][0]["reason"]
    assert desk.gateway.enforce_stops(desk.account())["cancelled"] == [opening["id"]]


# Who prepared it ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("origin", [OrderOrigin.VOICE, OrderOrigin.ASSISTANT, OrderOrigin.AGENT, OrderOrigin.STRATEGY])
def test_whoever_prepares_an_order_it_waits_for_the_owner(origin):
    desk = make_broker_desk()
    prepared = desk.gateway.prepare(USER, desk.order(), origin)
    assert prepared["state"] == "draft" and prepared["origin"] == origin.value
    assert desk.broker.sent("POST") == 0


# The day as a whole ---------------------------------------------------------------------------------------


def test_orders_and_the_brokers_record_agree_over_a_day_of_trading():
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_orders=20, max_day_value=Decimal(200_000))
    desk.buy(10)
    desk.wait(10)
    desk.confirm(desk.gateway.prepare(USER, desk.sell(4)))
    desk.wait(10)
    desk.broker.policy = "part"
    part = desk.buy(6)
    desk.gateway.cancel(USER, part["id"])
    report = desk.sync.sync(desk.account())
    assert report.ok and report.differences == []
    assert desk.account().holdings_json[0]["quantity"] == "9"
    assert desk.desk.db is not None and desk.gateway.listed(USER, only_open=True) == []


def test_a_purchase_made_somewhere_else_is_noticed_and_can_be_accepted():
    desk = make_broker_desk()
    desk.buy(10)
    desk.broker.move(KEY, 5, 1000.0)
    report = desk.sync.sync(desk.account())
    assert report.differences == ["RELIANCE.NS: the broker shows 15, and this application expects 10."]
    assert told(desk, "broker") == ["Upstox live: the records do not agree"]
    desk.sync.sync(desk.account())
    assert len(told(desk, "broker")) == 1
    assert desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False).differences == []
    desk.wait(10)
    assert desk.prepare()["state"] == "draft"


def test_a_sell_order_is_measured_against_what_it_cost():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    sale = desk.gateway.prepare(USER, desk.sell(10))
    assert sale["reduces"] and sale["side"] == OrderSide.SELL.value
    assert Decimal(sale["preview"]["held_average"]) == 900 and Decimal(sale["limit_price"]) == Decimal("994.95")
