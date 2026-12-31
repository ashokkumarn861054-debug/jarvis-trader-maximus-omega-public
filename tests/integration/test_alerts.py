"""Alerts: they fire when they should, once, for their owner, and say so when they cannot be checked."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts.market import Timeframe
from core.exceptions import InvalidRequestError, NotFoundError
from services.monitoring import monitor as module
from services.monitoring.monitor import CONDITIONS, MonitoringService
from services.monitoring.notifications import NotificationCenter
from tests.support.database import add_user
from tests.support.market import NSE_OPEN
from tests.support.trading import USER, make_desk, utc

SYMBOL = "RELIANCE.NS"


@pytest.fixture
def desk():
    desk = make_desk()
    desk.price(SYMBOL, 999.95, 1000.05)
    desk.history(SYMBOL, 1000.0)
    return desk


@pytest.fixture
def alerts(desk):
    return MonitoringService(desk.db, desk.market, clock=desk.clock)


def step(desk, minutes=1, price=None):
    desk.clock.advance(minutes=minutes)
    if price is not None:
        desk.price(SYMBOL, price)


def test_a_price_alert_fires_once_and_records_it(desk, alerts):
    rule = alerts.create_rule(USER, "reliance.ns", "price_above", 1010.0)
    assert rule.instrument == SYMBOL and alerts.evaluate() == []
    step(desk, price=1012.0)
    fired = alerts.evaluate()
    assert len(fired) == 1 and fired[0].severity == "alert" and "1,012" in fired[0].message
    assert alerts.evaluate() == []
    stored = alerts.list_rules(USER)[0]
    assert stored.triggered and not stored.is_active and stored.triggered_at == desk.clock.now
    with desk.db.read_session() as db:
        assert desk.db.verify_audit(db).valid


def test_a_spike_between_two_checks_is_not_missed(desk, alerts):
    alerts.create_rule(USER, SYMBOL, "price_below", 980.0)
    alerts.evaluate()
    desk.flat_bars(SYMBOL, NSE_OPEN, NSE_OPEN + timedelta(minutes=10), 1000.0)
    desk.bar(SYMBOL, NSE_OPEN + timedelta(minutes=10), 1000, 1000, 975, 999)
    desk.flat_bars(SYMBOL, NSE_OPEN + timedelta(minutes=11), NSE_OPEN + timedelta(minutes=30), 1000.0)
    step(desk, 30, price=1000.0)
    message = alerts.evaluate()[0].message
    assert "fell to 975.00" in message and "05:40" in message and "now 1,000" in message


def test_prices_from_before_the_alert_do_not_fire_it(desk, alerts):
    desk.bar(SYMBOL, NSE_OPEN - timedelta(minutes=1), 1000, 1050, 1000, 1000)
    alerts.create_rule(USER, SYMBOL, "price_above", 1040.0)
    step(desk, 1, price=1000.0)
    assert alerts.evaluate() == []


@pytest.mark.parametrize(
    ("kind", "target", "price", "fires"),
    [
        ("stop_loss_hit", 990.0, 985.0, True),
        ("stop_loss_hit", 1010.0, 985.0, False),  # a short trade's stop is above the price
        ("stop_loss_hit", 1010.0, 1015.0, True),
        ("take_profit_hit", 1020.0, 1025.0, True),
        ("take_profit_hit", 980.0, 975.0, True),
        ("take_profit_hit", 980.0, 1025.0, False),
        ("invalidation", 995.0, 990.0, True),
    ],
)
def test_trade_levels_work_for_long_and_short_trades(desk, alerts, kind, target, price, fires):
    alerts.create_rule(USER, SYMBOL, kind, target)
    step(desk, price=price)
    assert bool(alerts.evaluate()) is fires


def test_percent_moves_are_measured_from_the_last_close(desk, alerts):
    alerts.create_rule(USER, SYMBOL, "rise_percent", 3.0)
    alerts.create_rule(USER, SYMBOL, "fall_percent", 3.0)
    step(desk, price=1029.0)
    assert alerts.evaluate() == []
    step(desk, price=1031.0)
    assert "+3.1" in alerts.evaluate()[0].message
    step(desk, price=968.0)
    assert "-3.2" in alerts.evaluate()[0].message


def hourly(desk, closes, *, last_volume=1000.0):
    """Hourly bars whose last one has just closed."""
    calendar = desk.market.resolve(SYMBOL).calendar
    starts = []
    day = desk.clock.now.date()
    while len(starts) < len(closes):
        session = calendar.session(day)
        if session is not None:
            hours = [session.open + timedelta(hours=h) for h in range(6)]
            starts = [h for h in hours if h + timedelta(hours=1) <= desk.clock.now] + starts
        day -= timedelta(days=1)
    starts = starts[-len(closes) :]
    for i, (start, close) in enumerate(zip(starts, closes, strict=True)):
        before = closes[i - 1] if i else close
        volume = last_volume if i == len(closes) - 1 else 1000.0
        desk.bar(
            SYMBOL, start, before, max(before, close), min(before, close), close,
            timeframe=Timeframe.H1, volume=volume,
        )  # fmt: skip


@pytest.mark.parametrize(
    ("kind", "target", "tail", "volume"),
    [
        ("rsi_above", 70, [100 + i for i in range(1, 12)], 1000),
        ("rsi_below", 30, [100 - i for i in range(1, 12)], 1000),
        ("average_cross_up", 20, [99, 98, 97, 103], 1000),
        ("average_cross_down", 20, [101, 102, 103, 97], 1000),
        ("volume_spike", 3, [100], 5000),
        ("new_high", 20, [100, 100, 104], 1000),
        ("new_low", 20, [100, 100, 96], 1000),
    ],
)
def test_indicator_alerts(kind, target, tail, volume):
    desk = make_desk(now=utc(2026, 6, 10, 7, 45))
    desk.price(SYMBOL, 100.0)
    alerts = MonitoringService(desk.db, desk.market, clock=desk.clock)
    alerts.create_rule(USER, SYMBOL, kind, target)
    calm = [100.0 + (0.5 if i % 2 else -0.5) for i in range(130)]
    hourly(desk, calm)
    assert alerts.evaluate() == [], "a quiet market must not fire anything"
    desk.clock.advance(hours=1)
    hourly(desk, calm + [float(v) for v in tail], last_volume=float(volume))
    fired = alerts.evaluate()
    assert len(fired) == 1 and "08:45" not in fired[0].message


def test_a_bar_that_closed_before_the_alert_was_made_does_not_count():
    desk = make_desk(now=utc(2026, 6, 10, 7, 50))
    desk.price(SYMBOL, 100.0)
    hourly(desk, [100.0] * 60 + [110.0])
    alerts = MonitoringService(desk.db, desk.market, clock=desk.clock)
    alerts.create_rule(USER, SYMBOL, "new_high", 20)
    assert alerts.evaluate() == []


def test_failures_are_kept_on_the_alert_and_reported_once(desk, alerts):
    """The old release added a notification at every failed check, which was thousands a day."""
    alerts.create_rule(USER, SYMBOL, "price_above", 1010.0)
    desk.provider.prices.clear()
    desk.provider.series.clear()
    desk.market.clear_cache()
    sent = []
    for _ in range(30):
        desk.clock.advance(minutes=5)
        sent += alerts.evaluate()
    assert len(sent) == 1 and sent[0].severity == "warning" and "not working" in sent[0].title
    rule = alerts.list_rules(USER)[0]
    assert rule.last_error and rule.failing_since and rule.last_checked_at is None and rule.is_active
    desk.price(SYMBOL, 1000.0)
    assert alerts.evaluate() == [] and alerts.list_rules(USER)[0].last_error is None


def test_one_user_cannot_check_or_delete_anothers_alerts(desk, alerts):
    add_user(desk.db, "user_2")
    mine = alerts.create_rule(USER, SYMBOL, "price_above", 1010.0)
    alerts.create_rule("user_2", SYMBOL, "price_above", 1011.0)
    step(desk, price=1020.0)
    assert {n.user_id for n in alerts.evaluate("user_2")} == {"user_2"}
    with pytest.raises(NotFoundError):
        alerts.delete_rule("user_2", mine.id)
    assert {n.user_id for n in alerts.evaluate()} == {USER}
    alerts.delete_rule(USER, mine.id)
    assert alerts.list_rules(USER) == []


def test_many_alerts_on_one_symbol_cost_one_price_request(desk, alerts, monkeypatch):
    for i in range(20):
        alerts.create_rule(USER, SYMBOL, "price_above", 1010.0 + i)
    calls = []
    original = desk.market.get_quote
    monkeypatch.setattr(desk.market, "get_quote", lambda *a, **k: calls.append(a) or original(*a, **k))
    alerts.evaluate()
    assert len(calls) == 1


def test_bad_rules_are_refused(desk, alerts, monkeypatch):
    for kind, target in (
        ("price_sideways", 1.0),
        ("rsi_above", 150.0),
        ("average_cross_up", 1.0),
        ("price_above", 0.0),
    ):
        with pytest.raises(InvalidRequestError):
            alerts.create_rule(USER, SYMBOL, kind, target)
    monkeypatch.setattr(module, "MAX_ACTIVE_RULES", 1)
    alerts.create_rule(USER, SYMBOL, "price_above", 1010.0)
    with pytest.raises(InvalidRequestError, match="active alerts"):
        alerts.create_rule(USER, SYMBOL, "price_above", 1011.0)
    assert all(c.as_dict()["title"] for c in CONDITIONS.values())


def test_a_rule_can_be_made_while_prices_are_unavailable(desk, alerts):
    desk.provider.prices.clear()
    desk.provider.series.clear()
    desk.market.clear_cache()
    assert alerts.create_rule(USER, SYMBOL, "take_profit_hit", 1100.0).direction == 1
    assert alerts.create_rule(USER, SYMBOL, "stop_loss_hit", 900.0).direction == -1


def test_notification_inbox(desk, alerts):
    inbox = NotificationCenter(desk.db)
    for target in (1001.0, 1002.0, 1003.0):
        alerts.create_rule(USER, SYMBOL, "price_above", target)
    step(desk, price=1020.0)
    alerts.evaluate()
    first = inbox.recent(USER)
    assert len(first) == 3 and inbox.unread_count(USER) == 3
    assert inbox.mark_read("user_2") == 0 and inbox.mark_read(USER, [first[0].id]) == 1
    assert len(inbox.recent(USER, unread_only=True)) == 2
    assert inbox.mark_read(USER) == 2 and inbox.unread_count(USER) == 0
