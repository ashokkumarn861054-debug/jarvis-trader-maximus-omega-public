"""The paper account: fills, money, limits, and what happens while nobody is looking.

Amounts are worked out by hand in the comments. Unless a test says otherwise the account holds INR 1,000,000, it
is Wednesday 10 June 2026 at 11:00 in Mumbai, and NSE is open.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text

from core.contracts.market import Timeframe
from core.contracts.schemas import OrderSide, OrderType
from core.contracts.vocabulary import DataClass
from core.exceptions import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RiskRejectionError,
)
from infrastructure.database.models import AuditLogRecord, DemoOrderRecord, NotificationRecord, RiskSettingsRecord
from infrastructure.database.session import DatabaseManager
from services.execution.fills import Slippage
from services.execution.paper import trade_statistics
from services.execution.venue import PaperVenue
from services.markets.instruments import get_instrument
from services.risk.policy import RiskPolicy
from tests.support.market import WEDNESDAY, Clock, ScriptedProvider
from tests.support.trading import USER, Desk, make_desk, utc

RELIANCE = "RELIANCE.NS"
#: The day's first minute on NSE, 09:15 in Mumbai.
OPEN_10_JUNE = utc(2026, 6, 10, 3, 45)
OPEN_11_JUNE = utc(2026, 6, 11, 3, 45)


@pytest.fixture
def desk() -> Desk:
    made = make_desk()
    made.history(RELIANCE, 1000.0, volume=0.0)
    made.price(RELIANCE, 1000.0, 1000.1)
    return made


# Money ----------------------------------------------------------------------------------------------------


def test_buying_and_selling_books_every_rupee(desk: Desk) -> None:
    opened = desk.buy(RELIANCE, 100, 950.0)
    # Ask 1000.10 plus a quarter of the 0.10 spread is 1000.125, rounded up to the 0.10 tick.
    assert opened["status"] == "FILLED"
    assert opened["fill_price"] == 1000.2
    # On 100,020: STT 100.02, exchange 3.0706, SEBI 0.10, stamp duty 15.003, GST 0.5707.
    assert opened["commission_cost"] == 118.76
    assert desk.portfolio()["balance"] == 999_881.24

    desk.price(RELIANCE, 1100.0, 1100.1)
    assert desk.portfolio()["unrealized_pnl"] == 9_980.00
    closed = desk.engine.close_position(USER, opened["order_id"])
    # Bid 1100.00 less 0.025 is 1099.975, rounded down to 1099.90.
    assert closed["close_price"] == 1099.9
    assert closed["status"] == "CLOSED"
    # Gross 99.70 x 100 = 9,970.00. Selling 109,990 costs 129.44, and buying cost 118.76.
    assert closed["realized_pnl"] == 9_721.80
    after = desk.portfolio()
    assert after["balance"] == after["equity"] == 1_009_721.80
    assert after["total_realized_pnl"] == 9_721.80
    assert after["reconciled"]


def test_partial_closes_share_the_opening_charge_and_add_up(desk: Desk) -> None:
    order = desk.buy(RELIANCE, 100, 950.0)
    first = desk.engine.close_position(USER, order["order_id"], 30)
    assert first["status"] == "FILLED" and first["quantity_lots"] == 70
    # Below 1,000 the tick is 0.05, so 999.975 rounds down to 999.95 and the gross result is -7.50.
    # Charges are this sale's own 46.46 and 30% of the opening 118.76, which is 35.63.
    assert first["commission_cost"] - 118.76 == pytest.approx(46.46)
    assert first["slice_realized_pnl"] == pytest.approx(-7.50 - 46.46 - 35.63)
    second = desk.engine.close_position(USER, order["order_id"])
    assert second["status"] == "CLOSED"
    book = desk.portfolio()
    # The result of the trade is exactly the change in the balance.
    assert book["balance"] - 1_000_000 == pytest.approx(second["realized_pnl"], abs=0.001)
    assert book["total_realized_pnl"] == second["realized_pnl"]
    assert desk.engine.reports.reconcile(USER)["reconciled"]


def test_profit_on_a_dollar_pair_is_converted_to_rupees(desk: Desk) -> None:
    desk.clock.now = WEDNESDAY
    desk.history("EURUSD", 1.10, swing=0.004)
    desk.price("EURUSD", 1.1000, 1.1001)
    desk.price("USDINR", 90.0, 90.0)
    order = desk.buy("EURUSD", 0.1, 1.0950)
    # USD 3.50 a lot, so 0.35 for 0.1 lots, is INR 31.50.
    assert order["commission_cost"] == 31.5
    desk.price("EURUSD", 1.1100, 1.1101)
    gain = desk.portfolio()["unrealized_pnl"]
    # 0.1 lots are EUR 10,000. The move is worth about USD 99, or INR 8,900.
    assert gain == pytest.approx((1.1100 - order["fill_price"]) * 10_000 * 90.0, abs=0.01)
    assert 8_800 < gain < 9_000


def test_yen_pairs_are_not_treated_as_dollar_pairs() -> None:
    """The old engine used a fixed pip value of 9.0 for every pair not quoted in dollars."""
    desk = make_desk(now=WEDNESDAY, currency="USD", balance=10_000, jurisdiction="US")
    desk.history("USDJPY", 150.0, swing=0.004)
    desk.price("USDJPY", 150.00, 150.01)
    order = desk.buy("USDJPY", 0.1, 149.50)
    desk.price("USDJPY", 151.00, 151.01)
    row = desk.portfolio()["positions"][0]
    # 0.1 lots are USD 10,000. One yen is worth 10,000 yen, or about USD 66 at 151.
    assert row["unrealized_pnl"] == pytest.approx((151.00 - order["fill_price"]) * 10_000 / 151.005, abs=0.02)


def test_large_orders_pay_for_market_impact() -> None:
    small, large = make_desk(), make_desk()
    for made in (small, large):
        made.history("ITC.NS", 400.0, volume=100_000.0)
        made.price("ITC.NS", 400.0, 400.05)
    a = small.buy("ITC.NS", 10, 390.0)
    b = large.buy("ITC.NS", 700, 390.0)
    assert b["fill_price"] > a["fill_price"] > 400.05


# Refusals -------------------------------------------------------------------------------------------------


def test_a_refused_order_is_kept_with_its_audit_event(desk: Desk) -> None:
    """The old engine rolled both back."""
    with pytest.raises(RiskRejectionError) as caught:
        desk.buy(RELIANCE, 100, None)
    assert "stop-loss" in caught.value.message
    rows = desk.engine.reports.orders(USER)
    assert len(rows) == 1 and rows[0]["status"] == "REJECTED"
    assert rows[0]["order_id"] == caught.value.order_id
    assert "stop-loss" in rows[0]["rejection_reason"]
    with desk.db.read_session() as db:
        events = db.execute(select(AuditLogRecord.event_type)).scalars().all()
        assert "PAPER_ORDER_REJECTED" in events
        assert desk.db.verify_audit(db).valid
    assert desk.portfolio()["balance"] == 1_000_000


def test_no_price_is_a_recorded_refusal(desk: Desk) -> None:
    with pytest.raises(RiskRejectionError) as caught:
        desk.buy("INFY.NS", 10, 1400.0)
    assert "INFY.NS" in caught.value.message
    assert desk.engine.reports.orders(USER)[0]["status"] == "REJECTED"


def test_missing_history_is_a_refusal(desk: Desk) -> None:
    desk.price("INFY.NS", 1500.0, 1500.1)
    with pytest.raises(RiskRejectionError, match="not enough daily history"):
        desk.buy("INFY.NS", 10, 1450.0)


def test_a_missing_exchange_rate_is_a_refusal_not_a_guess(desk: Desk) -> None:
    desk.clock.now = WEDNESDAY
    desk.history("EURUSD", 1.10, swing=0.004)
    desk.price("EURUSD", 1.1000, 1.1001)
    with pytest.raises(RiskRejectionError, match="USD"):
        desk.buy("EURUSD", 0.1, 1.0950)


def test_real_and_simulated_trades_never_share_an_account(desk: Desk) -> None:
    desk.buy(RELIANCE, 10, 950.0)
    simulated = ScriptedProvider(desk.clock, provider_id="sim", data_class=DataClass.SIMULATED)
    desk.engine._desk._md._states[0].provider.capabilities = simulated.capabilities
    desk.history("TCS.NS", 3000.0)
    desk.price("TCS.NS", 3000.0, 3000.2)
    with pytest.raises(RiskRejectionError, match="made on real prices"):
        desk.buy("TCS.NS", 10, 2900.0)


# Idempotency ----------------------------------------------------------------------------------------------


def test_sending_the_same_order_twice_places_it_once(desk: Desk) -> None:
    order = desk.order(RELIANCE, 10, 950.0)
    first = desk.engine.submit_order(USER, order)
    again = desk.engine.submit_order(USER, order)
    assert not first.replayed and again.replayed
    assert again.order["order_id"] == first.order["order_id"]
    assert desk.portfolio()["open_positions_count"] == 1
    with pytest.raises(ConflictError, match="different order"):
        desk.engine.submit_order(USER, order.model_copy(update={"quantity_lots": 20}))


def test_a_refused_order_stays_refused_when_sent_again(desk: Desk) -> None:
    order = desk.order(RELIANCE, 100, None)
    for _ in range(2):
        with pytest.raises(RiskRejectionError):
            desk.engine.submit_order(USER, order)
    assert len(desk.engine.reports.orders(USER)) == 1


def test_two_users_can_use_the_same_key(desk: Desk) -> None:
    from tests.support.database import add_user

    add_user(desk.db, "user_2")
    order = desk.order(RELIANCE, 10, 950.0)
    mine = desk.engine.submit_order(USER, order).order
    theirs = desk.engine.submit_order("user_2", order).order
    assert mine["order_id"] != theirs["order_id"]
    with pytest.raises(NotFoundError):
        desk.engine.close_position("user_2", mine["order_id"])


def test_parallel_copies_of_one_order_place_it_once(tmp_path: Path) -> None:
    db = DatabaseManager(f"sqlite:///{tmp_path / 'paper.db'}", audit_secret="s" * 32)
    db.create_tables()
    desk = make_desk(db=db)
    desk.history(RELIANCE, 1000.0)
    desk.price(RELIANCE, 1000.0, 1000.1)
    order = desk.order(RELIANCE, 10, 950.0)
    results: list[str] = []
    errors: list[Exception] = []

    def send() -> None:
        try:
            results.append(desk.engine.submit_order(USER, order).order["order_id"])
        except Exception as exc:  # noqa: BLE001 - collected and asserted on below
            errors.append(exc)

    threads = [threading.Thread(target=send) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(results) == 8 and len(set(results)) == 1
    assert desk.portfolio()["open_positions_count"] == 1
    db.dispose()


def test_parallel_orders_cannot_jointly_break_a_limit(tmp_path: Path) -> None:
    """Each order alone is within the 30% limit for one share, but two together are not."""
    db = DatabaseManager(f"sqlite:///{tmp_path / 'paper.db'}", audit_secret="s" * 32)
    db.create_tables()
    desk = make_desk(db=db)
    desk.history(RELIANCE, 1000.0)
    desk.price(RELIANCE, 1000.0, 1000.1)
    orders = [desk.order(RELIANCE, 200 + i, 980.0) for i in range(6)]
    outcomes: list[str] = []

    def send(index: int) -> None:
        try:
            desk.engine.submit_order(USER, orders[index])
            outcomes.append("filled")
        except RiskRejectionError:
            outcomes.append("refused")

    threads = [threading.Thread(target=send, args=(i,)) for i in range(len(orders))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["filled"] + ["refused"] * 5
    assert desk.portfolio()["gross_exposure_multiple"] < 0.3
    db.dispose()


# The venue ------------------------------------------------------------------------------------------------


def test_the_venue_refuses_orders_without_the_authoritys_signature(desk: Desk) -> None:
    order = desk.order(RELIANCE, 10, 950.0)
    preview = desk.engine.preview_order(USER, order)
    assert preview["decision"]["approved"] and preview["decision"]["approval_token"] is None
    from core.contracts.schemas import RiskDecision

    unsigned = RiskDecision.model_validate(preview["decision"])
    venue = PaperVenue(desk.authority)
    instrument = get_instrument(RELIANCE)
    slip = Slippage(0.0, 0.0, None)
    with pytest.raises(PermissionDeniedError, match="no risk approval"):
        venue.open_position(USER, order, unsigned, instrument, 1000.0, slip, price_limit=None, now=desk.clock())
    forged = unsigned.model_copy(update={"approval_token": "9999999999.deadbeef"})
    with pytest.raises(PermissionDeniedError, match="does not match"):
        venue.open_position(USER, order, forged, instrument, 1000.0, slip, price_limit=None, now=desk.clock())


def test_a_preview_changes_nothing(desk: Desk) -> None:
    preview = desk.engine.preview_order(USER, desk.order(RELIANCE, 100, 950.0))
    assert preview["estimated_fill_price"] == 1000.2
    assert preview["estimated_cost_in_account"] == 118.76
    assert preview["would_fill_now"]
    assert desk.engine.reports.orders(USER) == []
    assert desk.portfolio()["balance"] == 1_000_000


# Waiting orders -------------------------------------------------------------------------------------------


def test_a_market_order_after_hours_fills_at_the_next_open(desk: Desk) -> None:
    desk.clock.now = utc(2026, 6, 10, 12, 0)
    desk.provider.quote_time = utc(2026, 6, 10, 9, 59)
    desk.price(RELIANCE, 1000.0, 1000.1)
    order = desk.buy(RELIANCE, 100, 950.0)
    assert order["status"] == "PENDING" and order["fill_price"] is None
    assert desk.portfolio()["balance"] == 1_000_000

    desk.clock.now = OPEN_11_JUNE + timedelta(minutes=5)
    desk.provider.quote_time = None
    desk.flat_bars(RELIANCE, OPEN_11_JUNE, desk.clock.now, 1010.0)
    desk.price(RELIANCE, 1012.0, 1012.1)
    result = desk.engine.process_account(USER)
    assert result["filled_order_ids"] == [order["order_id"]]
    filled = desk.engine.reports.orders(USER)[0]
    # The open was 1010.00. Half the spread and the slippage bring it to 1010.075, rounded up to 1010.10.
    assert filled["fill_price"] == 1010.1
    assert filled["filled_at"] == OPEN_11_JUNE.isoformat()


def test_an_order_that_gaps_past_its_stop_overnight_is_not_filled(desk: Desk) -> None:
    desk.clock.now = utc(2026, 6, 10, 12, 0)
    desk.provider.quote_time = utc(2026, 6, 10, 9, 59)
    desk.price(RELIANCE, 1000.0, 1000.1)
    order = desk.buy(RELIANCE, 100, 990.0)
    desk.clock.now = OPEN_11_JUNE + timedelta(minutes=5)
    desk.provider.quote_time = None
    desk.flat_bars(RELIANCE, OPEN_11_JUNE, desk.clock.now, 980.0)
    desk.price(RELIANCE, 980.0, 980.1)
    events = desk.engine.process_account(USER)["events"]
    assert [e["event"] for e in events] == ["rejected"]
    row = desk.engine.reports.orders(USER)[0]
    assert row["order_id"] == order["order_id"] and row["status"] == "REJECTED"
    with desk.db.read_session() as db:
        note = db.execute(select(NotificationRecord)).scalars().one()
    assert "not filled" in note.title


def test_limit_order_waits_then_fills_no_worse_than_its_limit(desk: Desk) -> None:
    order = desk.buy(RELIANCE, 100, 950.0, order_type=OrderType.LIMIT, limit_price=990.0)
    assert order["status"] == "PENDING"
    start = desk.clock.now
    desk.bar(RELIANCE, start, 1000, 1001, 990.0, 995)
    desk.bar(RELIANCE, start + timedelta(minutes=1), 995, 996, 989.0, 992)
    desk.clock.advance(minutes=2)
    desk.price(RELIANCE, 992.0, 992.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    # The first bar only touched 990. The second traded through it.
    assert row["status"] == "FILLED" and row["fill_price"] == 990.0
    assert row["filled_at"] == (start + timedelta(minutes=1)).isoformat()


def test_a_marketable_limit_order_fills_now(desk: Desk) -> None:
    order = desk.buy(RELIANCE, 100, 950.0, order_type=OrderType.LIMIT, limit_price=1000.1)
    assert order["status"] == "FILLED" and order["fill_price"] == 1000.1


def test_stop_entry_becomes_a_market_order(desk: Desk) -> None:
    order = desk.buy(RELIANCE, 100, 980.0, order_type=OrderType.STOP, stop_price=1010.0)
    assert order["status"] == "PENDING"
    start = desk.clock.now
    desk.bar(RELIANCE, start, 1005, 1012, 1004, 1011)
    desk.clock.advance(minutes=1)
    desk.price(RELIANCE, 1011.0, 1011.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    # Stop 1010 plus half the spread, 0.05, and slippage, 0.025, rounded up.
    assert row["status"] == "FILLED" and row["fill_price"] == 1010.1


def test_an_order_expires(desk: Desk) -> None:
    late = desk.clock.now + timedelta(minutes=10)
    order = desk.buy(RELIANCE, 10, 950.0, order_type=OrderType.LIMIT, limit_price=990.0, expires_at=late)
    desk.clock.advance(minutes=11)
    desk.price(RELIANCE, 1000.0, 1000.1)
    events = desk.engine.process_account(USER)["events"]
    assert events == [{"event": "expired", "order_id": order["order_id"], "instrument": RELIANCE}]
    assert desk.engine.reports.orders(USER)[0]["close_reason"] == "expired"
    with pytest.raises(InvalidRequestError, match="already passed"):
        desk.buy(RELIANCE, 10, 950.0, expires_at=desk.clock.now - timedelta(seconds=1))


def test_cancelling(desk: Desk) -> None:
    order = desk.buy(RELIANCE, 10, 950.0, order_type=OrderType.LIMIT, limit_price=990.0)
    assert desk.engine.cancel_order(USER, order["order_id"])["status"] == "CANCELLED"
    with pytest.raises(ConflictError):
        desk.engine.cancel_order(USER, order["order_id"])


def test_an_outdated_price_delays_a_waiting_order_instead_of_refusing_it(desk: Desk) -> None:
    desk.buy(RELIANCE, 100, 950.0, order_type=OrderType.LIMIT, limit_price=990.0)
    start = desk.clock.now
    desk.bar(RELIANCE, start, 1000, 1001, 985.0, 992)
    desk.clock.advance(minutes=1)
    desk.provider.quote_age = timedelta(minutes=10)
    desk.price(RELIANCE, 992.0, 992.1)
    assert desk.engine.process_account(USER)["events"] == []
    assert desk.engine.reports.orders(USER)[0]["status"] == "PENDING"
    desk.provider.quote_age = timedelta(0)
    desk.price(RELIANCE, 992.0, 992.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    # The bar that reached the limit was not lost.
    assert row["status"] == "FILLED" and row["filled_at"] == start.isoformat()


# Stops and targets ----------------------------------------------------------------------------------------


def _held(desk: Desk, stop: float = 980.0, target: float | None = 1040.0) -> str:
    order_id: str = desk.buy(RELIANCE, 100, stop, take_profit=target)["order_id"]
    return order_id


def test_a_stop_is_applied_from_bars_even_if_the_price_recovered(desk: Desk) -> None:
    _held(desk)
    start = desk.clock.now
    desk.bar(RELIANCE, start, 1000, 1001, 979.0, 1000)
    desk.clock.advance(minutes=1)
    desk.price(RELIANCE, 1005.0, 1005.1)
    result = desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    assert result["closed_count"] == 1
    # 980 less half the spread and slippage is 979.925, rounded down.
    assert row["close_reason"] == "stop_loss" and row["close_price"] == 979.9
    assert row["closed_at"] == start.isoformat()


def test_a_gap_past_the_stop_fills_at_the_open(desk: Desk) -> None:
    _held(desk)
    start = desk.clock.now
    desk.bar(RELIANCE, start, 960, 965, 955, 962)
    desk.clock.advance(minutes=1)
    desk.price(RELIANCE, 962.0, 962.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    assert row["close_reason"] == "stop_loss_gap" and row["close_price"] == 959.9


def test_a_target_fills_at_its_price(desk: Desk) -> None:
    _held(desk)
    desk.bar(RELIANCE, desk.clock.now, 1030, 1041, 1029, 1035)
    desk.clock.advance(minutes=1)
    desk.price(RELIANCE, 1035.0, 1035.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    assert row["close_reason"] == "take_profit" and row["close_price"] == 1040.0


def test_closing_by_hand_cannot_undo_a_stop_that_was_already_hit(desk: Desk) -> None:
    order_id = _held(desk)
    desk.bar(RELIANCE, desk.clock.now, 1000, 1001, 970.0, 1000)
    desk.clock.advance(minutes=1)
    desk.price(RELIANCE, 1030.0, 1030.1)
    with pytest.raises(ConflictError, match="stop-loss reached"):
        desk.engine.close_position(USER, order_id)
    assert desk.engine.reports.orders(USER)[0]["close_price"] == 979.9


def test_short_positions_use_the_ask_and_stop_above() -> None:
    desk = make_desk(now=WEDNESDAY, currency="USD", balance=10_000, jurisdiction="US")
    desk.history("AAPL", 200.0)
    desk.price("AAPL", 200.00, 200.02)
    order = desk.sell("AAPL", 10, 205.0, take_profit=190.0)
    assert order["fill_price"] < 200.0
    desk.price("AAPL", 205.00, 205.02)
    result = desk.engine.process_account(USER)
    assert result["closed_count"] == 1
    row = desk.engine.reports.orders(USER)[0]
    assert row["close_reason"] == "stop_loss" and row["close_price"] > 205.02 and row["realized_pnl"] < -50


def test_a_long_absence_is_walked_in_detail(desk: Desk) -> None:
    """After ten days the walk uses hourly bars, with fine bars for the part-hour at the start."""
    _held(desk)
    bought = desk.clock.now  # 11:00 in Mumbai, 45 minutes into an hourly bar that began at 10:15.
    desk.bar(RELIANCE, bought + timedelta(minutes=5), 990, 991, 978.0, 985)
    for day in (10, 11, 12, 15, 16, 17, 18, 19):
        for hour in range(6):
            at = utc(2026, 6, day, 3, 45) + timedelta(hours=hour)
            desk.bar(RELIANCE, at, 1000, 1001, 999, 1000, timeframe=Timeframe.H1)
    desk.clock.now = utc(2026, 6, 19, 10, 30)
    desk.provider.quote_time = utc(2026, 6, 19, 9, 59)
    desk.price(RELIANCE, 1000.0, 1000.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    assert row["status"] == "CLOSED"
    assert row["closed_at"] == (bought + timedelta(minutes=5)).isoformat()


def test_missing_history_for_a_held_position_is_reported(desk: Desk) -> None:
    _held(desk)
    desk.clock.advance(hours=2)
    desk.price(RELIANCE, 1000.0, 1000.1)
    problems = desk.engine.process_account(USER)["problems"]
    assert "stops in that time" in problems[RELIANCE]


# Changing a position --------------------------------------------------------------------------------------


def test_a_stop_can_only_move_closer(desk: Desk) -> None:
    order_id = _held(desk)
    desk.price(RELIANCE, 1020.0, 1020.1)
    assert desk.engine.change_protection(USER, order_id, stop_loss=1005.0)["stop_loss"] == 1005.0
    assert desk.portfolio()["open_risk"] == 0.0
    with pytest.raises(InvalidRequestError, match="closer"):
        desk.engine.change_protection(USER, order_id, stop_loss=990.0)
    with pytest.raises(InvalidRequestError, match="wrong side"):
        desk.engine.change_protection(USER, order_id, stop_loss=1021.0)
    with pytest.raises(InvalidRequestError, match="wrong side"):
        desk.engine.change_protection(USER, order_id, take_profit=1010.0)


def test_a_new_stop_does_not_apply_to_earlier_bars(desk: Desk) -> None:
    order_id = _held(desk)
    desk.bar(RELIANCE, desk.clock.now, 1000, 1021, 990.0, 1020)
    desk.clock.advance(minutes=1)
    desk.price(RELIANCE, 1020.0, 1020.1)
    desk.engine.change_protection(USER, order_id, stop_loss=1000.0)
    desk.engine.process_account(USER)
    assert desk.engine.reports.orders(USER)[0]["status"] == "FILLED"


def test_closing_after_hours_is_queued_for_the_open(desk: Desk) -> None:
    order_id = _held(desk, target=None)
    desk.flat_bars(RELIANCE, desk.clock.now, utc(2026, 6, 10, 10, 0), 1000.0)
    desk.clock.now = utc(2026, 6, 10, 12, 0)
    desk.provider.quote_time = utc(2026, 6, 10, 9, 59)
    desk.price(RELIANCE, 1000.0, 1000.1)
    queued = desk.engine.close_position(USER, order_id)
    assert queued["queued"] and queued["status"] == "FILLED"
    assert queued["expected_at"] == OPEN_11_JUNE.isoformat()
    desk.clock.now = OPEN_11_JUNE + timedelta(minutes=2)
    desk.provider.quote_time = None
    desk.flat_bars(RELIANCE, OPEN_11_JUNE, desk.clock.now, 1015.0)
    desk.price(RELIANCE, 1016.0, 1016.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    assert row["status"] == "CLOSED" and row["close_reason"] == "manual" and row["close_price"] == 1014.9


def test_a_queued_close_can_be_cancelled(desk: Desk) -> None:
    order_id = _held(desk)
    desk.flat_bars(RELIANCE, desk.clock.now, utc(2026, 6, 10, 10, 0), 1000.0)
    desk.clock.now = utc(2026, 6, 10, 12, 0)
    desk.provider.quote_time = utc(2026, 6, 10, 9, 59)
    desk.price(RELIANCE, 1000.0, 1000.1)
    desk.engine.close_position(USER, order_id)
    assert desk.engine.cancel_order(USER, order_id)["pending_close_quantity"] is None


@pytest.mark.parametrize("quantity", [0.0, -5.0, 101.0, float("nan"), 0.5])
def test_partial_close_quantity_must_make_sense(desk: Desk, quantity: float) -> None:
    order_id = _held(desk)
    with pytest.raises(InvalidRequestError):
        desk.engine.close_position(USER, order_id, quantity)


# Splits ---------------------------------------------------------------------------------------------------


def _halved(desk: Desk) -> list[dict[str, Any]]:
    """The price falls to half. Nothing acts on it until it has stayed there for two minutes, and then this happens."""
    desk.price(RELIANCE, 500.0, 500.1)
    assert desk.engine.process_account(USER)["events"] == []
    desk.clock.advance(seconds=121)
    events: list[dict[str, Any]] = desk.engine.process_account(USER)["events"]
    return events


def test_a_share_split_pauses_the_stop_until_the_user_decides(desk: Desk) -> None:
    order_id = _held(desk)
    events = _halved(desk)
    assert [e["event"] for e in events] == ["held"]
    row = desk.engine.reports.orders(USER)[0]
    assert row["status"] == "FILLED" and "split" in row["hold_reason"]
    assert desk.engine.process_account(USER)["events"] == []

    fixed = desk.engine.apply_split(USER, order_id, 2.0)
    assert fixed["quantity_lots"] == 200 and fixed["fill_price"] == 500.1
    assert fixed["stop_loss"] == 490.0 and fixed["take_profit"] == 520.0
    assert fixed["hold_reason"] is None
    # Bought at 500.10 per new share and now worth 500.00.
    assert desk.portfolio()["unrealized_pnl"] == pytest.approx(-20.0)
    assert desk.engine.reports.reconcile(USER)["reconciled"]


def test_a_real_crash_closes_once_the_hold_is_released(desk: Desk) -> None:
    order_id = _held(desk)
    _halved(desk)
    desk.engine.release_hold(USER, order_id)
    assert desk.engine.process_account(USER)["closed_count"] == 1


def test_history_that_was_adjusted_for_a_split_is_noticed(desk: Desk) -> None:
    """Some sources rewrite old prices after a split, so there is no gap to see."""
    _held(desk)
    desk.clock.now = utc(2026, 6, 11, 5, 30)
    desk.history(RELIANCE, 500.0, volume=0.0)
    desk.price(RELIANCE, 500.0, 500.1)
    assert [e["event"] for e in desk.engine.process_account(USER)["events"]] == ["held"]


# Limits that depend on time and history -------------------------------------------------------------------


def test_the_daily_loss_limit_counts_and_then_resets() -> None:
    """The old counter never reset, and never counted open losses."""
    desk = make_desk(policy=RiskPolicy(max_daily_loss_pct=0.01, max_total_drawdown_pct=0.5))
    desk.history(RELIANCE, 1000.0, volume=0.0)
    desk.history("TCS.NS", 3000.0, volume=0.0)
    desk.price(RELIANCE, 1000.0, 1000.1)
    desk.price("TCS.NS", 3000.0, 3000.2)
    desk.buy(RELIANCE, 200, 920.0)
    desk.price(RELIANCE, 945.0, 945.1)
    # Down 55 on 200 shares, plus charges, is 1.1% of the account.
    with pytest.raises(RiskRejectionError, match="Today's loss is 1.13%"):
        desk.buy("TCS.NS", 5, 2950.0)
    desk.clock.now = utc(2026, 6, 11, 5, 30)
    desk.history(RELIANCE, 945.0, volume=0.0)
    desk.history("TCS.NS", 3000.0, volume=0.0)
    desk.flat_bars(RELIANCE, utc(2026, 6, 10, 5, 30), utc(2026, 6, 10, 10, 0), 945.0)
    desk.flat_bars(RELIANCE, OPEN_11_JUNE, desk.clock.now, 945.0)
    desk.price(RELIANCE, 945.0, 945.1)
    desk.price("TCS.NS", 3000.0, 3000.2)
    assert desk.buy("TCS.NS", 5, 2950.0)["status"] == "FILLED"


def test_a_loss_made_before_anyone_looked_still_counts_today() -> None:
    desk = make_desk(policy=RiskPolicy(max_daily_loss_pct=0.01))
    desk.history(RELIANCE, 1000.0, volume=0.0)
    desk.price(RELIANCE, 1000.0, 1000.1)
    desk.buy(RELIANCE, 200, 920.0)
    # Next day at 11:00. The share closed at 1,000 yesterday and has fallen to 940 this morning.
    desk.flat_bars(RELIANCE, desk.clock.now, utc(2026, 6, 10, 10, 0), 1000.0)
    desk.clock.now = utc(2026, 6, 11, 5, 30)
    desk.history(RELIANCE, 1000.0, volume=0.0)
    desk.flat_bars(RELIANCE, OPEN_11_JUNE, desk.clock.now, 940.0)
    desk.price(RELIANCE, 940.0, 940.1)
    desk.engine.process_account(USER)
    book = desk.portfolio()
    assert book["daily_pnl"] == pytest.approx(-12_000.0)
    with pytest.raises(RiskRejectionError, match="Today's loss is 1.20%"):
        desk.buy(RELIANCE, 10, 920.0)


def test_drawdown_from_the_peak_blocks_new_trades() -> None:
    desk = make_desk(policy=RiskPolicy(max_total_drawdown_pct=0.02, max_daily_loss_pct=0.2))
    desk.history(RELIANCE, 1000.0, volume=0.0)
    desk.price(RELIANCE, 1000.0, 1000.1)
    desk.buy(RELIANCE, 200, 910.0)
    desk.price(RELIANCE, 1060.0, 1060.1)
    desk.engine.process_account(USER)
    assert desk.portfolio()["peak_equity"] == pytest.approx(1_011_722, abs=5)
    desk.price(RELIANCE, 950.0, 950.1)
    with pytest.raises(RiskRejectionError, match="below its peak"):
        desk.buy(RELIANCE, 10, 920.0)


def test_orders_per_hour_and_double_clicks(desk: Desk) -> None:
    desk.buy(RELIANCE, 10, 950.0)
    with pytest.raises(RiskRejectionError, match="same order was placed"):
        desk.buy(RELIANCE, 10, 950.0)
    desk.clock.advance(seconds=5)
    desk.price(RELIANCE, 1000.0, 1000.1)
    desk.buy(RELIANCE, 10, 950.0)
    strict = make_desk(policy=RiskPolicy(max_orders_per_hour=1))
    strict.history(RELIANCE, 1000.0)
    strict.price(RELIANCE, 1000.0, 1000.1)
    strict.buy(RELIANCE, 10, 950.0)
    with pytest.raises(RiskRejectionError, match="orders were placed in the last hour"):
        strict.buy(RELIANCE, 11, 950.0)


def test_a_users_own_limits_can_only_be_stricter(desk: Desk) -> None:
    with desk.db.session() as db:
        db.add(RiskSettingsRecord(user_id=USER, limits_json={"max_open_positions": 1, "max_risk_per_trade_pct": 0.5}))
    limits = desk.engine.user_limits(USER)
    assert limits.max_open_positions == 1 and limits.max_risk_per_trade_pct == 0.02
    desk.buy(RELIANCE, 10, 950.0)
    with pytest.raises(RiskRejectionError, match="limit is 1"):
        desk.buy(RELIANCE, 11, 950.0)


# Emergency stop and reset ---------------------------------------------------------------------------------


def test_emergency_stop_blocks_opening_but_not_closing(desk: Desk) -> None:
    held = _held(desk)
    waiting = desk.buy(RELIANCE, 10, 950.0, order_type=OrderType.LIMIT, limit_price=990.0)
    state = desk.engine.set_emergency_stop(USER, True, "testing")
    assert state["emergency_stop"] and state["cancelled_orders"] == [waiting["order_id"]]
    with pytest.raises(RiskRejectionError, match="emergency stop is on"):
        desk.buy(RELIANCE, 10, 950.0)
    assert desk.engine.close_position(USER, held)["status"] == "CLOSED"
    desk.engine.set_emergency_stop(USER, False)
    desk.clock.advance(seconds=5)
    desk.price(RELIANCE, 1000.0, 1000.1)
    assert desk.buy(RELIANCE, 10, 950.0)["status"] == "FILLED"


def test_reset_needs_a_decision_about_open_positions(desk: Desk) -> None:
    _held(desk)
    desk.engine.set_emergency_stop(USER, True)
    with pytest.raises(ConflictError, match="still open"):
        desk.engine.reset_account(USER, 50_000)
    fresh = desk.engine.reset_account(USER, 50_000, currency="usd", void_open=True)
    assert fresh["balance"] == 50_000 and fresh["currency"] == "USD" and fresh["epoch"] == 1
    assert fresh["emergency_stop"], "a reset must not switch the emergency stop off"
    book = desk.portfolio()
    assert book["open_positions_count"] == 0 and book["total_realized_pnl"] == 0 and book["reconciled"]
    assert desk.engine.reports.orders(USER)[0]["close_reason"] == "account_reset"
    for bad in (float("nan"), 0, -5, 1e12):
        with pytest.raises(InvalidRequestError):
            desk.engine.reset_account(USER, bad)
    with pytest.raises(InvalidRequestError, match="currency"):
        desk.engine.reset_account(USER, 1000, currency="XXX")


# Unknown values -------------------------------------------------------------------------------------------


def test_equity_is_unknown_when_a_position_has_no_price(desk: Desk) -> None:
    _held(desk)
    desk.provider.prices.pop(RELIANCE)
    desk.provider.series.clear()
    desk.market.clear_cache()
    book = desk.portfolio()
    assert book["equity"] is None and book["unrealized_pnl"] is None and not book["equity_is_complete"]
    assert book["unpriced_symbols"] == [RELIANCE]
    assert book["positions"][0]["price_problem"]
    desk.history("TCS.NS", 3000.0)
    desk.price("TCS.NS", 3000.0, 3000.2)
    with pytest.raises(RiskRejectionError, match="Account value is unknown"):
        desk.buy("TCS.NS", 5, 2950.0)


def test_a_tampered_balance_is_found_and_blocks_trading(desk: Desk) -> None:
    _held(desk)
    with desk.db.session() as db:
        db.execute(text("UPDATE demo_accounts SET balance = balance + 5000"))
    report = desk.engine.reports.reconcile(USER)
    assert not report["reconciled"] and "ledger adds up to" in report["discrepancies"][0]
    with pytest.raises(RiskRejectionError, match="do not agree with the ledger"):
        desk.buy(RELIANCE, 10, 950.0)


def test_a_tampered_position_is_found(desk: Desk) -> None:
    _held(desk)
    with desk.db.session() as db:
        record = db.execute(select(DemoOrderRecord)).scalar_one()
        record.quantity_lots = 90
    report = desk.engine.reports.reconcile(USER)
    assert "its fills leave 100 but the position is 90" in report["discrepancies"][0]


# Reports --------------------------------------------------------------------------------------------------


def test_statistics_leave_undefined_ratios_empty() -> None:
    nothing = trade_statistics([], [], 1000.0, "INR")
    assert nothing["win_rate"] is None and nothing["profit_factor"] is None and nothing["expectancy"] is None
    assert nothing["equity_curve"] == [{"step": 0, "equity": 1000.0, "pnl": 0.0, "closed_at": None}]
    winners = trade_statistics([100.0, 50.0], [50.0, None], 1000.0, "INR")
    # The old report showed the total profit in dollars as the profit factor.
    assert winners["profit_factor"] is None and winners["profit_factor_note"]
    assert winners["average_r_multiple"] == 2.0


def test_statistics_worked_example() -> None:
    stats = trade_statistics([100.0, -200.0, 50.0, -50.0], [100.0] * 4, 1000.0, "INR")
    assert stats["win_rate"] == 0.5
    assert stats["profit_factor"] == 0.6
    assert stats["expectancy"] == -25.0
    assert stats["average_win"] == 75.0 and stats["average_loss"] == -125.0
    # Peak 1,100, then 900: 18.18%. Later 950 and 900 again.
    assert stats["max_drawdown_pct"] == pytest.approx(18.1818, abs=1e-3)
    assert "Fewer than 30" in stats["sample_note"]


def test_analytics_and_journal(desk: Desk) -> None:
    order = desk.buy(RELIANCE, 100, 950.0, strategy_tag="breakout")
    desk.price(RELIANCE, 1050.0, 1050.1)
    desk.engine.close_position(USER, order["order_id"])
    stats = desk.engine.reports.analytics(USER)
    assert stats["total_closed_trades"] == 1 and stats["winning_trades"] == 1
    assert stats["by_strategy"][0]["strategy"] == "breakout"
    assert stats["equity_curve"][0]["equity"] == 1_000_000
    assert stats["data_classes"] == ["live"]
    saved = desk.engine.reports.add_note(USER, "  Waited for the retest.  ", order["order_id"])
    assert saved["note"] == "Waited for the retest."
    assert desk.engine.reports.notes(USER)[0]["order_id"] == order["order_id"]
    with pytest.raises(NotFoundError):
        desk.engine.reports.add_note(USER, "x", "ord_unknown")
    with pytest.raises(InvalidRequestError):
        desk.engine.reports.add_note(USER, "   ")
    kinds = [f["kind"] for f in desk.engine.reports.fills(USER, order["order_id"])]
    assert kinds == ["open", "close"]
    assert desk.engine.reports.ledger(USER)[-1]["kind"] == "opening_balance"


def test_end_of_day_prices_fill_at_the_next_sessions_open() -> None:
    """With only daily closes there is no live price, so nothing can fill during the session."""
    desk = make_desk(data_class=DataClass.END_OF_DAY)
    desk.history(RELIANCE, 1000.0, volume=0.0)
    desk.provider.quote_time = utc(2026, 6, 9, 10, 0)
    desk.price(RELIANCE, 1000.0, 1000.1)
    order = desk.buy(RELIANCE, 100, 950.0)
    assert order["status"] == "PENDING"
    desk.clock.now = utc(2026, 6, 11, 14, 0)
    for day, price in ((10, 1002.0), (11, 1020.0)):
        desk.bar(RELIANCE, utc(2026, 6, day), price, price + 5, price - 5, price, timeframe=Timeframe.D1, volume=0.0)
    desk.provider.quote_time = utc(2026, 6, 11, 10, 0)
    desk.price(RELIANCE, 1020.0, 1020.1)
    desk.engine.process_account(USER)
    row = desk.engine.reports.orders(USER)[0]
    # Placed during Wednesday's session, so the first open it can get is Thursday's.
    assert row["status"] == "FILLED" and row["filled_at"] == OPEN_11_JUNE.isoformat()
    assert row["fill_price"] == 1020.1


def test_the_clock_type_is_used_everywhere(desk: Desk) -> None:
    assert isinstance(desk.clock, Clock)
    desk.buy(RELIANCE, 10, 950.0)
    row = desk.engine.reports.orders(USER)[0]
    assert row["created_at"] == row["filled_at"] == desk.clock.now.isoformat()
    assert row["side"] == OrderSide.BUY.value


def test_a_stop_is_not_applied_to_an_outdated_price(desk: Desk) -> None:
    desk.buy(RELIANCE, 100, 950.0)
    desk.clock.advance(minutes=1)
    desk.provider.quote_age = timedelta(minutes=10)
    desk.price(RELIANCE, 900.0, 900.2)
    assert desk.engine.process_account(USER)["events"] == []
    assert desk.engine.reports.orders(USER)[0]["status"] == "FILLED"
    desk.provider.quote_age = timedelta(0)
    desk.price(RELIANCE, 900.0, 900.2)
    assert [e["event"] for e in desk.engine.process_account(USER)["events"]] != []
    assert desk.engine.reports.orders(USER)[0]["status"] == "CLOSED"
