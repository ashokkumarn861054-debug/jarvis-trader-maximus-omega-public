"""The one word that stands beside every price: live, delayed, historical, cached, and so on."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts.market import CandleSeries
from core.contracts.schemas import MarketClass, MarketQuote
from core.contracts.vocabulary import STATE_MEANINGS, DataClass, DataState, Timeframe
from services.market_data.providers.base import ProviderError
from tests.support.market import NSE_OPEN
from tests.support.server import SHARE, running_server

UI = Path(__file__).resolve().parents[2] / "apps/web/js/ui.js"


def quote(**changes: object) -> MarketQuote:
    known: dict[str, object] = {
        "instrument": SHARE,
        "market": MarketClass.STOCKS,
        "bid": 999.9,
        "ask": 1000.1,
        "spread": 0.2,
        "timestamp": NSE_OPEN,
        "provider": "upstox",
        "data_class": DataClass.LIVE,
        "session_open": True,
    }
    return MarketQuote.model_validate(known | changes)


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, DataState.LIVE),
        ({"data_class": DataClass.DELAYED}, DataState.DELAYED),
        ({"session_open": False}, DataState.HISTORICAL),
        ({"data_class": DataClass.END_OF_DAY}, DataState.HISTORICAL),
        ({"data_class": DataClass.HISTORICAL_FILE}, DataState.HISTORICAL),
        ({"is_stale": True, "stale_reason": "it is 20 min old"}, DataState.CACHED),
        ({"is_stale": True, "session_open": False}, DataState.CACHED),
        ({"is_stale": True, "doubt": "it is 40% away from the last close"}, DataState.UNCONFIRMED),
        # A practice price stays marked as one, whatever else is true of it.
        ({"data_class": DataClass.SIMULATED, "is_stale": True, "doubt": "x"}, DataState.SIMULATED),
    ],
)
def test_a_price_has_the_state_that_describes_it(changes: dict[str, object], state: DataState) -> None:
    assert quote(**changes).state is state
    assert quote(**changes).model_dump(mode="json")["state"] == state.value


def test_finished_bars_are_history_also_when_their_source_is_live() -> None:
    bars = CandleSeries(SHARE, Timeframe.D1, (), "upstox", DataClass.LIVE, datetime(2026, 6, 10, tzinfo=UTC))
    assert bars.state is DataState.HISTORICAL
    assert replace(bars, outdated=True).state is DataState.CACHED
    assert replace(bars, data_class=DataClass.SIMULATED, outdated=True).state is DataState.SIMULATED
    assert bars.provenance()["state"] == "historical"


def test_the_server_says_live_then_cached_and_unavailable(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        person = server.person()
        assert person.get(f"/markets/quote/{SHARE}").json()["state"] == "live"
        # The source goes on answering with the same old price.
        server.provider.quote_time = server.clock.now
        server.clock.advance(minutes=20)
        server.container.market_data.clear_cache()
        old = person.get(f"/markets/quote/{SHARE}").json()
        assert old["state"] == "cached" and "20 minutes old" in old["stale_reason"]
        for path in ("quotes", "pulse"):
            (row,) = person.get(f"/markets/{path}?symbols=TCS.NS").json()
            assert row["state"] == "unavailable" and row["detail"] and "last" not in row


def test_stored_bars_are_marked_when_no_source_has_newer_ones(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        person = server.person()
        assert person.get(f"/markets/ohlcv/{SHARE}?count=100").json()["data"]["state"] == "historical"
        server.provider.failure = ProviderError("The source is down.")
        server.clock.advance(hours=24 * 6)
        server.container.market_data.clear_cache()
        data = person.get(f"/markets/ohlcv/{SHARE}?count=100").json()["data"]
        assert data["state"] == "cached" and any("out of date" in n for n in data["notes"])


def test_the_candle_of_today_stays_on_the_chart_when_the_bars_come_from_the_database(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        person = server.person()
        today = NSE_OPEN.replace(hour=0, minute=0)
        server.provider.series[(SHARE, Timeframe.D1)].add(today, 1_000, 1_010, 990, 1_005, 5_000)
        for _ in range(3):
            chart = person.get(f"/markets/ohlcv/{SHARE}?timeframe=D1&count=100").json()
            assert chart["forming"] is not None and chart["forming"]["close"] == 1_005
            assert chart["candles"][-1]["timestamp"] < today.isoformat()
            server.clock.advance(minutes=20)
        past = person.get(f"/markets/ohlcv/{SHARE}?count=5&end=2026-06-01T00:00:00Z").json()
        assert past["forming"] is None


def test_the_pages_know_every_state_in_the_same_words() -> None:
    table = re.search(r"export const STATES = \{(.+?)\n\};", UI.read_text(encoding="utf-8"), re.S)
    assert table is not None
    shown = dict(re.findall(r'^\s+(\w+): \["\w+", "[^"]+", "([^"]+)"\]', table.group(1), re.M))
    assert shown == {state.value: meaning for state, meaning in STATE_MEANINGS.items()}
    assert set(STATE_MEANINGS) == set(DataState)


def test_a_wait_for_the_first_minutes_is_not_called_old() -> None:
    fresh = quote(timestamp=NSE_OPEN - timedelta(minutes=2))
    assert fresh.state is DataState.LIVE
