"""The owner's permission to trade real money: how it is given, how far it reaches, and everything that ends it."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from core.contracts.broker import AccountMode, Environment, OrderTicket
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import (
    BrokerRejectedError,
    BrokerSignInError,
    ConflictError,
    InvalidRequestError,
    LiveTradingDisabledError,
    NotFoundError,
    PermissionDeniedError,
)
from infrastructure.database.models import BrokerAccountRecord
from services.brokers.accounts import MAX_ACCOUNTS
from services.brokers.permits import PermitOffice
from services.execution.gateway.authorizations import PROOF, LiveBounds
from tests.support.broker import KEY, RELIANCE, SECRET, TOKEN, make_broker_desk
from tests.support.database import add_user
from tests.support.trading import USER

BOUNDS = LiveBounds(Decimal(10_000), Decimal(25_000), 5, Decimal(10), (RELIANCE,))
CALLBACK = "http://127.0.0.1:8000/brokers/callback"


def mode(desk) -> AccountMode:
    with desk.desk.db.read_session() as db:
        return desk.trading.authorizations.mode(db, db.get_one(BrokerAccountRecord, desk.account_id))


def described(desk):
    with desk.desk.db.read_session() as db:
        return desk.trading.authorizations.describe(db, db.get_one(BrokerAccountRecord, desk.account_id))


def sign_in(desk, account_id: str, code: str = "again"):
    accounts = desk.trading.accounts
    state = httpx.URL(accounts.begin_sign_in(USER, account_id, CALLBACK)).params["state"]
    return accounts.finish_sign_in(USER, state, {"code": code})


# Giving ---------------------------------------------------------------------------------------------------


def test_the_permission_makes_the_account_a_trading_account_and_says_what_it_covers():
    desk = make_broker_desk(authorize=False)
    assert mode(desk) is AccountMode.LIVE_READ_ONLY and described(desk) is None
    desk.authorize()
    assert mode(desk) is AccountMode.LIVE_TRADING
    found = described(desk)
    assert found["active"] and found["bounds"]["symbols"] == [RELIANCE] and found["orders_used"] == 0
    desk.buy()
    assert (described(desk)["orders_used"], described(desk)["value_used"]) == (1, "10051.00")


@pytest.mark.parametrize("phrase", ["", "trade real money", "TRADE REAL MONEY!", "yes"])
def test_the_sentence_has_to_be_typed_exactly(phrase):
    desk = make_broker_desk(authorize=False)
    with pytest.raises(InvalidRequestError, match="Type TRADE REAL MONEY exactly"):
        desk.trading.authorizations.grant(USER, desk.account_id, BOUNDS, phrase, PROOF)
    assert mode(desk) is AccountMode.LIVE_READ_ONLY


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"max_order_value": Decimal(0)}, "largest order"),
        ({"max_order_value": Decimal(60_000)}, "at most 50,000.00"),
        ({"max_day_value": Decimal(9_000)}, "at least the largest order"),
        ({"max_day_value": Decimal(300_000)}, "at most 200,000.00"),
        ({"max_orders": 0}, "1 to 50 orders"),
        ({"max_orders": 51}, "1 to 50 orders"),
        ({"max_quantity": Decimal(0)}, "largest quantity"),
        ({"hours": 13}, "at most|to 12 hours"),
        ({"hours": 0.1}, "quarter of an hour"),
        ({"symbols": ()}, "1 to 20 instruments"),
        ({"symbols": tuple(f"SHARE{i}.NS" for i in range(21))}, "1 to 20 instruments"),
        ({"sides": ()}, "buying, selling"),
        ({"sides": ("HOLD",)}, "buying, selling"),
    ],
)
def test_a_permission_has_narrow_bounds(change, says):
    desk = make_broker_desk(authorize=False)
    with pytest.raises(InvalidRequestError, match=says):
        desk.authorize(**change)
    assert mode(desk) is AccountMode.LIVE_READ_ONLY


def test_nothing_can_be_authorized_while_the_operator_has_not_allowed_it():
    desk = make_broker_desk(authorize=False, live_trading_enabled=False)
    with pytest.raises(LiveTradingDisabledError, match="APEX_LIVE_TRADING_ENABLED"):
        desk.authorize()


def test_nothing_can_be_authorized_while_a_stop_is_on_or_the_records_disagree():
    desk = make_broker_desk(authorize=False)
    stop = desk.gateway.stop(USER, "all")
    with pytest.raises(LiveTradingDisabledError, match="emergency stop"):
        desk.authorize()
    desk.trading.switches.clear(USER, stop.id)
    desk.broker.holdings[KEY] = (3, 900.0)
    desk.sync.sync(desk.account())
    with pytest.raises(LiveTradingDisabledError, match="agree with the broker"):
        desk.authorize()


def test_a_practice_account_needs_no_permission_and_gets_none():
    desk = make_broker_desk(authorize=False)
    with desk.desk.db.session() as db:
        db.get_one(BrokerAccountRecord, desk.account_id).environment = "practice"
    with pytest.raises(LiveTradingDisabledError, match="practice account"):
        desk.authorize()
    assert mode(desk) is AccountMode.PRACTICE


# Ending ---------------------------------------------------------------------------------------------------


def test_the_owner_can_end_it_at_any_moment():
    desk = make_broker_desk()
    desk.trading.authorizations.end(USER, desk.account_id)
    assert mode(desk) is AccountMode.LIVE_READ_ONLY and described(desk)["ended_because"] == "you ended it"
    with pytest.raises(NotFoundError):
        desk.trading.authorizations.end(USER, desk.account_id)


@pytest.mark.parametrize(
    ("event", "because"),
    [
        (lambda d: d.restart(), "the program was restarted"),
        (lambda d: d.restart("first-run", version="99.0.0"), "the program was updated"),
        (lambda d: d.restart("first-run", live_trading_enabled=False), "switched off in the settings file"),
        (lambda d: d.wait(4 * 3600 + 1), "its time was up"),
        (lambda d: sign_in(d, d.account_id), "signed in to again"),
        (lambda d: d.authorize(), None),
    ],
)
def test_everything_that_changes_the_situation_ends_it(event, because):
    desk = make_broker_desk()
    event(desk)
    found = described(desk)
    if because is None:
        assert found["active"]
    else:
        assert not found["active"] and because in found["ended_because"]
        assert mode(desk) is AccountMode.LIVE_READ_ONLY


def test_a_program_that_starts_again_never_continues_to_trade_by_itself():
    desk = make_broker_desk()
    prepared = desk.prepare()
    desk.restart()
    with pytest.raises(Exception, match="read-only mode"):
        desk.confirm(prepared)
    assert desk.broker.sent("POST") == 0


# Accounts -------------------------------------------------------------------------------------------------


def test_keys_are_stored_encrypted_and_tied_to_their_account():
    desk = make_broker_desk()
    row = desk.account()
    assert row.credentials_blob is not None
    for text in (TOKEN, SECRET, "4XAB12"):
        assert text.encode() not in row.credentials_blob
        assert text not in repr({c.name: getattr(row, c.name) for c in row.__table__.columns if c.name != "x"})
    assert row.account_hint == "…AB12" and len(row.account_hash) == 64
    row.id = "brk_another"
    with pytest.raises(Exception, match=".*"):
        desk.trading.accounts._open(row)


def test_a_sign_in_belongs_to_the_person_and_the_account_it_was_started_for():
    desk = make_broker_desk()
    accounts = desk.trading.accounts
    add_user(desk.desk.db, "other")
    state = httpx.URL(accounts.begin_sign_in(USER, desk.account_id, CALLBACK)).params["state"]
    with pytest.raises(InvalidRequestError, match="started by someone else"):
        accounts.finish_sign_in("other", state, {"code": "x"})
    with pytest.raises(InvalidRequestError, match="not started here"):
        accounts.finish_sign_in(USER, state[:-3] + "abc", {"code": "x"})
    accounts.finish_sign_in(USER, state, {"code": "x"})
    with pytest.raises(ConflictError, match="already used"):
        accounts.finish_sign_in(USER, state, {"code": "x"})


def test_a_sign_in_for_another_account_number_is_refused():
    desk = make_broker_desk()
    desk.broker.user = "9ZZZ99"
    with pytest.raises(ConflictError, match="belongs to another account"):
        sign_in(desk, desk.account_id)
    assert desk.account().account_hint == "…AB12"


def test_the_same_account_is_connected_once():
    desk = make_broker_desk()
    row = desk.trading.accounts.connect(USER, "upstox", Environment.LIVE, {"api_key": "k", "api_secret": "s"})
    with pytest.raises(ConflictError, match="already connected"):
        sign_in(desk, row.id)


def test_a_sandbox_token_that_opens_a_real_account_is_refused():
    desk = make_broker_desk(connect=False)
    with pytest.raises(BrokerRejectedError, match="opens a real Upstox account"):
        desk.trading.accounts.connect(USER, "upstox", Environment.PRACTICE, {"access_token": TOKEN})
    assert desk.trading.overview.accounts(USER) == []


@pytest.mark.parametrize(
    "keys",
    [{}, {"api_key": "k"}, {"api_key": "k", "api_secret": "has space"}, {"api_key": "k", "api_secret": "s", "pin": "1"},
     {"api_key": "k", "api_secret": "x" * 5000}, {"api_key": "k", "api_secret": "späß"}],
)  # fmt: skip
def test_only_the_fields_that_a_broker_uses_are_taken(keys):
    desk = make_broker_desk(connect=False)
    with pytest.raises(InvalidRequestError):
        desk.trading.accounts.connect(USER, "upstox", Environment.LIVE, keys)


def test_a_broker_without_an_adapter_cannot_be_connected():
    desk = make_broker_desk(connect=False)
    with pytest.raises(Exception, match="Groww"):
        desk.trading.accounts.connect(USER, "groww", Environment.LIVE, {"api_key": "k"})


def test_the_number_of_accounts_is_limited():
    desk = make_broker_desk(connect=False)
    for _ in range(MAX_ACCOUNTS):
        desk.trading.accounts.connect(USER, "upstox", Environment.LIVE, {"api_key": "k", "api_secret": "s"})
    with pytest.raises(InvalidRequestError, match="Disconnect one first"):
        desk.trading.accounts.connect(USER, "upstox", Environment.LIVE, {"api_key": "k", "api_secret": "s"})


def test_an_account_with_an_open_order_cannot_be_disconnected_and_a_free_one_forgets_its_keys():
    desk = make_broker_desk()
    desk.broker.policy = "open"
    open_order = desk.buy()
    with pytest.raises(ConflictError, match="not finished"):
        desk.trading.accounts.disconnect(USER, desk.account_id)
    desk.gateway.cancel(USER, open_order["id"])
    desk.trading.accounts.disconnect(USER, desk.account_id)
    assert desk.trading.overview.accounts(USER) == []
    with desk.desk.db.read_session() as db:
        row = db.get_one(BrokerAccountRecord, desk.account_id)
        assert row.credentials_blob is None and row.holdings_json == [] and row.balances_json == {}
    with pytest.raises(NotFoundError):
        desk.account()
    assert desk.gateway.listed(USER)[0]["state"] == "cancelled"


def test_an_account_that_waits_for_its_sign_in_cannot_be_used():
    desk = make_broker_desk(connect=False)
    row = desk.trading.accounts.connect(USER, "upstox", Environment.LIVE, {"api_key": "k", "api_secret": "s"})
    desk.account_id = row.id
    with pytest.raises(BrokerSignInError, match="Sign in to Upstox first"):
        desk.prepare()


# Permits --------------------------------------------------------------------------------------------------


def test_an_adapter_does_nothing_without_the_gateways_permit():
    desk = make_broker_desk()
    adapter = desk.trading.accounts._adapter(desk.account())
    prepared = desk.prepare()
    office = desk.trading.gateway._office
    ticket = OrderTicket("AQ1", RELIANCE, KEY, OrderSide.BUY, Decimal(1), OrderType.LIMIT, Decimal(1000), None, "DAY",
                         "delivery")  # fmt: skip
    with pytest.raises(PermissionDeniedError, match="needs a permit"):
        adapter.place(ticket, None)
    permit = office.issue("place", desk.account_id, prepared["id"], ticket)
    bigger = OrderTicket(**{**ticket.__dict__, "quantity": Decimal(100)})
    with pytest.raises(PermissionDeniedError, match="changed after it was approved"):
        adapter.place(bigger, permit)
    with pytest.raises(PermissionDeniedError, match="for something else"):
        adapter.cancel("123", permit)
    adapter.place(ticket, permit)
    with pytest.raises(PermissionDeniedError, match="already used"):
        adapter.place(ticket, permit)
    late = office.issue("place", desk.account_id, prepared["id"], ticket)
    desk.wait(16)
    with pytest.raises(PermissionDeniedError, match="expired"):
        adapter.place(ticket, late)
    forged = PermitOffice(desk.desk.clock).issue("place", desk.account_id, prepared["id"], ticket)
    with pytest.raises(PermissionDeniedError, match="not made by the order gateway"):
        adapter.place(ticket, forged)
    assert desk.broker.sent("POST") == 1
