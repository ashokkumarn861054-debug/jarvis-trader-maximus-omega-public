"""The routes the other API tests do not call: markets, research, stored data, alerts, orders, and system."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import numpy as np
import pytest

from core.contracts.market import OrderBookSnapshot, TradePrint
from core.contracts.vocabulary import Timeframe
from infrastructure.database.models import ExperimentRecord
from tests.support.server import SHARE, Person, Server, running_server

OTHERS = ("TCS.NS", "INFY.NS")


def _walk(seed: int, start: float, bars: int = 400) -> list[float]:
    steps = np.random.default_rng(seed).normal(0.0003, 0.012, bars)
    return [float(v) for v in start * np.exp(np.cumsum(steps))]


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    with running_server(tmp_path_factory.mktemp("routes")) as running:
        for seed, symbol in enumerate(OTHERS, start=1):
            running.provider.set_closes(symbol, Timeframe.D1, _walk(seed, 1500.0), volume=1_000_000.0)
        for seed, symbol in enumerate(("BTCUSD", "ETHUSD"), start=5):
            running.provider.set_closes(symbol, Timeframe.D1, _walk(seed, 3000.0), volume=50_000.0)
        yield running


@pytest.fixture(scope="module")
def person(server: Server) -> Person:
    return server.person("rory")


def ok(response):  # type: ignore[no-untyped-def]
    assert response.status_code == 200, f"{response.request.url}: {response.status_code} {response.text[:400]}"
    return response.json()


# Markets ------------------------------------------------------------------------------------------------------


def test_the_instrument_catalogue_and_its_categories(person: Person) -> None:
    categories = ok(person.get("/markets/categories"))
    assert len(categories) == 13 and all(c["title"] and c["category"] for c in categories)
    found = ok(person.get("/markets/instruments?search=reliance"))
    assert [row["symbol"] for row in found][0] == SHARE
    assert all("platform_support" in row for row in found)
    details = ok(person.get(f"/markets/instruments/{SHARE}"))
    assert details["symbol"] == SHARE and details["calendar"]["timezone"] == "Asia/Kolkata"
    assert details["calendar"]["is_open"] is True and details["eligibility"]
    assert person.get("/markets/instruments/NOT_A_SYMBOL").status_code in (400, 404, 422)
    frames = ok(person.get("/markets/timeframes"))
    assert frames, "the list of bar sizes is not empty"


def test_order_book_and_trades_come_only_from_the_exchange(server: Server, person: Person) -> None:
    missing = person.get(f"/markets/orderbook/{SHARE}")
    assert missing.status_code == 503 and "bids" not in missing.json()
    now = server.clock()
    server.provider.books[SHARE] = OrderBookSnapshot(
        SHARE, ((999.9, 40.0), (999.8, 10.0)), ((1000.1, 30.0), (1000.2, 5.0)), server.provider.id, now
    )
    server.provider.trades[SHARE] = [TradePrint("t1", 1000.0, 5.0, now - timedelta(seconds=1), True)]
    book = ok(person.get(f"/markets/orderbook/{SHARE}?depth=1"))
    assert book["bids"] == [[999.9, 40.0]] and book["asks"] == [[1000.1, 30.0]]
    assert book["source"] == server.provider.id
    trades = ok(person.get(f"/markets/trades/{SHARE}"))
    assert [(t["price"], t["quantity"]) for t in trades] == [(1000.0, 5.0)]


# Research -----------------------------------------------------------------------------------------------------


def test_templates_and_rule_language_are_listed(person: Person) -> None:
    templates = ok(person.get("/strategies"))
    assert any(t["strategy_id"] == "ema_crossover" for t in templates)
    assert ok(person.get("/strategies/rule-language"))


def test_comparing_strategies_and_checking_robustness(person: Person) -> None:
    compared = ok(person.post("/strategies/compare", {"instrument": SHARE, "bars": 400}))
    assert compared["instrument"] == SHARE
    robust = ok(person.post("/research/robustness", {"instrument": SHARE, "bars": 400}))
    assert robust["walk_forward"] is not None and robust["verdict"]["summary"]
    assert "trades" not in robust, "only the checks, not the whole back-test"


def test_an_experiment_can_be_repeated_and_give_the_same_answer(person: Person) -> None:
    run = ok(person.post("/research/backtest", {"instrument": SHARE, "bars": 400, "tune": False}))
    listed = ok(person.get("/research/experiments"))
    assert any(e["run_id"] == run["run_id"] for e in listed)
    again = ok(person.post(f"/research/experiments/{run['run_id']}/repeat"))
    assert again["same_result"] is True


def test_saved_strategy_versions_move_only_with_evidence(person: Person) -> None:
    saved = ok(person.post("/strategies/versions", {"name": "steady", "strategy": "ema_crossover", "params": {}}))
    assert saved["stage"] == "draft" and saved["version"] == 1
    unproven = person.put(f"/strategies/versions/{saved['id']}/stage", {"stage": "tested"})
    assert unproven.status_code == 400
    retired = ok(person.put(f"/strategies/versions/{saved['id']}/stage", {"stage": "retired"}))
    assert retired["stage"] == "retired"
    assert [v["name"] for v in ok(person.get("/strategies/versions"))] == ["steady"]


def test_a_paper_trial_is_started_followed_and_stopped(server: Server, person: Person) -> None:
    other = server.person("trial_reader", role="viewer")
    settings = {"fast": 5, "slow": 20}
    saved = ok(person.post("/strategies/versions", {"name": "trial", "strategy": "ema_crossover", "params": settings}))
    with server.container.db.session() as db:
        now = server.clock()
        db.add(
            ExperimentRecord(
                id="exp_trial", user_id=person.user_id, kind="strategy", strategy="ema_crossover", instrument=SHARE,
                timeframe="D1", data_fingerprint="d", config_fingerprint="c", code_version="v", seed=7,
                config_json={"instrument": SHARE, "timeframe": "D1", "config": {}}, is_real_data=True, created_at=now,
                result_json={
                    "settings": saved["settings"], "verdict": {"evidence": "weak", "summary": "It may be luck."},
                    "out_of_sample": {
                        "return_pct": 5.0, "sharpe_ratio": 0.9, "max_drawdown_pct": 8.0, "average_r": 0.2,
                    },
                },
            )
        )  # fmt: skip
    start = f"/strategies/versions/{saved['id']}/trial"
    assert person.post(start, {"experiment_id": "exp_none"}).status_code == 404
    assert other.post(start, {"experiment_id": "exp_trial"}).status_code == 403
    trial = ok(person.post(start, {"experiment_id": "exp_trial"}))
    assert (trial["status"], trial["stage"], trial["days_needed"]) == ("running", "paper", 90)
    assert person.post(start, {"experiment_id": "exp_trial"}).status_code == 409
    assert [t["id"] for t in ok(person.get("/strategies/trials"))] == [trial["id"]]
    assert ok(person.post(f"/strategies/trials/{trial['id']}/follow"))["checked_at"]
    assert ok(person.get(f"/strategies/trials/{trial['id']}"))["finished_trades"] == []
    assert other.get(f"/strategies/trials/{trial['id']}").status_code == 404
    assert person.put(f"/strategies/versions/{saved['id']}/stage", {"stage": "ready"}).status_code == 400
    assert ok(person.post(f"/strategies/trials/{trial['id']}/stop"))["status"] == "stopped"
    assert person.post(f"/strategies/trials/{trial['id']}/follow").status_code == 409


def test_portfolio_weights_back_test_and_pairs(person: Person) -> None:
    names = [SHARE, *OTHERS]
    weights = ok(person.post("/research/portfolio-optimize", {"instruments": names, "bars": 300}))
    assert sum(weights["weights"].values()) == pytest.approx(1.0, abs=1e-6)
    assert set(weights["data"]) == set(names)
    portfolio = ok(person.post("/research/portfolio-backtest", {"instruments": names, "bars": 400}))
    assert portfolio["instruments"] == names
    pair = ok(person.post("/research/pair-backtest", {"first": "BTCUSD", "second": "ETHUSD", "bars": 400}))
    assert pair["instruments"] == ["BTCUSD", "ETHUSD"] and pair["cointegration"]["test"]


def test_simulations_say_what_they_assume(person: Person) -> None:
    results = [1.0, -0.5, 2.0, -1.0, 0.5] * 6
    first = ok(person.post("/research/monte-carlo", {"trade_returns_pct": results, "simulations": 500}))
    again = ok(person.post("/research/monte-carlo", {"trade_returns_pct": results, "simulations": 500}))
    assert first == again, "the same seed gives the same result"
    assert first["initial_capital"] == 100_000.0 and first["final_balance_percentiles"]
    assert person.post("/research/monte-carlo", {"trade_returns_pct": [1.0] * 5}).status_code == 422
    band = ok(person.post("/research/price-range", {"instrument": SHARE, "horizon": 10, "paths": 500}))
    assert band["last_price"] > 0 and band["data"]["source"]
    assert (
        band["method"] == "filtered_bootstrap" and "sized for how much the price swings now" in band["assumptions"][0]
    )
    record = band["track_record"]
    # The test has 400 bars of history, which leaves too few separate periods for a verdict.
    assert 0 < record["held"] <= record["periods"] < 20 and record["verdict"] == "too_few"
    older = {"instrument": SHARE, "horizon": 10, "paths": 500, "method": "block_bootstrap"}
    assert ok(person.post("/research/price-range", older))["percentiles"] != band["percentiles"]
    assert person.post("/research/price-range", {**older, "method": "magic"}).status_code == 400


def test_stress_of_one_position(person: Person) -> None:
    body = {"instrument": SHARE, "position_lots": 100, "account_equity": 1_000_000.0}
    result = ok(person.post("/research/stress-test", body))
    assert result["currency"] == "INR" and result["position_value"] > 0
    assert person.post("/research/stress-test", {**body, "account_equity": 0}).status_code == 422


def test_comparing_two_currencies_from_figures_you_enter(person: Person) -> None:
    body = {
        "instrument": "EURUSD",
        "base_macro": {"currency": "EUR", "policy_rate_pct": 2.0, "cpi_yoy_pct": 2.2, "gdp_yoy_pct": 1.1},
        "quote_macro": {"currency": "USD", "policy_rate_pct": 4.0, "cpi_yoy_pct": 2.9, "gdp_yoy_pct": 2.3},
    }
    result = ok(person.post("/research/fundamentals", body))
    assert result["instrument"] == "EURUSD"
    wrong_way_round = {**body, "base_macro": body["quote_macro"], "quote_macro": body["base_macro"]}
    assert person.post("/research/fundamentals", wrong_way_round).status_code == 400
    assert person.post("/research/fundamentals", {**body, "instrument": SHARE}).status_code == 400


# Stored data ----------------------------------------------------------------------------------------------


def test_history_can_be_stored_imported_and_removed(person: Person) -> None:
    stored = ok(person.post("/data/backfill", {"instrument": "TCS.NS", "bars": 100}))
    assert stored["symbol"] == "TCS.NS" and stored["bars"] == 100
    csv = "date,open,high,low,close,volume\n2026-06-01,10,11,9,10.5,100\n2026-06-02,10.5,12,10,11,120\n"
    imported = person.server.client.post(
        "/api/v1/data/import",
        files={"file": ("mine.csv", csv.encode(), "text/csv")},
        data={"symbol": "WIPRO.NS"},
        headers=person.headers,
    )
    dataset = ok(imported)
    assert dataset["rows"] == 2
    assert [d["dataset_id"] for d in ok(person.get("/data/datasets"))] == [dataset["dataset_id"]]
    ok(person.delete(f"/data/datasets/{dataset['dataset_id']}"))
    assert ok(person.get("/data/datasets")) == []


# Alerts -------------------------------------------------------------------------------------------------------


def test_an_alert_fires_when_checked_and_is_listed(server: Server, person: Person) -> None:
    assert any(c["id"] == "price_above" for c in ok(person.get("/monitors/conditions")))
    ok(person.post("/monitors", {"instrument": SHARE, "condition_type": "price_above", "target": 1010.0}))
    assert ok(person.post("/monitors/evaluate"))["notifications_generated"] == 0
    server.provider.set_price(SHARE, 1019.9, 1020.1)
    server.clock.advance(seconds=120)
    try:
        fired = ok(person.post("/monitors/evaluate"))
        assert fired["notifications_generated"] == 1
        assert any(SHARE in n["title"] or SHARE in n["message"] for n in ok(person.get("/notifications")))
    finally:
        server.provider.set_price(SHARE, 999.9, 1000.1)


# Orders -------------------------------------------------------------------------------------------------------


def test_waiting_orders_can_be_cancelled_and_checked_on_demand(server: Server) -> None:
    person = server.person("waits")
    waiting = ok(person.post("/demo/orders", server.order(5, order_type="LIMIT", limit_price=980.0)))
    assert waiting["status"] == "PENDING"
    assert ok(person.post("/demo/orders/evaluate-triggers"))["events"] == []
    cancelled = ok(person.post(f"/demo/orders/{waiting['order_id']}/cancel"))
    assert cancelled["status"] == "CANCELLED"


def test_a_target_is_taken_when_the_orders_are_checked(server: Server) -> None:
    person = server.person("targets")
    order = ok(person.post("/demo/orders", server.order(5, take_profit=1030.0)))
    assert order["status"] == "FILLED" or order["status"] == "OPEN"
    server.provider.set_price(SHARE, 1039.9, 1040.1)
    server.clock.advance(seconds=120)
    try:
        events = ok(person.post("/demo/orders/evaluate-triggers"))["events"]
        assert [e["order_id"] for e in events] == [order["order_id"]]
        assert ok(person.get("/demo/orders"))[0]["status"] == "CLOSED"
    finally:
        server.provider.set_price(SHARE, 999.9, 1000.1)


def test_a_share_split_is_applied_and_a_held_position_released(server: Server) -> None:
    person = server.person("splits")
    order = ok(person.post("/demo/orders", server.order(10, stop_loss=950.0)))
    assert person.post(f"/demo/orders/{order['order_id']}/release").status_code == 409, "nothing is held"
    split = ok(person.post(f"/demo/orders/{order['order_id']}/split", {"ratio": 2.0}))
    assert split["quantity_lots"] == 20
    assert split["fill_price"] == pytest.approx(order["fill_price"] / 2)
    assert split["stop_loss"] == pytest.approx(475.0)


# System -------------------------------------------------------------------------------------------------------


def test_system_pages_report_only_what_is_true(person: Person) -> None:
    providers = ok(person.get("/providers"))
    assert providers
    diagnostics = ok(person.get("/providers/diagnostics"))
    assert diagnostics["live_trading_enabled"] is False
    states = {p["name"]: p["state"] for p in diagnostics["providers"]}
    assert states["paper_broker_simulator"] == "PAPER_ONLY"
    tested = ok(person.post("/providers/test"))["results"]
    assert tested
    status = ok(person.get("/system/status"))
    assert status["live_trading_enabled"] is False
    permissions = ok(person.get("/permissions"))
    assert permissions
    inventory = ok(person.get("/security/sbom"))
    assert inventory["bomFormat"] == "CycloneDX" and inventory["componentCount"] > 20
    assert any(c["name"].lower() == "fastapi" for c in inventory["components"])
