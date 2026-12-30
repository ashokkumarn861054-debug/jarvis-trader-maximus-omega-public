"""Prices, paper trading, risk, research, files, and live streaming over HTTP."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from core.contracts.vocabulary import DataClass
from tests.support.server import SHARE, Server, running_server


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    with running_server(tmp_path_factory.mktemp("trading")) as running:
        yield running


def test_a_price_says_where_it_came_from_and_how_old_it_is(server: Server) -> None:
    quote = server.person("looker").get(f"/markets/quote/{SHARE}").json()
    assert (quote["bid"], quote["ask"]) == (999.9, 1000.1)
    assert quote["data_class"] == "live"
    assert quote["provider"] == server.provider.id
    assert quote["is_stale"] is False


def test_a_missing_price_is_an_error_and_never_a_made_up_number(server: Server) -> None:
    person = server.person("missing")
    answer = person.get("/markets/quote/TCS.NS")
    assert answer.status_code == 503
    assert "bid" not in answer.json()
    assert answer.json()["attempts"]
    several = person.get(f"/markets/quotes?symbols={SHARE},TCS.NS,{SHARE}").json()
    assert [row.get("error") for row in several] == [None, "NO_MARKET_DATA"]


def test_history_and_technical_analysis_share_the_same_bars(server: Server) -> None:
    person = server.person("charts")
    history = person.get(f"/markets/ohlcv/{SHARE}?count=300").json()
    analysis = person.get(f"/analysis/technical/{SHARE}?count=300").json()
    assert len(history["candles"]) == 300
    assert analysis["times"][-1] == history["candles"][-1]["timestamp"]
    assert analysis["readings"]["price"] == history["candles"][-1]["close"]
    assert all(len(line) == 300 for line in analysis["lines"].values())
    assert analysis["lines"]["ema200"][0] is None
    assert analysis["evidence"] == "calculated"


def test_an_order_from_preview_to_close(server: Server) -> None:
    person = server.person("trader")
    body = server.order(10, take_profit=1100.0)
    preview = person.post("/demo/orders/preview", body).json()
    assert preview["decision"]["approved"] is True
    assert preview["decision"]["approval_token"] is None
    entry = preview["estimated_fill_price"]
    assert preview["reward_to_risk"] == pytest.approx((1100.0 - entry) / (entry - 970.0), abs=0.006)
    assert person.get("/demo/orders").json() == [], "a preview places nothing"

    placed = person.post("/demo/orders", body).json()
    assert placed["status"] == "FILLED"
    assert placed["fill_price"] >= 1000.1
    assert placed["risk_decision"]["approval_token"] is None
    again = person.post("/demo/orders", body).json()
    assert (again["order_id"], again["replayed"]) == (placed["order_id"], True)

    order = placed["order_id"]
    assert person.put(f"/demo/orders/{order}/protection", {"stop_loss": 980.0}).json()["stop_loss"] == 980.0
    assert person.put(f"/demo/orders/{order}/protection", {}).status_code == 400
    assert person.post(f"/demo/orders/{order}/journal", {"note": "why I bought"}).status_code == 200
    part = person.post(f"/demo/orders/{order}/partial-close", {"close_lots": 4}).json()
    assert part["quantity_lots"] == 6.0
    closed = person.post(f"/demo/orders/{order}/close").json()
    assert closed["status"] == "CLOSED"
    assert closed["realized_pnl"] < 0, "buying and selling at one price loses the spread and the charges"

    portfolio = person.get("/demo/portfolio").json()
    ledger = person.get("/demo/ledger").json()
    assert portfolio["positions"] == []
    assert portfolio["balance"] == pytest.approx(sum(row["amount"] for row in ledger), abs=0.011)
    assert portfolio["balance"] == pytest.approx(1_000_000 + closed["realized_pnl"], abs=0.011)
    assert len(person.get(f"/demo/orders/{order}/fills").json()) == 3
    assert person.get("/demo/reconcile").json()["reconciled"] is True
    assert person.get("/demo/analytics").json()["total_closed_trades"] == 1
    assert person.get("/demo/journal").json()[0]["note"] == "why I bought"


def test_a_refused_order_says_why_and_is_kept(server: Server) -> None:
    person = server.person("refused")
    answer = person.post("/demo/orders", server.order(5_000, stop_loss=None))
    assert answer.status_code == 422
    body = answer.json()
    assert body["error"] == "RISK_REJECTED"
    assert any("stop-loss" in reason for reason in body["reasons"])
    stored = person.get("/demo/orders").json()
    assert [(o["order_id"], o["status"]) for o in stored] == [(body["order_id"], "REJECTED")]


@pytest.mark.parametrize("bad", ['{"quantity_lots": NaN}', '{"stop_loss": Infinity}', '{"quantity_lots": -5}'])
def test_impossible_numbers_never_reach_the_risk_check(server: Server, bad: str) -> None:
    person = server.person(f"nan-{len(bad)}-{bad[2]}")
    text = json.dumps(server.order())[:-1] + "," + bad[1:]
    answer = person.request("POST", "/demo/orders", content=text, headers={"Content-Type": "application/json"})
    assert answer.status_code == 422
    assert person.get("/demo/orders").json() == []


def test_the_emergency_stop_blocks_new_trades_but_not_closing(server: Server) -> None:
    person = server.person("stopper")
    order = person.post("/demo/orders", server.order()).json()["order_id"]
    server.clock.advance(seconds=10)
    waiting = person.post("/demo/orders", server.order(order_type="LIMIT", limit_price=990.0)).json()["order_id"]
    stopped = person.post("/demo/emergency-stop", {"active": True, "reason": "test"}).json()
    assert stopped["cancelled_orders"] == [waiting]
    assert person.post("/demo/orders", server.order()).status_code == 422
    assert person.post(f"/demo/orders/{order}/close").status_code == 200


def test_the_risk_page_measures_open_positions(server: Server) -> None:
    person = server.person("risky")
    empty = person.get("/risk/dashboard").json()
    assert empty["value_at_risk"]["available"] is False
    person.post("/demo/orders", server.order(100))
    page = person.get("/risk/dashboard").json()
    assert page["exposure"]["available"], page["exposure"]
    assert page["value_at_risk"]["available"], page["value_at_risk"]
    assert page["limit_usage"]["open_risk"]["used"] > 0
    assert page["simulated"] is False


def test_back_tests_are_stored_and_can_be_repeated(server: Server) -> None:
    person = server.person("researcher")
    body = {"instrument": SHARE, "bars": 400, "strategy": "ema_crossover", "params": {"fast": 10, "slow": 30}}
    result = person.post("/research/backtest", {**body, "tune": False})
    assert result.status_code == 200, result.text
    run = result.json()
    assert run["verdict"]["evidence"] in ("none", "weak", "some")
    assert run["disclosure"]
    listed = person.get("/research/experiments").json()
    assert listed[0]["run_id"] == run["run_id"]
    repeated = person.post(f"/research/experiments/{run['run_id']}/repeat")
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["same_result"] is True
    assert person.post("/research/backtest", {**body, "strategy": "nope"}).status_code in (400, 404)


def test_a_custom_rule_is_read_by_a_parser_and_never_run_as_code(server: Server) -> None:
    person = server.person("attacker")
    for rule in ("__import__('os').system('id')", "close.__class__", "(lambda: 1)()", "open('/etc/passwd')"):
        body = {
            "instrument": SHARE, "bars": 400, "strategy": "custom_rule", "tune": False,
            "params": {"entry_rule": rule, "exit_rule": "close < 1"},
        }  # fmt: skip
        assert person.post("/research/backtest", body).status_code == 400, rule


def test_simulated_prices_need_the_operators_permission(server: Server) -> None:
    person = server.person("pretender")
    answer = person.post("/research/backtest", {"instrument": SHARE, "simulated": True})
    assert answer.status_code == 503


def test_a_price_file_is_imported_once_and_then_used(server: Server) -> None:
    person = server.person("importer")
    rows = ["Date,Open,High,Low,Close,Volume"]
    for day in range(1, 29):
        rows.append(f"2025-02-{day:02d},100,110,90,{100 + day % 5},1000")
    content = "\n".join(rows).encode()

    def send(data: bytes, **form: str) -> dict[str, object]:
        answer = person.request(
            "POST", "/data/import", files={"file": ("../prices.csv", io.BytesIO(data), "text/csv")}, data=form
        )
        return {"status": answer.status_code, **answer.json()}

    first = send(content, symbol="INFY.NS")
    assert first["status"] == 200, first
    assert first["name"] == "prices.csv"
    assert first["symbols"] == 1
    assert send(content, symbol="INFY.NS")["status"] == 409
    assert send(b"not,a,price\n1,2,3", symbol="INFY.NS")["status"] == 400
    assert send(content + b"\n", timeframe="D1")["status"] == 400, "a file for one share needs its name"
    covered = person.get("/data/coverage?symbol=INFY.NS").json()
    assert covered[0]["data_class"] == "historical_file"
    assert person.get("/data/datasets").json()[0]["dataset_id"] == first["dataset_id"]


def test_a_new_installation_cannot_reach_real_money(server: Server) -> None:
    """Out of the box there is no real account, the operator's switch is off, and nothing else can turn it on."""
    person = server.person("dreamer")
    readiness = person.get("/live/readiness").json()
    assert readiness["ready"] is False and readiness["live_trading_enabled"] is False
    assert readiness["accounts_open_for_orders"] == [] and readiness["blocking_reasons"]
    assert {k for k, passed in readiness["checks"].items() if passed} == {"no_emergency_stop", "audit_log"}
    assert person.get("/brokers/accounts").json() == []
    # The switch is in the operator's settings file only. No route writes it, and settings cannot be changed at run
    # time.
    paths = server.client.get("/api/openapi.json").json()["paths"]
    assert not [p for p, how in paths.items() if "live" in p and set(how) != {"get"}]
    with pytest.raises(FrozenInstanceError):
        server.container.settings.live_trading_enabled = True  # type: ignore[misc]


