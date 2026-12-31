"""Every reason for which the gateway refuses an order, one test each, on a pretend broker.

A refused order never reaches the broker: each test also counts the order requests that arrived there.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from core.contracts.schemas import OrderSide, OrderType
from core.contracts.vocabulary import DataClass
from core.exceptions import (
    BrokerSignInError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    OrderRefusedError,
)
from infrastructure.database.models import (
    BrokerAccountRecord,
    OrderIntentRecord,
    RiskSettingsRecord,
    StrategyTrialRecord,
)
from tests.support.broker import KEY, make_broker_desk
from tests.support.database import add_user
from tests.support.trading import USER


def refused(desk, **changes) -> OrderRefusedError:
    """Prepare an order that has to be refused, and check that nothing was sent."""
    with pytest.raises(OrderRefusedError) as found:
        desk.prepare(**changes)
    assert desk.broker.sent("POST") == 0
    with desk.desk.db.read_session() as db:
        stored = db.get_one(OrderIntentRecord, found.value.order_id)
        assert stored.state == "refused" and stored.ended_at is not None and stored.broker_order_id is None
        assert [c["code"] for c in stored.checks_json if not c["passed"]] == found.value.codes
    return found.value


# A. Who is asking, and may this account trade? ------------------------------------------------------------


def test_a_real_account_starts_in_read_only_mode_and_takes_no_order():
    desk = make_broker_desk(authorize=False)
    error = refused(desk)
    assert error.codes == ["MODE_ALLOWS_ORDERS"] and "read-only" in error.message


def test_the_server_switch_alone_is_not_enough_and_switching_it_off_ends_everything():
    desk = make_broker_desk()
    desk.restart("first-run", live_trading_enabled=False)
    assert refused(desk).codes == ["MODE_ALLOWS_ORDERS"]


@pytest.mark.parametrize(
    ("bounds", "order", "says"),
    [
        ({"max_order_value": Decimal(5_000)}, {}, "above the 5,000.00 you allowed"),
        ({"max_quantity": Decimal(5)}, {}, "above the 5 you allowed for one order"),
        ({"symbols": ("TCS.NS",)}, {}, "does not cover RELIANCE.NS"),
        ({"sides": ("SELL",)}, {}, "does not cover BUY orders"),
    ],
)
def test_an_order_beyond_the_permission_is_refused(bounds, order, says):
    desk = make_broker_desk(authorize=False)
    desk.authorize(**bounds)
    error = refused(desk, **order)
    assert error.codes == ["AUTHORIZATION_BOUNDS"] and says in error.message


def test_the_permission_counts_orders_and_adds_up_their_value():
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_orders=1)
    assert desk.buy()["state"] == "filled"
    desk.wait(10)
    with pytest.raises(OrderRefusedError, match="All 1 orders you allowed have been used"):
        desk.prepare()
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_order_value=Decimal(12_000), max_day_value=Decimal(15_000))
    desk.buy()
    desk.wait(10)
    with pytest.raises(OrderRefusedError, match="15,000.00 in total"):
        desk.prepare()


def test_the_servers_own_ceiling_for_the_day_holds_across_permissions():
    desk = make_broker_desk(authorize=False, live_max_order_value=12_000.0, live_max_day_value=15_000.0)
    bounds = {"max_order_value": Decimal(12_000), "max_day_value": Decimal(15_000)}
    desk.authorize(**bounds)
    desk.buy()
    desk.wait(10)
    desk.sync.sync(desk.account())
    desk.authorize(**bounds)
    with pytest.raises(OrderRefusedError, match="today's real orders would pass this server's ceiling"):
        desk.prepare()


def test_an_order_that_is_refused_or_never_sent_does_not_use_up_the_permission():
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_orders=1)
    with pytest.raises(OrderRefusedError):
        desk.prepare(quantity=1_000)
    desk.broker.trouble = "refused"
    assert desk.buy()["state"] == "not_sent"
    desk.wait(10)
    assert desk.buy()["state"] == "filled"


def test_the_permission_ends_with_its_time():
    desk = make_broker_desk(authorize=False)
    desk.authorize(hours=0.5)
    desk.wait(31 * 60)
    assert refused(desk).codes == ["MODE_ALLOWS_ORDERS"]


def test_an_inactive_account_is_refused():
    desk = make_broker_desk()
    with desk.desk.db.session() as db:
        row = db.get_one(BrokerAccountRecord, desk.account_id)
        row.profile_json = {**row.profile_json, "active": False}
    assert refused(desk).codes == ["ACCOUNT_ACTIVE"]


def test_a_sign_in_that_the_broker_no_longer_accepts_stops_the_order_and_is_noted():
    desk = make_broker_desk()
    desk.broker.signed_out = True
    with pytest.raises(BrokerSignInError):
        desk.prepare()
    assert desk.account().status == "sign_in_needed" and desk.broker.sent("POST") == 0


def test_a_sign_in_past_its_end_is_not_even_tried():
    desk = make_broker_desk()
    desk.wait(20 * 3600)
    before = len(desk.broker.calls)
    with pytest.raises(BrokerSignInError, match="ended"):
        desk.prepare()
    assert len(desk.broker.calls) == before


def test_a_broker_that_does_not_answer_means_no_order():
    desk = make_broker_desk()
    desk.broker.reading = "down"
    codes = set(refused(desk).codes)
    assert {"ACCOUNT_CONNECTED", "RISK_VENUE_CONNECTION"} <= codes


def test_a_market_that_the_rules_do_not_clearly_allow_is_blocked_for_real_money():
    desk = make_broker_desk(authorize=False)
    desk.desk.history("SPY", 500.0)
    desk.desk.price("SPY", 500.0, 500.1)
    desk.authorize(symbols=("SPY",))
    error = refused(desk, instrument="SPY", stop=490.0)
    assert {"ROUTE_ELIGIBLE", "INSTRUMENT_MAPPED"} <= set(error.codes)
    assert "qualified person" in error.message


def test_another_jurisdiction_is_blocked_until_its_rules_are_assessed():
    desk = make_broker_desk()
    desk.desk.authority.jurisdiction = "DE"
    assert "ROUTE_ELIGIBLE" in refused(desk).codes


def test_someone_elses_account_does_not_exist():
    desk = make_broker_desk()
    add_user(desk.desk.db, "other")
    with pytest.raises(NotFoundError):
        desk.gateway.prepare("other", desk.order())
    prepared = desk.prepare()
    for call in (
        lambda: desk.gateway.confirm("other", prepared["id"], prepared["digest"]),
        lambda: desk.gateway.cancel("other", prepared["id"]),
        lambda: desk.gateway.detail("other", prepared["id"]),
        lambda: desk.gateway.change("other", prepared["id"], limit=1000.0),
        lambda: desk.gateway.resolve("other", prepared["id"], found=False),
    ):
        with pytest.raises(NotFoundError):
            call()
    assert desk.gateway.listed("other") == []


# B. Is this the order that was meant, at a sensible price? ------------------------------------------------


@pytest.mark.parametrize(
    ("order", "code"),
    [
        ({"quantity": 10.5}, "QUANTITY_VALID"),
        ({"order_type": OrderType.LIMIT, "limit_price": 1000.03}, "PRICE_ON_TICK"),
        ({"stop": 980.02}, "PRICE_ON_TICK"),
        ({"order_type": OrderType.LIMIT, "limit_price": 1020.0}, "PRICE_COLLAR"),
        ({"order_type": OrderType.LIMIT, "limit_price": 700.0, "stop": 690.0}, "PRICE_COLLAR"),
        ({"order_type": OrderType.STOP, "stop_price": 990.0}, "PRICE_COLLAR"),
        ({"order_type": OrderType.STOP, "stop_price": 1010.0, "limit_price": 1040.0}, "PRICE_COLLAR"),
        ({"order_type": OrderType.STOP, "stop_price": 1010.0, "limit_price": 1005.0}, "PRICE_COLLAR"),
        ({"time_in_force": "GTC"}, "ORDER_TYPE_SUPPORTED"),
    ],
)
def test_an_order_that_does_not_fit_the_instrument_or_the_market_is_refused(order, code):
    assert code in refused(make_broker_desk(), **order).codes


def test_a_market_order_leaves_with_a_limit_at_the_edge_of_its_band():
    desk = make_broker_desk()
    prepared = desk.prepare()
    assert (prepared["order_type"], prepared["asked_type"]) == ("LIMIT", "MARKET")
    assert Decimal(prepared["limit_price"]) == Decimal("1005.10")
    desk.confirm(prepared)
    sent = next(iter(desk.broker.orders.values()))
    assert sent["order_type"] == "LIMIT" and sent["price"] == 1005.1 and sent["tag"] == prepared["our_reference"]


def test_a_stop_order_leaves_with_a_limit_just_past_its_trigger():
    desk = make_broker_desk()
    desk.broker.policy = "open"
    done = desk.buy(order_type=OrderType.STOP, stop_price=1010.0)
    assert Decimal(done["limit_price"]) == Decimal("1015.0") and done["state"] == "working"
    sent = next(iter(desk.broker.orders.values()))
    assert (sent["order_type"], sent["trigger_price"], sent["price"]) == ("SL", 1010.0, 1015.0)


def test_the_exchanges_price_band_for_the_day_is_kept():
    desk = make_broker_desk()
    desk.broker.limits = (900.0, 1002.0)
    prepared = desk.prepare()
    assert Decimal(prepared["limit_price"]) == Decimal("1002.0")
    codes = refused(desk, order_type=OrderType.LIMIT, limit_price=1003.0).codes
    assert codes == ["CIRCUIT_LIMITS"]


def test_a_closed_market_takes_no_order():
    desk = make_broker_desk()
    desk.desk.clock.now -= timedelta(hours=3)
    desk.desk.market.clear_cache()
    assert "SESSION_OPEN" in refused(desk).codes


def test_an_old_price_is_not_used():
    desk = make_broker_desk()
    desk.broker.quote_age = 300
    error = refused(desk)
    assert {"PRICE_FRESH", "RISK_FRESH_DATA"} <= set(error.codes) and "300 seconds old" in error.message


def test_two_sources_that_disagree_stop_the_order():
    desk = make_broker_desk()
    desk.price(1000.0, 1000.1, broker=(1030.0, 1030.1))
    assert "PRICE_AGREES" in refused(desk, stop=1000.0).codes


def test_a_delayed_price_is_not_good_enough_for_real_money():
    desk = make_broker_desk()
    adapter = desk.trading.accounts._adapter(desk.account())
    adapter.capabilities -= {c for c in adapter.capabilities if c.value == "quotes"}
    desk.desk.provider.capabilities = desk.desk.provider.capabilities.__class__(
        **{**desk.desk.provider.capabilities.__dict__, "data_class": DataClass.DELAYED}
    )
    desk.price(999.9, 1000.1)
    error = refused(desk)
    assert "PRICE_ENTITLED" in error.codes and "live price that you are entitled to" in error.message


def test_no_price_at_all_means_no_order():
    desk = make_broker_desk()
    desk.broker.prices.clear()
    desk.desk.provider.prices.clear()
    desk.desk.provider.series.clear()
    desk.desk.market.clear_cache()
    codes = set(refused(desk).codes)
    assert {"PRICE_FRESH", "PRICE_ENTITLED", "PRICE_AGREES", "PRICE_COLLAR", "RISK_CAN_BE_MEASURED"} <= codes


def test_the_same_order_twice_in_a_moment_is_a_double_click():
    desk = make_broker_desk()
    desk.buy()
    with pytest.raises(OrderRefusedError) as found:
        desk.prepare()
    assert "NOT_A_DUPLICATE" in found.value.codes and desk.broker.sent("POST") == 1


def test_more_than_is_held_cannot_be_sold_and_nothing_can_be_sold_short():
    desk = make_broker_desk()
    error = refused(desk, quantity=5, stop=None, side=OrderSide.SELL)
    assert "HOLDINGS_COVER_SALE" in error.codes and "selling it short is not possible" in error.message
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    error = refused(desk, quantity=12, stop=None, side=OrderSide.SELL)
    assert "HOLDINGS_COVER_SALE" in error.codes and "at most 10" in error.message


def test_shares_that_another_open_order_is_selling_cannot_be_sold_again():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    desk.broker.policy = "open"
    first = desk.confirm(desk.gateway.prepare(USER, desk.sell(6, order_type=OrderType.LIMIT, limit_price=1010.0)))
    assert first["state"] == "working" and first["reduces"]
    desk.wait(10)
    with pytest.raises(OrderRefusedError, match="at most 4"):
        desk.gateway.prepare(USER, desk.sell(5))


def test_a_closing_order_cannot_carry_a_stop_of_its_own():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    error = refused(desk, quantity=5, stop=1010.0, side=OrderSide.SELL)
    assert error.codes == ["ORDER_TYPE_SUPPORTED"] and "Leave them empty" in error.message


def test_an_order_with_an_end_time_or_a_time_without_a_zone_is_not_understood():
    desk = make_broker_desk()
    with pytest.raises(InvalidRequestError, match="end with the day"):
        desk.prepare(expires_at=desk.desk.clock.now + timedelta(hours=1))
    with pytest.raises(InvalidRequestError, match="time zone"):
        desk.prepare(signal_timestamp=desk.desk.clock.now.replace(tzinfo=None))


# C. Does it stay within the limits? -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("order", "code"),
    [
        ({"stop": None}, "RISK_STOP_LOSS"),
        ({"stop": 1010.0}, "RISK_STOP_LOSS"),
        ({"take_profit": 990.0}, "RISK_TAKE_PROFIT"),
    ],
)
def test_the_independent_risk_authority_has_its_say(order, code):
    assert code in refused(make_broker_desk(), **order).codes


def test_a_persons_own_limits_apply_to_real_orders():
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_order_value=Decimal(50_000), max_quantity=Decimal(50))
    with desk.desk.db.session() as db:
        db.add(RiskSettingsRecord(user_id=USER, limits_json={"max_symbol_exposure_pct": 0.02}))
    error = refused(desk, quantity=30)
    assert error.codes == ["RISK_CONCENTRATION"]


def test_what_is_held_at_the_broker_counts_towards_the_limits():
    desk = make_broker_desk()
    desk.broker.cash = Decimal(700_000)
    desk.broker.holdings[KEY] = (295, 1000.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=True)
    assert refused(desk).codes == ["RISK_CONCENTRATION"]


def test_a_holding_without_a_price_makes_the_account_value_unknown():
    desk = make_broker_desk()
    desk.broker.holdings["NSE_EQ|INE000000000"] = (5, 0.0)
    original = desk.broker._row
    desk.broker._row = lambda key, *row: original(key, *row) | ({} if key == KEY else {"last_price": None})
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    codes = refused(desk).codes
    assert "RISK_ACCOUNT_VALUE" in codes and "RISK_VALID_NUMBERS" in codes


def test_an_order_needs_enough_free_money():
    desk = make_broker_desk()
    desk.broker.cash = Decimal(9_000)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=True)
    error = refused(desk)
    assert "ENOUGH_MONEY" in error.codes and "only 9,000.00 is free" in error.message


def test_todays_loss_stops_new_positions_but_never_a_sale():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 1000.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=True)
    desk.broker.cash = Decimal(890_000)
    error = refused(desk)
    assert {"RISK_DAILY_LOSS", "RISK_DRAWDOWN"} <= set(error.codes)
    sale = desk.confirm(desk.gateway.prepare(USER, desk.sell(10)))
    assert sale["state"] == "filled"


def test_losing_sales_in_a_row_pause_new_positions():
    desk = make_broker_desk(authorize=False)
    desk.authorize(max_orders=30, max_day_value=Decimal(200_000))
    desk.broker.holdings[KEY] = (10, 1100.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=True)
    for _ in range(5):
        desk.wait(10)
        assert desk.confirm(desk.gateway.prepare(USER, desk.sell(1)))["state"] == "filled"
    desk.wait(10)
    with pytest.raises(OrderRefusedError) as found:
        desk.prepare()
    assert found.value.codes == ["RISK_LOSING_STREAK"]


# A strategy needs its paper trial ---------------------------------------------------------------------------


def test_real_money_follows_a_named_strategy_only_after_its_paper_trial():
    desk = make_broker_desk()
    error = refused(desk, strategy_tag="trend")
    assert error.codes == ["STRATEGY_PROVEN"] and "not one of your saved strategies" in error.message
    desk.prove("trend", status="running")
    assert "still running" in refused(desk, strategy_tag="trend").message
    desk.prove("other", instrument="TCS.NS")
    assert "no paper trial on RELIANCE.NS" in refused(desk, strategy_tag="other").message
    desk.prove("late", checked_at=desk.desk.clock() - timedelta(days=8))
    assert "not been followed lately" in refused(desk, strategy_tag="late").message
    desk.prove("good")
    prepared = desk.prepare(strategy_tag="good")
    assert prepared["state"] == "draft"
    passed = {c["code"]: c for c in prepared["checks"]}["STRATEGY_PROVEN"]
    assert passed["passed"] and "passed its paper trial" in passed["detail"]


def test_a_strategy_that_loses_its_place_before_the_confirmation_is_refused():
    desk = make_broker_desk()
    desk.prove("good")
    prepared = desk.prepare(strategy_tag="good")
    with desk.desk.db.session() as db:
        db.get_one(StrategyTrialRecord, "trl_good").status = "withdrawn"
    with pytest.raises(OrderRefusedError) as found:
        desk.confirm(prepared)
    assert found.value.codes == ["STRATEGY_PROVEN"] and desk.broker.sent("POST") == 0


def test_closing_and_practice_orders_need_no_paper_trial():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    assert desk.confirm(desk.gateway.prepare(USER, desk.sell(10, strategy_tag="unknown")))["state"] == "filled"
    practice = make_broker_desk(authorize=False)
    with practice.desk.db.session() as db:
        db.get_one(BrokerAccountRecord, practice.account_id).environment = "practice"
    assert practice.prepare(strategy_tag="unknown")["state"] == "draft"


# D. Is the account's state known? -------------------------------------------------------------------------


@pytest.mark.parametrize(("scope", "target"), [("all", ""), ("account", "ACCOUNT"), ("strategy", "breakout")])
def test_each_kind_of_emergency_stop_blocks_new_orders(scope, target):
    desk = make_broker_desk()
    desk.gateway.stop(USER, scope, desk.account_id if target == "ACCOUNT" else target, "testing")
    codes = refused(desk, strategy_tag="breakout").codes
    assert "EMERGENCY_STOP" in codes and "RISK_EMERGENCY_STOP" in codes


def test_a_stop_for_one_strategy_leaves_the_others_alone():
    desk = make_broker_desk()
    desk.prove("breakout")
    desk.prove("trend")
    desk.gateway.stop(USER, "strategy", "breakout")
    assert desk.prepare(strategy_tag="trend")["state"] == "draft"


def test_an_administrators_stop_covers_everyone_on_the_server():
    desk = make_broker_desk()
    add_user(desk.desk.db, "admin", "admin")
    desk.gateway.stop("admin", "server", is_admin=True)
    assert "EMERGENCY_STOP" in refused(desk).codes


def test_a_position_can_still_be_closed_while_a_stop_is_on():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (10, 900.0)
    desk.sync.accept_broker_record(USER, desk.account_id, restart_limits=False)
    desk.gateway.stop(USER, "all")
    assert desk.confirm(desk.gateway.prepare(USER, desk.sell(10)))["state"] == "filled"


def test_an_account_that_was_never_compared_takes_no_order():
    desk = make_broker_desk()
    with desk.desk.db.session() as db:
        row = db.get_one(BrokerAccountRecord, desk.account_id)
        row.last_synced_at, row.reconciled = None, False
    assert "RECORDS_AGREE" in refused(desk).codes


def test_a_difference_with_the_brokers_record_blocks_new_orders():
    desk = make_broker_desk()
    desk.broker.holdings[KEY] = (7, 900.0)
    report = desk.sync.sync(desk.account())
    assert report.differences == ["RELIANCE.NS: the broker shows 7, and this application expects 0."]
    error = refused(desk)
    assert "RECORDS_AGREE" in error.codes and "expects 0" in error.message


# The two steps --------------------------------------------------------------------------------------------


def test_every_check_runs_again_when_the_order_is_confirmed():
    desk = make_broker_desk()
    prepared = desk.prepare()
    desk.gateway.stop(USER, "all")
    with pytest.raises(OrderRefusedError) as found:
        desk.confirm(prepared)
    assert "EMERGENCY_STOP" in found.value.codes and desk.broker.sent("POST") == 0
    assert desk.gateway.detail(USER, prepared["id"])["state"] == "refused"


def test_a_price_that_moved_away_means_looking_again():
    desk = make_broker_desk()
    prepared = desk.prepare()
    desk.price(1007.0, 1007.2)
    with pytest.raises(OrderRefusedError, match="moved past the limit"):
        desk.confirm(prepared)
    assert desk.broker.sent("POST") == 0


def test_only_the_order_that_was_shown_can_be_confirmed():
    desk = make_broker_desk()
    prepared = desk.prepare()
    with pytest.raises(ConflictError, match="not the order that was shown"):
        desk.gateway.confirm(USER, prepared["id"], "0" * 64)
    with desk.desk.db.session() as db:
        db.get_one(OrderIntentRecord, prepared["id"]).quantity = Decimal(15)
    with pytest.raises(ConflictError, match="not the order that was shown"):
        desk.confirm(prepared)
    assert desk.broker.sent("POST") == 0


def test_a_prepared_order_does_not_wait_for_ever():
    desk = make_broker_desk()
    prepared = desk.prepare()
    desk.wait(301)
    with pytest.raises(ConflictError, match="not confirmed in time"):
        desk.confirm(prepared)
    assert desk.gateway.detail(USER, prepared["id"])["state"] == "withdrawn" and desk.broker.sent("POST") == 0


def test_a_withdrawn_or_refused_order_cannot_be_confirmed_later():
    desk = make_broker_desk()
    prepared = desk.prepare()
    assert desk.gateway.cancel(USER, prepared["id"])["state"] == "withdrawn"
    with pytest.raises(ConflictError, match="withdrawn"):
        desk.confirm(prepared)
    assert desk.broker.sent("POST") == 0 and desk.broker.sent("DELETE") == 0


def test_the_same_key_is_the_same_order_and_never_a_different_one():
    desk = make_broker_desk()
    request = desk.order()
    first = desk.gateway.prepare(USER, request)
    assert desk.gateway.prepare(USER, request)["id"] == first["id"]
    with pytest.raises(ConflictError, match="already used for a different order"):
        desk.gateway.prepare(USER, request.model_copy(update={"quantity_lots": 11.0}))
    refused_request = desk.order(stop=None)
    for _ in range(2):
        with pytest.raises(OrderRefusedError):
            desk.gateway.prepare(USER, refused_request)
    assert len(desk.gateway.listed(USER)) == 2


def test_an_unlisted_instrument_is_named_in_the_refusal():
    desk = make_broker_desk()
    desk.desk.history("BTCUSDT", 60_000.0)
    desk.desk.price("BTCUSDT", 60_000.0)
    error = refused(desk, instrument="BTCUSDT", quantity=0.001, stop=58_000.0)
    assert "INSTRUMENT_MAPPED" in error.codes and "not for BTCUSDT" in error.message
