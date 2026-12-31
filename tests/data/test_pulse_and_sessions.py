"""The market overview and the clocks: right numbers from known prices, and an empty place where nothing is known."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from core.contracts.vocabulary import DataClass, Timeframe
from services.intelligence.technical import OVERLAYS, PANELS, chart_lines
from services.market_data.pulse import market_pulse
from services.market_data.service import MarketDataService
from services.markets.instruments import get_instrument
from services.markets.sessions import VENUES, world_sessions
from services.quantitative import indicators as ta
from tests.support.market import NSE_OPEN, SATURDAY, WEDNESDAY, Clock, ScriptedProvider, random_walk

SHARE = "RELIANCE.NS"


def market(clock: Clock, provider: ScriptedProvider) -> MarketDataService:
    return MarketDataService([provider], clock=clock, monotonic=clock.monotonic)


class TestPulse:
    def test_every_number_follows_from_the_prices(self) -> None:
        clock = Clock(NSE_OPEN)
        source = ScriptedProvider(clock)
        closes = [100.0 + i for i in range(264)]
        source.set_closes(SHARE, Timeframe.D1, closes)
        source.set_price(SHARE, 369.8, 370.2)
        (row,) = market_pulse(market(clock, source), [SHARE])
        assert row["instrument"] == SHARE and row["sector"] and row["currency"] == "INR"
        assert row["last"] == pytest.approx(370.0)
        # Yesterday closed at 363. Today's bar does not exist yet.
        assert row["previous_close"] == 363.0
        assert row["change"] == pytest.approx(7.0)
        assert row["change_pct"] == pytest.approx(100 * 7 / 363)
        assert row["spark"][-2:] == [363.0, 370.0] and len(row["spark"]) == 31
        # Five trading days ago is the fifth close from the end.
        assert row["returns_pct"]["week"] == pytest.approx(100 * (370.0 / 359.0 - 1))
        assert row["returns_pct"]["month"] == pytest.approx(100 * (370.0 / 343.0 - 1))
        assert row["returns_pct"]["year"] == pytest.approx(100 * (370.0 / 112.0 - 1))
        # The low of the first bar of the year is the close before it.
        assert (row["year_low"], row["year_high"]) == (111.0, 370.0)
        assert row["year_position"] == pytest.approx(1.0)
        assert row["year_is_complete"] is True
        moves = np.diff(np.log(closes[-21:]))
        assert row["volatility_pct"] == pytest.approx(100 * moves.std(ddof=1) * np.sqrt(252), rel=0.02)
        assert row["history_source"] == "scripted"

    def test_a_finished_bar_of_today_is_not_the_reference(self) -> None:
        """After the close, the change must still be measured from yesterday."""
        clock = Clock(NSE_OPEN.replace(hour=12))
        source = ScriptedProvider(clock)
        source.set_closes(SHARE, Timeframe.D1, [100.0] * 60 + [110.0])
        source.set_price(SHARE, 110.0)
        source.quote_time = NSE_OPEN.replace(hour=9, minute=59)
        service = market(clock, source)
        assert service.get_candles(SHARE, Timeframe.D1, 1).candles[-1].timestamp.date() == NSE_OPEN.date()
        (row,) = market_pulse(service, [SHARE])
        assert (row["previous_close"], row["change"]) == (100.0, 10.0)

    def test_what_is_not_known_stays_empty(self) -> None:
        clock = Clock(NSE_OPEN)
        source = ScriptedProvider(clock)
        source.set_price(SHARE, 100.0)
        source.set_price("INFY.NS", 100.0)
        source.set_closes("INFY.NS", Timeframe.D1, [99.0] * 30)
        no_history, short, unknown = market_pulse(market(clock, source), [SHARE, "INFY.NS", "TCS.NS"])
        assert no_history["last"] == 100.0
        assert [no_history[k] for k in ("change_pct", "year_position", "volatility_pct")] == [None, None, None]
        assert no_history["spark"] == [] and no_history["history_bars"] == 0
        assert short["returns_pct"]["month"] is not None and short["returns_pct"]["year"] is None
        assert short["year_is_complete"] is False, "thirty days are not a year"
        assert unknown["error"] == "NO_MARKET_DATA" and "last" not in unknown and "bid" not in unknown

    def test_a_market_that_never_closes_counts_every_day(self) -> None:
        clock = Clock(SATURDAY)
        source = ScriptedProvider(clock)
        source.set_closes("BTCUSD", Timeframe.D1, [1000.0 + i for i in range(379)])
        source.set_price("BTCUSD", 1400.0)
        (row,) = market_pulse(market(clock, source), ["BTCUSD"])
        assert row["returns_pct"]["week"] == pytest.approx(100 * (1400.0 / 1372.0 - 1))
        assert row["returns_pct"]["year"] == pytest.approx(100 * (1400.0 / 1014.0 - 1))
        assert row["year_is_complete"] is True

    def test_practice_prices_are_only_compared_with_practice_history(self) -> None:
        clock = Clock(NSE_OPEN)
        real = ScriptedProvider(clock, provider_id="real", data_class=DataClass.END_OF_DAY)
        real.set_closes(SHARE, Timeframe.D1, [500.0] * 100)
        practice = ScriptedProvider(clock, provider_id="practice", data_class=DataClass.SIMULATED)
        practice.set_closes(SHARE, Timeframe.D1, [100.0] * 100)
        practice.set_price(SHARE, 101.0)
        service = MarketDataService([real, practice], clock=clock, monotonic=clock.monotonic)
        (row,) = market_pulse(service, [SHARE])
        if row["data_class"] == "simulated":
            assert row["history_source"] == "practice" and row["change_pct"] == pytest.approx(1.0)
        else:
            assert row["history_source"] == "real"

    def test_the_order_is_kept_and_doubles_are_read_once(self) -> None:
        clock = Clock(NSE_OPEN)
        source = ScriptedProvider(clock)
        for symbol in ("TCS.NS", SHARE):
            source.set_price(symbol, 100.0)
        rows = market_pulse(market(clock, source), ["TCS.NS", SHARE, "TCS.NS", " "])
        assert [r["instrument"] for r in rows] == ["TCS.NS", SHARE]
        assert market_pulse(market(clock, source), []) == []


class TestWorldSessions:
    def test_the_venues_of_a_wednesday_afternoon(self) -> None:
        view = world_sessions(WEDNESDAY)
        venues = {v["calendar"]: v for v in view["venues"]}
        assert [v["calendar"] for v in view["venues"]] == [name for name, _ in VENUES]
        assert view["now"] == WEDNESDAY.isoformat()
        is_open = {name: v["is_open"] for name, v in venues.items()}
        assert is_open == {
            "XTKS": False, "XHKG": False, "XNSE": False, "XETR": True, "XLON": True, "XNYS": True, "FX": True,
            "24X7": True,
        }  # fmt: skip
        # New York closes at 16:00 its time, which is 20:00 UTC in June.
        assert venues["XNYS"]["closes_at"] == "2026-06-10T20:00:00+00:00"
        assert venues["XNSE"]["closes_at"] is None
        # India opens again at 09:15 its time on Thursday.
        assert venues["XNSE"]["next_open"] == "2026-06-11T03:45:00+00:00"
        assert venues["24X7"]["never_closes"] is True and venues["24X7"]["closes_at"] is None
        assert {"London", "New York"} <= set(view["currency_centres"])

    def test_a_weekend_and_a_holiday_are_said(self) -> None:
        saturday = {v["calendar"]: v for v in world_sessions(SATURDAY)["venues"]}
        assert not any(v["is_open"] for name, v in saturday.items() if name != "24X7")
        christmas = {v["calendar"]: v for v in world_sessions(datetime(2026, 12, 25, 12, tzinfo=UTC))["venues"]}
        assert christmas["XNYS"]["holiday_today"] and not christmas["XNYS"]["is_open"]
        assert christmas["XNSE"]["holiday_today"] and not christmas["XNSE"]["is_open"]

    def test_the_day_band_has_the_sessions_around_now(self) -> None:
        for venue in world_sessions(NSE_OPEN)["venues"]:
            for session in venue["sessions"]:
                opens, closes = (datetime.fromisoformat(session[k]) for k in ("open", "close"))
                assert opens < closes and abs(opens - NSE_OPEN) < timedelta(days=4)


class TestChartLines:
    def test_every_named_line_has_one_value_for_each_bar(self) -> None:
        series = random_walk(320, symbol="BTCUSD", timeframe="H1")
        lines = chart_lines(series, get_instrument("BTCUSD"))
        assert set(lines) <= set(OVERLAYS) | set(PANELS)
        needs_volume = {"mfi", "obv", "vwap"}
        expected = set(OVERLAYS) | set(PANELS)
        assert set(lines) >= (expected if series.has_volume else expected - needs_volume)
        assert {len(values) for values in lines.values()} == {320}

    def test_the_lines_are_the_indicators_themselves(self) -> None:
        series = random_walk(320, symbol="BTCUSD", timeframe="H1")
        lines = chart_lines(series, get_instrument("BTCUSD"))
        high, low, close = series.highs, series.lows, series.closes
        cloud, swing = ta.ichimoku(high, low), ta.stochastic(high, low, close)
        for name, truth, digits in (
            ("hma20", ta.hma(close, 20), 4),
            ("ichimoku_conversion", cloud.conversion, 4),
            ("ichimoku_base", cloud.base, 4),
            ("ichimoku_span_a", cloud.span_a, 4),
            ("ichimoku_span_b", cloud.span_b, 4),
            ("stochastic_k", swing.k, 2),
            ("stochastic_d", swing.d, 2),
            ("cci", ta.cci(high, low, close), 2),
        ):
            assert lines[name][-1] == pytest.approx(round(float(truth[-1]), digits)), name

    def test_bars_without_enough_history_are_empty_and_not_zero(self) -> None:
        lines = chart_lines(random_walk(320, symbol="BTCUSD", timeframe="H1"), get_instrument("BTCUSD"))
        for name in ("ema200", "hma20", "ichimoku_span_b", "cci", "stochastic_k"):
            assert lines[name][0] is None, name
            assert lines[name][-1] is not None, name

    def test_without_volume_no_volume_line_is_made_up(self) -> None:
        clock = Clock(NSE_OPEN)
        source = ScriptedProvider(clock)
        source.set_closes("NIFTY50", Timeframe.D1, [100.0 + i % 7 for i in range(260)], volume=0.0)
        series = market(clock, source).get_candles("NIFTY50", Timeframe.D1, 260)
        assert not {"mfi", "obv", "vwap"} & set(chart_lines(series, get_instrument("NIFTY50")))


def test_the_routes_need_a_signed_in_person(tmp_path_factory: pytest.TempPathFactory) -> None:
    from tests.support.server import running_server

    with running_server(tmp_path_factory.mktemp("pulse")) as server:
        assert server.client.get("/api/v1/markets/pulse?symbols=RELIANCE.NS").status_code == 401
        assert server.client.get("/api/v1/markets/sessions").status_code == 401
        person = server.person("reader")
        rows = person.get("/markets/pulse?symbols=RELIANCE.NS,NOTHING.HERE").json()
        assert rows[0]["change_pct"] is not None and "error" in rows[1]
        assert len(person.get("/markets/sessions").json()["venues"]) == len(VENUES)
        many = ",".join(f"X{i}.NS" for i in range(80))
        assert len(person.get(f"/markets/pulse?symbols={many}").json()) == 60
