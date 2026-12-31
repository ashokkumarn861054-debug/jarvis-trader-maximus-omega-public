"""The service's promises: never invent a price, never mix sources, always say where data came from."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass, Timeframe
from core.exceptions import (
    InvalidRequestError,
    MissingFxRateError,
    NoMarketDataError,
    StaleMarketDataError,
)
from infrastructure.database.models import InstrumentMasterRecord
from services.market_data import storage
from services.market_data.providers.base import ProviderError, RawBars
from services.market_data.providers.crypto import KrakenProvider
from services.market_data.providers.simulated import SimulatedProvider
from services.market_data.service import MarketDataService, resample
from services.markets.instruments import get_instrument
from tests.support.database import memory_database
from tests.support.market import NSE_OPEN, SATURDAY, Clock, ScriptedProvider, from_function


def service(clock: Clock, *providers: object, **kwargs: object) -> MarketDataService:
    return MarketDataService(providers, clock=clock, monotonic=clock.monotonic, **kwargs)  # type: ignore[arg-type]


class TestNoInventedPrices:
    def test_without_a_source_there_is_no_price(self) -> None:
        md = service(Clock())
        with pytest.raises(NoMarketDataError, match="No price for EURUSD"):
            md.get_quote("EURUSD")
        with pytest.raises(NoMarketDataError, match="No H1 bars for EURUSD"):
            md.get_candles("EURUSD")

    def test_every_source_that_failed_is_named(self) -> None:
        clock = Clock()
        first, second = ScriptedProvider(clock, provider_id="a"), ScriptedProvider(clock, provider_id="b")
        first.failure = ProviderError("Source A: no answer within the time limit.")
        second.is_configured = False
        with pytest.raises(NoMarketDataError) as caught:
            service(clock, first, second).get_quote("EURUSD")
        assert [a["source"] for a in caught.value.attempts][:2] == ["a", "b"]
        assert "no answer within the time limit" in caught.value.message
        assert "switched off" in caught.value.message

    def test_simulated_prices_need_the_operators_switch(self) -> None:
        clock = Clock()
        off = service(clock, SimulatedProvider(False, clock))
        with pytest.raises(NoMarketDataError):
            off.get_quote("EURUSD")
        assert not off.simulation_enabled
        on = service(clock, SimulatedProvider(True, clock))
        quote = on.get_quote("EURUSD")
        assert quote.data_class is DataClass.SIMULATED and not quote.is_verified_external
        assert on.simulation_enabled
        assert not on.get_candles("EURUSD", "H1", 50).is_real

    def test_simulated_prices_can_be_excluded_by_the_caller(self) -> None:
        clock = Clock()
        md = service(clock, SimulatedProvider(True, clock))
        with pytest.raises(NoMarketDataError):
            md.get_quote("EURUSD", allow_simulated=False)
        with pytest.raises(NoMarketDataError):
            md.get_candles("EURUSD", allow_simulated=False)

    def test_real_prices_win_over_simulated_ones(self) -> None:
        clock = Clock()
        real = ScriptedProvider(clock)
        real.set_price("EURUSD", 1.2, 1.2002)
        md = service(clock, SimulatedProvider(True, clock), real)
        assert md.get_quote("EURUSD").provider == "scripted"
        assert md.get_quote("EURUSD", simulated_only=True).data_class is DataClass.SIMULATED


class TestFailover:
    def test_next_source_is_used_and_a_failing_one_is_paused(self) -> None:
        clock = Clock()
        bad, good = ScriptedProvider(clock, provider_id="bad"), ScriptedProvider(clock, provider_id="good")
        bad.failure = ProviderError("Bad: server error 500.")
        good.set_price("EURUSD", 1.1, 1.1002)
        md = service(clock, bad, good, breaker_threshold=2)
        for _ in range(4):
            assert md.get_quote("EURUSD").provider == "good"
            clock.advance(seconds=5)
        assert len(bad.calls) == 2, "after two failures the source must not be called again"
        status = {s["id"]: s["status"] for s in md.provider_status()}
        assert status == {"bad": "paused", "good": "connected"}

    def test_source_recovers_after_the_pause(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        source.failure = ProviderError("down")
        md = service(clock, source, breaker_threshold=1, breaker_cooldown_seconds=30)
        with pytest.raises(NoMarketDataError):
            md.get_quote("EURUSD")
        source.failure = None
        source.set_price("EURUSD", 1.1, 1.1002)
        with pytest.raises(NoMarketDataError, match="paused"):
            md.get_quote("EURUSD")
        clock.advance(seconds=31)
        assert md.get_quote("EURUSD").bid == 1.1

    def test_a_changed_response_format_is_handled_as_an_outage(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        source.failure = KeyError("candles")
        with pytest.raises(NoMarketDataError, match="not in the expected format"):
            service(clock, source).get_candles("EURUSD")

    def test_never_connected_is_not_reported_as_connected(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        md = service(clock, source)
        assert md.provider_status()[0]["status"] == "not_tested"
        source.set_closes("BTCUSD", "D1", [1, 2, 3, 4, 5, 6])
        source.set_price("EURUSD", 1.1, 1.1002)
        md.get_quote("EURUSD")
        assert md.provider_status()[0]["status"] == "connected"
        clock.advance(hours=2)
        assert md.provider_status()[0]["status"] == "idle"
        assert md.summary()["connected_sources"] == []


class TestFreshness:
    def quote(self, clock: Clock, symbol: str, age: timedelta, data_class: DataClass = DataClass.LIVE) -> MarketQuote:
        source = ScriptedProvider(clock, data_class=data_class)
        source.set_price(symbol, 100.0, 100.1)
        source.quote_time = clock() - age
        return service(clock, source).get_quote(symbol)

    def test_old_price_in_an_open_market_is_stale(self) -> None:
        clock = Clock()
        assert not self.quote(clock, "BTCUSD", timedelta(seconds=299)).is_stale
        stale = self.quote(clock, "BTCUSD", timedelta(seconds=301))
        assert stale.is_stale and stale.stale_reason and "minutes old" in stale.stale_reason

    def test_future_timestamp_is_stale(self) -> None:
        assert self.quote(Clock(), "BTCUSD", timedelta(seconds=-120)).is_stale

    def test_last_price_of_a_closed_market_is_current_but_marked_closed(self) -> None:
        clock = Clock(SATURDAY)
        friday_close = datetime(2026, 6, 12, 10, 0, tzinfo=UTC)
        quote = self.quote(clock, "RELIANCE.NS", clock() - friday_close)
        assert not quote.is_stale and quote.session_open is False
        thursday = self.quote(clock, "RELIANCE.NS", clock() - friday_close + timedelta(days=1))
        assert thursday.is_stale

    def test_end_of_day_price_is_judged_by_trading_days_not_seconds(self) -> None:
        # Monday 11:00 in Mumbai: Friday's close is the newest one that can exist.
        clock = Clock(datetime(2026, 6, 15, 5, 30, tzinfo=UTC))
        friday, thursday = datetime(2026, 6, 12, 10, 0, tzinfo=UTC), datetime(2026, 6, 11, 10, 0, tzinfo=UTC)
        assert not self.quote(clock, "RELIANCE.NS", clock() - friday, DataClass.END_OF_DAY).is_stale
        assert self.quote(clock, "RELIANCE.NS", clock() - thursday, DataClass.END_OF_DAY).is_stale

    def test_require_fresh_raises(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        source.set_price("BTCUSD", 100.0, 100.1)
        source.quote_time = clock() - timedelta(hours=3)
        with pytest.raises(StaleMarketDataError, match="3 hours old"):
            service(clock, source).get_quote("BTCUSD", require_fresh=True)

    def test_daily_close_stands_in_when_there_is_no_live_price(self) -> None:
        clock = Clock(SATURDAY)
        source = ScriptedProvider(clock)
        source.set_closes("RELIANCE.NS", "D1", [100, 101, 102, 103, 104])
        quote = service(clock, source).get_quote("RELIANCE.NS")
        assert quote.last == 104 and quote.data_class is DataClass.END_OF_DAY and quote.spread_is_estimated
        assert quote.timestamp == datetime(2026, 6, 12, 10, 10, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("data_class", "last", "stale"),
        [(DataClass.END_OF_DAY, 104.0, False), (DataClass.LIVE, 103.0, True)],
    )
    def test_an_old_close_gives_way_to_a_newer_daily_bar(self, data_class: DataClass, last: float, stale: bool) -> None:
        # Upstox did this in the night after a session: its answer was a stored copy without the last close.
        clock = Clock(SATURDAY)
        source = ScriptedProvider(clock, data_class=data_class)
        source.set_closes("RELIANCE.NS", "D1", [100, 101, 102, 103, 104])
        source.set_price("RELIANCE.NS", 103.0)
        source.quote_time = datetime(2026, 6, 11, 10, 0, tzinfo=UTC)
        quote = service(clock, source).get_quote("RELIANCE.NS")
        assert (quote.last, quote.is_stale) == (last, stale)

    def test_an_old_close_stays_when_the_daily_bars_are_as_old(self) -> None:
        clock = Clock(SATURDAY)
        source = ScriptedProvider(clock, data_class=DataClass.END_OF_DAY)
        source.series = daily_bars_until(datetime(2026, 6, 12, 5, 0, tzinfo=UTC), [101, 102, 103])
        source.set_price("RELIANCE.NS", 103.0)
        source.quote_time = datetime(2026, 6, 11, 10, 10, tzinfo=UTC)
        quote = service(clock, source).get_quote("RELIANCE.NS")
        assert quote.last == 103 and quote.stale_reason == "the newest close available is from 11 Jun 2026"


def daily_bars_until(now: datetime, closes: Sequence[float]) -> dict[tuple[str, Timeframe], RawBars]:
    """What a source had at an earlier moment."""
    earlier = ScriptedProvider(Clock(now))
    earlier.set_closes("RELIANCE.NS", "D1", closes)
    return earlier.series


class TestBars:
    def test_an_older_copy_does_not_hide_a_bar_that_is_stored(self) -> None:
        clock, db = Clock(SATURDAY), memory_database()
        source = ScriptedProvider(clock)
        source.set_closes("RELIANCE.NS", "D1", [100, 101, 102, 103, 104])
        service(clock, source, db=db).get_candles("RELIANCE.NS", "D1", 5)
        source.series = daily_bars_until(datetime(2026, 6, 12, 5, 0, tzinfo=UTC), [98, 99, 100, 101, 102, 103])
        series = service(clock, source, db=db).get_candles("RELIANCE.NS", "D1", 10)
        assert [c.close for c in series.candles] == [98, 99, 100, 101, 102, 103, 104]

    def test_bar_still_forming_is_kept_apart(self) -> None:
        clock = Clock(datetime(2026, 6, 10, 15, 30, tzinfo=UTC))
        source = ScriptedProvider(clock)
        bars = RawBars()
        for hour, close in ((13, 1.0), (14, 2.0), (15, 3.0)):
            bars.add(datetime(2026, 6, 10, hour, tzinfo=UTC), close, close, close, close, 1.0)
        source.series[("BTCUSD", Timeframe.H1)] = bars
        series = service(clock, source).get_candles("BTCUSD", "H1", 10)
        assert [c.close for c in series.candles] == [1.0, 2.0]
        assert series.forming is not None and series.forming.close == 3.0

    def test_result_is_cached_and_fetched_once_under_load(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        source.set_closes("BTCUSD", "H1", list(range(1, 51)))
        md = service(clock, source)
        results: list[int] = []
        threads = [
            threading.Thread(target=lambda: results.append(len(md.get_candles("BTCUSD", "H1", 50)))) for _ in range(12)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results == [50] * 12
        assert len(source.calls) == 1

    def test_stored_bars_answer_without_calling_the_source(self) -> None:
        clock = Clock()
        db = memory_database()
        source = ScriptedProvider(clock)
        source.set_closes("BTCUSD", "D1", list(range(100, 140)))
        service(clock, source, db=db).get_candles("BTCUSD", "D1", 40)
        second = ScriptedProvider(clock)
        series = service(clock, second, db=db).get_candles("BTCUSD", "D1", 40)
        assert second.calls == [] and series.source == "scripted" and len(series) == 40

    def test_outdated_stored_bars_are_refreshed_then_used_with_a_warning(self) -> None:
        clock = Clock()
        db = memory_database()
        source = ScriptedProvider(clock)
        source.set_closes("BTCUSD", "D1", list(range(100, 140)))
        service(clock, source, db=db).get_candles("BTCUSD", "D1", 40)
        clock.advance(days=9)
        source.failure = ProviderError("down")
        series = service(clock, source, db=db).get_candles("BTCUSD", "D1", 40)
        assert any("out of date" in n for n in series.notes)
        assert any("out of date" in i for i in series.quality["issues"])
        assert series.quality["score"] < 80

    @pytest.mark.parametrize(
        ("timeframe", "first", "later"),
        [("W1", (2026, 11, 23), (2027, 2, 1)), ("MN1", (2026, 11, 1), (2027, 1, 1))],
    )
    def test_weekly_and_monthly_bars_move_on(
        self, timeframe: str, first: tuple[int, int, int], later: tuple[int, int, int]
    ) -> None:
        clock = Clock(datetime(2026, 12, 1, 12, tzinfo=UTC))
        calls: list[datetime] = []

        class Source(ScriptedProvider):
            def fetch_candles(self, instrument: object, tf: Timeframe, count: int, end: object = None) -> RawBars:
                calls.append(clock())
                raw, day = RawBars(), clock().date()
                for _ in range(count + 1):
                    day = day - timedelta(days=day.weekday()) if tf is Timeframe.W1 else day.replace(day=1)
                    raw.add(datetime(day.year, day.month, day.day, tzinfo=UTC), 100, 101, 99, 100, 5)
                    day -= timedelta(days=1)
                return raw

        md = service(clock, Source(clock), db=memory_database())
        assert md.get_candles("RELIANCE.NS", timeframe, 20).end == datetime(*first, tzinfo=UTC)
        clock.advance(hours=1)
        md.get_candles("RELIANCE.NS", timeframe, 20)
        assert len(calls) == 1, "nothing new is due, so the stored bars must answer"
        clock.now = datetime(2027, 2, 10, 12, tzinfo=UTC)
        assert md.get_candles("RELIANCE.NS", timeframe, 20).end == datetime(*later, tzinfo=UTC)

    def test_bars_stored_under_old_rules_are_not_read(self) -> None:
        clock = Clock(datetime(2026, 12, 29, 12, tzinfo=UTC))
        db = memory_database()
        with db.session() as session:
            for symbol, timeframe, source in (("USDINR", "D1", "frankfurter"), ("BTCUSD", "W1", "kraken")):
                row = {
                    "symbol": symbol, "timeframe": timeframe, "source": source, "data_class": "end_of_day",
                    "ts": int(datetime(2026, 12, 28, tzinfo=UTC).timestamp()),
                    "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0,
                }  # fmt: skip
                storage.upsert_bars(session, [row])
        md = service(clock, db=db)
        assert md.stored_coverage() == []
        with pytest.raises(NoMarketDataError):
            md.get_candles("USDINR", "D1", 1)

    def test_bars_from_two_sources_are_never_joined(self) -> None:
        clock = Clock()
        db = memory_database()
        a, b = ScriptedProvider(clock, provider_id="a"), ScriptedProvider(clock, provider_id="b")
        a.set_closes("BTCUSD", "D1", [100.0] * 10)
        b.set_closes("BTCUSD", "D1", [500.0] * 30)
        service(clock, a, db=db).get_candles("BTCUSD", "D1", 10)
        service(clock, b, db=db).get_candles("BTCUSD", "D1", 30)
        series = service(clock, db=db).get_candles("BTCUSD", "D1", 30)
        assert {c.close for c in series.candles} == {500.0} and series.source == "b"

    def test_simulated_bars_are_never_stored(self) -> None:
        clock = Clock()
        db = memory_database()
        md = service(clock, SimulatedProvider(True, clock), db=db)
        md.get_candles("BTCUSD", "D1", 30)
        assert md.stored_coverage() == []

    def test_backfill_pages_backwards(self) -> None:
        clock = Clock()
        db = memory_database()
        source = ScriptedProvider(clock, max_bars=50)
        source.set_closes("BTCUSD", "D1", list(range(1, 181)))
        md = service(clock, source, db=db)
        result = md.backfill("BTCUSD", "D1", 180)
        assert result["bars"] == 180
        assert md.stored_coverage("BTCUSD")[0]["bars"] == 180
        assert [c.close for c in md.get_candles("BTCUSD", "D1", 180).candles] == list(range(1, 181))

    @pytest.mark.parametrize("stored", [True, False])
    def test_a_long_history_is_fetched_in_pages(self, stored: bool) -> None:
        clock = Clock()
        source = ScriptedProvider(clock, max_bars=50, pages_back=True)
        source.set_closes("BTCUSD", "D1", list(range(1, 181)))
        md = service(clock, source, db=memory_database() if stored else None)
        series = md.get_candles("BTCUSD", "D1", 170)
        assert [c.close for c in series.candles] == list(range(11, 181))
        assert len(source.calls) == 4
        assert len(md.get_candles("BTCUSD", "D1", 600)) == 180, "the history begins there"

    def test_only_the_newest_page_is_fetched_when_the_rest_is_stored(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock, max_bars=50, pages_back=True)
        source.set_closes("BTCUSD", "D1", list(range(1, 201)))
        md = service(clock, source, db=memory_database())
        md.get_candles("BTCUSD", "D1", 200)
        source.calls.clear()
        clock.advance(days=2)
        source.set_closes("BTCUSD", "D1", list(range(3, 203)))
        assert [c.close for c in md.get_candles("BTCUSD", "D1", 200).candles] == list(range(3, 203))
        assert len(source.calls) == 1

    def test_a_hole_between_stored_and_new_bars_is_filled(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock, max_bars=50, pages_back=True)
        source.set_closes("BTCUSD", "D1", list(range(1, 101)))
        md = service(clock, source, db=memory_database())
        md.get_candles("BTCUSD", "D1", 100)
        clock.advance(days=120)
        source.set_closes("BTCUSD", "D1", list(range(1, 221)))
        assert [c.close for c in md.get_candles("BTCUSD", "D1", 200).candles] == list(range(21, 221))

    def test_the_source_with_more_history_is_used(self) -> None:
        clock = Clock()
        short = ScriptedProvider(clock, provider_id="short", max_bars=50)
        long = ScriptedProvider(clock, provider_id="long")
        for source in (short, long):
            source.set_closes("BTCUSD", "D1", list(range(1, 181)))
        md = service(clock, short, long)
        assert (md.get_candles("BTCUSD", "D1", 40).source, long.calls) == ("short", [])
        series = md.get_candles("BTCUSD", "D1", 120)
        assert (series.source, len(series)) == ("long", 120)

    def test_an_up_to_date_source_beats_a_longer_one_that_is_behind(self) -> None:
        clock = Clock()
        behind = ScriptedProvider(clock, provider_id="behind")
        behind.set_closes("BTCUSD", "D1", list(range(1, 181)))
        clock.advance(days=30)
        fresh = ScriptedProvider(clock, provider_id="fresh", max_bars=50)
        fresh.set_closes("BTCUSD", "D1", list(range(1, 181)))
        assert service(clock, behind, fresh).get_candles("BTCUSD", "D1", 200).source == "fresh"

    @pytest.mark.parametrize("count", [0, -1, 20_001])
    def test_bar_count_is_bounded(self, count: int) -> None:
        with pytest.raises(InvalidRequestError):
            service(Clock()).get_candles("BTCUSD", "H1", count)

    def test_missing_timeframe_is_built_from_shorter_bars(self) -> None:
        clock = Clock(datetime(2026, 6, 10, 16, 0, tzinfo=UTC))
        source = ScriptedProvider(clock)
        source.capabilities = type(source.capabilities)(
            features=source.capabilities.features,
            timeframes=(Timeframe.H1,),
            max_bars_per_call=1000,
            data_class=DataClass.LIVE,
        )
        source.set_closes("BTCUSD", "H1", [float(i) for i in range(1, 41)])
        series = service(clock, source).get_candles("BTCUSD", "H4", 5)
        assert series.timeframe is Timeframe.H4 and len(series) == 5
        assert series.candles[-1].timestamp == datetime(2026, 6, 10, 12, tzinfo=UTC)
        assert (series.candles[-1].open, series.candles[-1].close) == (36.0, 40.0)
        assert series.candles[-1].volume == 4000.0


class TestUnfinishedBar:
    """Bars from the local database end with the last completed one. A chart also shows the one being formed."""

    TODAY = datetime(2026, 6, 10, tzinfo=UTC)

    def opened(self, clock: Clock, **about: object) -> tuple[ScriptedProvider, MarketDataService]:
        """A source with today's bar, and a service that finds the days before it in its database."""
        db, source = memory_database(), ScriptedProvider(clock, **about)  # type: ignore[arg-type]
        for frame in ("D1", "W1"):
            source.set_closes("RELIANCE.NS", frame, [100, 101, 102, 103, 104])
            service(clock, source, db=db).get_candles("RELIANCE.NS", frame, 5)
        source.series[("RELIANCE.NS", Timeframe.D1)].add(self.TODAY, 104, 107, 103, 106, 500)
        source.calls.clear()
        return source, service(clock, source, db=db)

    @pytest.mark.parametrize("minutes", [0, 270, 275], ids=["open", "at the close", "closing auction"])
    def test_a_chart_from_the_database_has_the_bar_of_today(self, minutes: int) -> None:
        clock = Clock(NSE_OPEN)
        source, md = self.opened(clock)
        clock.advance(minutes=minutes)
        bars = md.get_candles("RELIANCE.NS", "D1", 5)
        assert bars.forming is None and source.calls == []
        shown = md.with_unfinished_bar(bars)
        assert shown.candles == bars.candles
        assert shown.forming is not None and (shown.forming.timestamp, shown.forming.close) == (self.TODAY, 106)

    def test_it_is_asked_for_once_a_minute(self) -> None:
        clock = Clock(NSE_OPEN)
        source, md = self.opened(clock)
        for _ in range(3):
            md.with_unfinished_bar(md.get_candles("RELIANCE.NS", "D1", 5))
        assert len(source.calls) == 1
        clock.advance(seconds=61)
        source.series[("RELIANCE.NS", Timeframe.D1)].closes[-1] = 105
        forming = md.with_unfinished_bar(md.get_candles("RELIANCE.NS", "D1", 5)).forming
        assert forming is not None and forming.close == 105 and len(source.calls) == 2

    def test_nothing_is_asked_where_there_cannot_be_one(self) -> None:
        closed = Clock(SATURDAY)
        end_of_day = {"data_class": DataClass.END_OF_DAY}
        for clock, about in ((closed, {}), (Clock(NSE_OPEN), end_of_day)):
            source, md = self.opened(clock, **about)
            assert md.with_unfinished_bar(md.get_candles("RELIANCE.NS", "D1", 3)).forming is None
            assert source.calls == []

    def test_it_never_comes_from_another_source_and_a_failure_costs_nothing(self) -> None:
        clock = Clock(NSE_OPEN)
        source, md = self.opened(clock)
        bars = md.get_candles("RELIANCE.NS", "D1", 5)
        assert md.with_unfinished_bar(replace(bars, source="another")).forming is None and source.calls == []
        source.failure = ProviderError("down")
        assert md.with_unfinished_bar(bars) == bars

    def test_a_bar_that_was_just_completed_leaves_no_hole(self) -> None:
        clock, db = Clock(datetime(2026, 6, 10, 14, 59, 50, tzinfo=UTC)), memory_database()
        source = ScriptedProvider(clock)
        source.set_closes("BTCUSD", "H1", [1, 2, 3])
        service(clock, source, db=db).get_candles("BTCUSD", "H1", 3)
        md = service(clock, source, db=db)
        assert md.get_candles("BTCUSD", "H1", 3).closes.tolist() == [1, 2, 3]
        clock.advance(seconds=20)
        for hour, close in ((14, 4), (15, 5)):
            source.series[("BTCUSD", Timeframe.H1)].add(self.TODAY.replace(hour=hour), close, close, close, close, 1)
        shown = md.with_unfinished_bar(md.get_candles("BTCUSD", "H1", 3))
        assert (shown.closes.tolist(), shown.forming) == ([1, 2, 3], None)
        clock.advance(seconds=60)
        shown = md.with_unfinished_bar(md.get_candles("BTCUSD", "H1", 3))
        assert shown.closes.tolist() == [2, 3, 4] and shown.forming is not None and shown.forming.close == 5

    def test_the_week_counts_today(self) -> None:
        _, md = self.opened(Clock(NSE_OPEN))
        week = md.with_unfinished_bar(md.get_candles("RELIANCE.NS", "W1", 3)).forming
        assert week is not None and week.timestamp == datetime(2026, 6, 8, tzinfo=UTC)
        # Monday opened at 102, Tuesday closed at 104, and today reached from 103 to 107.
        assert (week.open, week.high, week.low, week.close, week.volume) == (102, 107, 102, 106, 2_500)