# Live prices --------------------------------------------------------------------------------------------------


def test_the_price_stream_needs_a_sign_in(server: Server) -> None:
    """In the earlier release anyone could open it, and it closed after one message."""
    with server.client.websocket_connect(f"/api/v1/ws/stream/{SHARE}") as socket:
        assert socket.receive_json()["error"] == "NOT_AUTHENTICATED"
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4401


def test_the_price_stream_refuses_other_sites(server: Server) -> None:
    person = server.person("streamer-origin")
    headers = {**person.headers, "Origin": "https://attacker.example"}
    with server.client.websocket_connect(f"/api/v1/ws/stream/{SHARE}", headers=headers) as socket:
        assert socket.receive_json()["error"] == "PERMISSION_DENIED"


def test_the_price_stream_keeps_sending(server: Server) -> None:
    person = server.person("streamer")
    server.container.price_stream._poll_seconds = 0.05  # noqa: SLF001
    with server.client.websocket_connect(f"/api/v1/ws/stream/{SHARE}", headers=person.headers) as socket:
        first = socket.receive_json()
        assert (first["type"], first["bid"]) == ("quote", 999.9)
        server.provider.set_price(SHARE, 1001.0, 1001.2)
        server.container.market_data.clear_cache()
        assert socket.receive_json()["bid"] == 1001.0
    server.provider.set_price(SHARE, 999.9, 1000.1)
    server.container.market_data.clear_cache()