class TestResample:
    def test_weekly_bars_use_monday_and_drop_partial_weeks(self) -> None:
        # Ten daily bars from Wednesday 3 June to Friday 12 June.
        clock = Clock(datetime(2026, 6, 12, 23, 0, tzinfo=UTC))
        source = ScriptedProvider(clock)
        source.set_closes("AAPL", "D1", [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0])
        daily = service(clock, source).get_candles("AAPL", "D1", 8)
        weekly = resample(daily, Timeframe.W1, get_instrument("AAPL"), clock())
        assert [c.timestamp for c in weekly.candles] == [datetime(2026, 6, 8, tzinfo=UTC)]
        assert (weekly.candles[0].open, weekly.candles[0].close) == (12.0, 17.0)

    def test_kraken_weeks_start_on_monday_and_the_current_one_is_unfinished(self) -> None:
        clock = Clock(datetime(2026, 12, 29, 2, tzinfo=UTC))  # A Tuesday.

        def answer(request: httpx.Request) -> httpx.Response:
            # Kraken aligns every bar to 1 January 1970, a Thursday.
            step = int(request.url.params["interval"]) * 60
            newest = int(clock().timestamp()) // step
            rows = [[i * step, "10", "12", "9", "11", "10.5", "3", 5] for i in range(newest - 99, newest + 1)]
            return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": rows, "last": 1}})

        client = httpx.Client(transport=httpx.MockTransport(answer))
        weeks = service(clock, KrakenProvider(client=client)).get_candles("BTCUSD", "W1", 10)
        assert {c.timestamp.weekday() for c in weeks.candles} == {0}
        assert weeks.end == datetime(2026, 12, 21, tzinfo=UTC)
        assert weeks.forming is not None and weeks.forming.timestamp == datetime(2026, 12, 28, tzinfo=UTC)

    def test_indian_hours_are_anchored_to_the_open(self) -> None:
        clock = Clock(datetime(2026, 6, 10, 12, 0, tzinfo=UTC))
        source = ScriptedProvider(clock)
        source.set_closes("RELIANCE.NS", "M15", [float(i) for i in range(1, 51)])
        bars = service(clock, source).get_candles("RELIANCE.NS", "M15", 50)
        hourly = resample(bars, Timeframe.H1, get_instrument("RELIANCE.NS"), clock())
        assert {c.timestamp.minute for c in hourly.candles} == {45}

    def test_cannot_split_long_bars(self) -> None:
        series = from_function(lambda i: 100.0 + i, 10, timeframe="H4")
        with pytest.raises(InvalidRequestError):
            resample(series, Timeframe.H1, get_instrument("BTCUSD"), datetime.now(UTC))