def test_too_many_live_connections_of_one_person_are_refused_with_a_reason(server: Server) -> None:
    person, other = server.person("streamer-many"), server.person("streamer-other")
    server.container.price_stream._max_per_person = 1  # noqa: SLF001
    address = f"/api/v1/ws/stream/{SHARE}"
    try:
        with server.client.websocket_connect(address, headers=person.headers) as first:
            assert first.receive_json()["type"] == "quote"
            with server.client.websocket_connect(address, headers=person.headers) as second:
                assert second.receive_json()["error"] == "RATE_LIMIT_EXCEEDED"
                with pytest.raises(WebSocketDisconnect) as closed:
                    second.receive_json()
                assert closed.value.code == 4429
            with server.client.websocket_connect(address, headers=other.headers) as theirs:
                assert theirs.receive_json()["type"] == "quote"
    finally:
        server.container.price_stream._max_per_person = 24  # noqa: SLF001


def test_the_price_stream_explains_an_unknown_instrument(server: Server) -> None:
    person = server.person("streamer-unknown")
    with server.client.websocket_connect("/api/v1/ws/stream/NOT-REAL-XYZ", headers=person.headers) as socket:
        assert socket.receive_json()["error"] == "INVALID_REQUEST"


def test_simulated_prices_are_always_labelled(tmp_path: Path) -> None:
    with running_server(tmp_path, data_class=DataClass.SIMULATED, simulation_enabled=True) as server:
        person = server.person()
        assert person.get(f"/markets/quote/{SHARE}").json()["data_class"] == "simulated"
        assert person.get(f"/markets/ohlcv/{SHARE}").json()["data"]["is_real_market_data"] is False
        order = person.post("/demo/orders", server.order()).json()
        assert order["data_class"] == "simulated"