class TestCurrencyConversion:
    def test_uses_market_rates_and_crosses(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        source.set_price("USDINR", 88.0, 88.0)
        source.set_price("EURUSD", 1.1, 1.1)
        converter = service(clock, source).converter()
        assert converter.convert(100.0, "USD", "INR") == pytest.approx(8800.0)
        assert converter.convert(8800.0, "INR", "USD") == pytest.approx(100.0)
        assert converter.rate("GBX", "GBP").rate == pytest.approx(0.01)

    def test_tether_is_converted_like_a_currency(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock)
        source.set_price("USDTUSD", 0.999, 0.999)
        source.set_price("USDINR", 90.0, 90.0)
        md = service(clock, SimulatedProvider(True, clock), source)
        assert md.converter().convert(100.0, "USDT", "INR") == pytest.approx(8_991.0)
        assert md.converter(simulated=True).rate("USDT", "USD").rate == pytest.approx(1.0, abs=0.05)

    def test_simulated_rates_are_never_used_for_real_positions(self) -> None:
        clock = Clock()
        md = service(clock, SimulatedProvider(True, clock))
        assert md.converter(simulated=True).rate("EUR", "USD").data_class is DataClass.SIMULATED
        with pytest.raises(MissingFxRateError):
            md.converter().rate("EUR", "USD")

    def test_an_ancient_rate_is_refused(self) -> None:
        clock = Clock()
        source = ScriptedProvider(clock, data_class=DataClass.END_OF_DAY)
        source.set_price("EURUSD", 1.1, 1.1)
        source.quote_time = clock() - timedelta(days=30)
        with pytest.raises(MissingFxRateError):
            service(clock, source).converter().rate("EUR", "USD")


def test_isin_learned_from_an_exchange_file_completes_an_unlisted_share() -> None:
    db = memory_database()
    with db.session() as session:
        session.add(
            InstrumentMasterRecord(
                symbol="SMALLCO.NS", name="Small Company Ltd", isin="INE000X01019", exchange="XNSE", source="udiff"
            )
        )
    instrument = service(Clock(NSE_OPEN), db=db).resolve("smallco.ns")
    assert instrument.name == "Small Company Ltd"
    assert instrument.provider_symbols["upstox"] == "NSE_EQ|INE000X01019"


def test_connection_test_reports_success_and_failure() -> None:
    clock = Clock()
    good, bad = ScriptedProvider(clock, provider_id="good"), ScriptedProvider(clock, provider_id="bad")
    good.set_closes("BTCUSD", "D1", [1.0, 2.0, 3.0, 4.0, 5.0])
    bad.failure = ProviderError("Bad: server error 500.")
    rows = service(clock, good, bad).test_connections()
    assert [(r["id"], r["ok"]) for r in rows] == [("good", True), ("bad", False)]
    assert rows[1]["detail"] == "Bad: server error 500."
