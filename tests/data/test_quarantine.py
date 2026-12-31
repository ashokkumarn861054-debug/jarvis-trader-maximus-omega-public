"""Wrong prices are set aside with their numbers, and used again only when something confirms them."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass, PriceKind, Timeframe
from core.exceptions import NotFoundError, ProviderUnavailableError
from infrastructure.database.models import AuditLogRecord
from services.market_data.providers.base import RawBars
from services.market_data.providers.keyed import FrankfurterProvider
from services.market_data.quality import probable_split
from services.market_data.quarantine import doubtful_bars, limit_for
from services.market_data.service import MarketDataService
from services.market_data.streaming import PriceStream
from services.markets.instruments import get_instrument
from tests.support.database import memory_database
from tests.support.market import NSE_OPEN, WEDNESDAY, Clock, ScriptedProvider
from tests.support.server import SHARE, running_server

BTC = "BTCUSDT"


def scripted(clock: Clock, *closes: float, symbol: str = SHARE, **kwargs: Any) -> ScriptedProvider:
    provider = ScriptedProvider(clock, **kwargs)
    provider.set_closes(symbol, Timeframe.D1, closes)
    return provider


def calm(count: int = 60, price: float = 1000.0) -> list[float]:
    """Closes that stay within about one percent."""
    return [price * (1 + 0.01 * float(x)) for x in np.random.default_rng(7).uniform(-1, 1, count)]


def service(clock: Clock, *providers: ScriptedProvider, db: Any = None) -> MarketDataService:
    return MarketDataService(providers, db=db, clock=clock, monotonic=clock.monotonic)


class TestBars:
    def test_a_price_that_jumps_away_and_back_is_set_aside_with_its_numbers(self) -> None:
        clock, db = Clock(NSE_OPEN), memory_database()
        provider = scripted(clock, *calm())
        bars = provider.series[(SHARE, Timeframe.D1)]
        bars.highs[30] = bars.closes[30] * 1.9
        bars.lows[40] = bars.closes[40] * 0.4
        data = service(clock, provider, db=db)

        series = data.get_candles(SHARE, "D1", 60)

        assert len(series) == 58
        assert {bars.stamps[30], bars.stamps[40]}.isdisjoint(c.timestamp for c in series.candles)
        assert series.quality["set_aside"] == 2
        assert "2 doubtful bars were set aside and not used." in series.quality["issues"]
        assert series.steps[-1] == "2 doubtful bars set aside"
        kept = {r["at"]: r for r in data.quarantine.all()}
        spike = kept[bars.stamps[30].isoformat()]
        assert spike["values"]["high"] == pytest.approx(bars.highs[30])
        assert spike["reason"] == "far_from_neighbours"
        assert spike["state"] == "held"
        assert "the next bar was back at the old price" in spike["detail"]

    def test_the_same_bar_is_written_down_once(self) -> None:
        clock, db = Clock(NSE_OPEN), memory_database()
        provider = scripted(clock, *calm())
        provider.series[(SHARE, Timeframe.D1)].highs[30] *= 2
        data = service(clock, provider, db=db)
        for _ in range(3):
            data.get_candles(SHARE, "D1", 60)
            data.clear_cache()
        assert len(data.quarantine.all()) == 1

    def test_a_sudden_newest_bar_waits_for_the_next_one(self) -> None:
        clock = Clock(NSE_OPEN)
        crashed = service(clock, scripted(clock, *calm(), 600.0))
        assert len(crashed.get_candles(SHARE, "D1", 61)) == 60
        confirmed = service(clock, scripted(clock, *calm(), 600.0, 605.0))
        assert confirmed.get_candles(SHARE, "D1", 62).candles[-2].close == 600.0

    def test_a_sudden_newest_bar_is_used_once_the_newest_price_was_believed(self) -> None:
        clock = Clock(NSE_OPEN)
        provider = scripted(clock, *calm(), 600.0)
        data = service(clock, provider)
        provider.set_price(SHARE, 601.0)
        # Nothing is stored here, so this first price has no yardstick and is believed.
        assert data.get_quote(SHARE).doubt is None
        assert data.get_candles(SHARE, "D1", 61).candles[-1].close == 600.0

    def test_one_tick_of_a_very_cheap_share_is_no_jump(self) -> None:
        clock = Clock(NSE_OPEN)
        closes = [0.15] * 60
        closes[30] = 0.20
        assert len(service(clock, scripted(clock, *closes)).get_candles(SHARE, "D1", 60)) == 60

    def test_a_volatility_index_may_double_in_a_day(self) -> None:
        assert limit_for(get_instrument("INDIAVIX")) > 1.0
        assert limit_for(get_instrument(SHARE)) == 0.25

    @pytest.mark.parametrize("seed", range(8))
    def test_ordinary_wild_markets_lose_no_bar(self, seed: int) -> None:
        clock = Clock(WEDNESDAY)
        moves = np.random.default_rng(seed).standard_t(3, 700) * 0.03
        closes = [float(c) for c in 50_000 * np.exp(np.cumsum(np.clip(moves, -0.3, 0.3)))]
        series = service(clock, scripted(clock, *closes, symbol=BTC)).get_candles(BTC, "D1", 700)
        assert not doubtful_bars(series.candles, limit_for(get_instrument(BTC)), newest=False)

    def test_an_answer_full_of_impossible_rows_is_refused_as_a_whole(self) -> None:
        clock, db = Clock(NSE_OPEN), memory_database()
        bad, good = scripted(clock, *calm(), provider_id="bad"), scripted(clock, *calm(), provider_id="good")
        for i in range(0, 60, 5):
            bad.series[(SHARE, Timeframe.D1)].highs[i] = 1.0
        assert service(clock, bad, good, db=db).get_candles(SHARE, "D1", 60).source == "good"
        alone = service(clock, bad)
        with pytest.raises(ProviderUnavailableError, match="12 of 60 bars were impossible"):
            alone.get_candles(SHARE, "D1", 60)

    def test_impossible_rows_are_kept_with_the_reason(self) -> None:
        clock, db = Clock(NSE_OPEN), memory_database()
        provider = scripted(clock, *calm())
        provider.series[(SHARE, Timeframe.D1)].lows[20] = -5.0
        data = service(clock, provider, db=db)
        assert len(data.get_candles(SHARE, "D1", 60)) == 59
        (row,) = data.quarantine.all(instrument=SHARE)
        assert (row["reason"], row["values"]["low"]) == ("non_positive_price", -5.0)

    def test_simulated_prices_are_not_judged(self) -> None:
        clock = Clock(NSE_OPEN)
        provider = scripted(clock, *calm(), data_class=DataClass.SIMULATED)
        provider.series[(SHARE, Timeframe.D1)].highs[30] *= 2
        assert len(service(clock, provider).get_candles(SHARE, "D1", 60, allow_simulated=True)) == 60


class TestDecisions:
    def test_a_released_bar_is_used_and_can_be_held_again(self) -> None:
        clock, db = Clock(NSE_OPEN), memory_database()
        provider = scripted(clock, *calm())
        provider.series[(SHARE, Timeframe.D1)].highs[30] *= 2
        data = service(clock, provider, db=db)
        data.get_candles(SHARE, "D1", 60)
        (row,) = data.quarantine.all()

        assert data.quarantine.decide(row["id"], release=True, actor="admin")["state"] == "released"
        data.clear_cache()
        assert len(data.get_candles(SHARE, "D1", 60)) == 60
        data.quarantine.decide(row["id"], release=False, actor="admin")
        data.clear_cache()
        assert len(data.get_candles(SHARE, "D1", 60)) == 59

        with db.read_session() as session:
            events = [e.event_type for e in session.query(AuditLogRecord).order_by(AuditLogRecord.id)]
        assert events[-2:] == ["PRICE_RELEASED", "PRICE_HELD"]

    def test_an_unknown_record_is_refused(self) -> None:
        clock = Clock(NSE_OPEN)
        with pytest.raises(NotFoundError):
            service(clock, db=memory_database()).quarantine.decide("nothing", release=True, actor="admin")

    def test_only_an_administrator_decides(self, tmp_path: Path) -> None:
        with running_server(tmp_path) as server:
            admin, trader = server.person(), server.person("trader", role="trader")
            server.provider.series[(SHARE, Timeframe.D1)].highs[200] *= 3
            server.container.market_data.clear_cache()
            assert trader.get(f"/markets/ohlcv/{SHARE}?timeframe=D1&count=400").status_code == 200
            (row,) = trader.get(f"/data/set-aside?symbol={SHARE}").json()
            assert trader.post(f"/data/set-aside/{row['id']}/release").status_code == 403
            assert admin.post(f"/data/set-aside/{row['id']}/release").json()["state"] == "released"
            assert admin.post(f"/data/set-aside/{row['id']}/hold").json()["state"] == "held"
            assert admin.post("/data/set-aside/nothing/release").status_code == 404


class TestNewestPrice:
    def make(self, *names: str) -> tuple[Clock, list[ScriptedProvider], MarketDataService]:
        clock = Clock(WEDNESDAY)
        providers = [scripted(clock, *calm(), symbol=BTC, provider_id=name) for name in names or ("one",)]
        for provider in providers:
            provider.set_price(BTC, 1000.0)
        data = service(clock, *providers, db=memory_database())
        assert data.get_quote(BTC).doubt is None
        return clock, providers, data

    @staticmethod
    def next_quote(clock: Clock, data: MarketDataService, seconds: float = 10) -> MarketQuote:
        clock.advance(seconds=seconds)
        return data.get_quote(BTC)

    def test_a_far_jump_counts_as_out_of_date_until_it_has_stayed_two_minutes(self) -> None:
        clock, (provider,), data = self.make()
        provider.set_price(BTC, 1600.0)
        quote = self.next_quote(clock, data)
        assert quote.is_stale
        assert quote.stale_reason is not None
        assert quote.stale_reason.startswith("it is 60% away from the last price that was believed")
        assert self.next_quote(clock, data, 60).is_stale
        assert not self.next_quote(clock, data, 61).is_stale
        (row,) = data.quarantine.all()
        assert row["values"] == {"price": 1600.0, "believed": 1000.0}

    def test_a_frozen_wrong_price_never_confirms_itself(self) -> None:
        clock, (provider,), data = self.make()
        provider.set_price(BTC, 1600.0)
        provider.quote_time = clock.now + timedelta(seconds=5)
        self.next_quote(clock, data)
        assert self.next_quote(clock, data, 180).doubt is not None

    def test_a_second_source_confirms_or_corrects_it(self) -> None:
        clock, (first, second), data = self.make("one", "two")
        first.set_price(BTC, 1600.0)
        corrected = self.next_quote(clock, data)
        assert (corrected.provider, corrected.last, corrected.is_stale) == ("two", 1000.0, False)
        second.set_price(BTC, 1610.0)
        confirmed = self.next_quote(clock, data)
        assert (confirmed.provider, confirmed.is_stale) == ("two", False)

    def test_a_price_that_returns_is_believed_at_once(self) -> None:
        clock, (provider,), data = self.make()
        provider.set_price(BTC, 10.0)
        assert self.next_quote(clock, data).is_stale
        provider.set_price(BTC, 1003.0)
        assert not self.next_quote(clock, data).is_stale

    def test_after_a_quiet_time_the_stored_close_is_the_yardstick(self) -> None:
        clock, (provider,), data = self.make()
        data.get_candles(BTC, "D1", 60)
        provider.set_price(BTC, 2500.0)
        assert self.next_quote(clock, data, 3600).doubt is not None

    def test_releasing_the_price_believes_it(self) -> None:
        clock, (provider,), data = self.make()
        provider.set_price(BTC, 1600.0)
        self.next_quote(clock, data)
        data.quarantine.decide(data.quarantine.all()[0]["id"], release=True, actor="admin")
        assert not self.next_quote(clock, data).is_stale

    def test_no_order_is_filled_at_a_doubtful_price(self, tmp_path: Path) -> None:
        with running_server(tmp_path) as server:
            person = server.person()
            assert person.get(f"/markets/quote/{SHARE}").json()["doubt"] is None
            server.provider.set_price(SHARE, 400.0)
            server.container.market_data.clear_cache()
            order = {"instrument": SHARE, "side": "BUY", "quantity_lots": 1, "stop_loss": 380.0}
            refused = person.post("/demo/orders", json={**order, "idempotency_key": "doubtful-0001"})
            assert refused.status_code == 422, refused.text
            assert "away from the last price that was believed" in refused.text
            assert not [o for o in person.get("/demo/orders").json() if o["status"] == "FILLED"]


class TestOrigin:
    def test_a_series_names_its_source_and_everything_done_to_it(self) -> None:
        clock = Clock(WEDNESDAY)
        provider = scripted(clock, *calm(), symbol=BTC, provider_id="binance")
        origin = service(clock, provider).get_candles(BTC, "D1", 60).provenance()
        assert origin["price_kind"] == "last"
        assert (origin["currency"], origin["timezone"], origin["source_symbol"]) == ("USDT", "UTC", "BTCUSDT")
        assert origin["steps"] == ["60 D1 bars received from Scripted source"]

    def test_weekly_bars_say_what_they_were_made_from(self) -> None:
        clock = Clock(WEDNESDAY)
        provider = scripted(clock, *calm(400))
        provider.capabilities = provider.capabilities.__class__(
            features=provider.capabilities.features, timeframes=(Timeframe.D1,), max_bars_per_call=5000,
            data_class=DataClass.END_OF_DAY,
        )  # fmt: skip
        steps = service(clock, provider).get_candles(SHARE, "W1", 20).steps
        assert steps[-1] == "D1 bars combined into W1 bars"

    def test_a_daily_reference_rate_is_not_called_a_trade(self) -> None:
        provider = FrankfurterProvider()
        assert provider.price_kind_of(get_instrument("EUR/USD")) is PriceKind.REFERENCE

    def test_a_price_taken_from_the_last_bar_is_a_close(self) -> None:
        clock = Clock(WEDNESDAY)
        provider = scripted(clock, *calm(), features=frozenset())
        provider.capabilities = provider.capabilities.__class__(
            features=ScriptedProvider(clock).capabilities.features - {_quote()}, timeframes=tuple(Timeframe),
            max_bars_per_call=5000, data_class=DataClass.END_OF_DAY,
        )  # fmt: skip
        assert service(clock, provider).get_quote(SHARE).price_kind is PriceKind.CLOSE

    @pytest.mark.parametrize(
        ("before", "after", "name"),
        [(1000, 500, "2 for 1"), (1000, 201, "5 for 1"), (900, 600, "3 for 2"), (1000, 700, None), (1000, 1000, None)],
    )
    def test_a_probable_split_is_named(self, before: float, after: float, name: str | None) -> None:
        assert probable_split(before, after) == name

    def test_the_quality_report_dates_a_probable_split(self) -> None:
        clock = Clock(NSE_OPEN)
        closes = [*calm(60), *calm(60, 200.0)]
        series = service(clock, scripted(clock, *closes)).get_candles(SHARE, "D1", 120)
        assert len(series) == 120
        day = series.candles[60].timestamp.date()
        assert any(f"On {day} the price fell as in a split of 5 for 1" in issue for issue in series.quality["issues"])
        assert series.quality["grade"] in {"good", "usable"}


def _quote() -> Any:
    from services.market_data.providers.base import Feature

    return Feature.QUOTE


class _Socket:
    def __init__(self, messages: list[str]) -> None:
        self.messages = messages

    async def __aenter__(self) -> _Socket:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def recv(self) -> str:
        if self.messages:
            return self.messages.pop(0)
        await asyncio.sleep(3600)
        raise AssertionError


def ticker(at: datetime, last: float) -> str:
    body = {"e": "24hrTicker", "E": at.timestamp() * 1000, "b": str(last - 1), "a": str(last + 1), "c": str(last)}
    return json.dumps(body)


def test_the_live_stream_drops_late_updates_and_reports_missed_ones() -> None:
    clock = Clock(WEDNESDAY)
    provider = scripted(clock, *calm(), symbol=BTC, provider_id="binance")
    start = datetime(2026, 6, 10, 11, 59, tzinfo=UTC)
    messages = [
        ticker(start, 1000.0), ticker(start + timedelta(seconds=2), 1001.0),
        ticker(start + timedelta(seconds=1), 990.0),  # Late: a newer one is out already.
        ticker(start + timedelta(seconds=40), 1002.0),  # 38 seconds were missed.
        ticker(start + timedelta(seconds=41), 3000.0),  # Far away, and nothing confirms it.
    ]  # fmt: skip
    stream = PriceStream(service(clock, provider), connect=lambda *_a, **_k: _Socket(messages))

    async def collect() -> list[dict[str, Any]]:
        events = []
        async for event in stream.subscribe(BTC):
            events.append(event)
            if event.get("last") == 3000.0:
                break
        await stream.close()
        return events

    events = asyncio.run(asyncio.wait_for(collect(), 20))
    assert [e["last"] for e in events if e["type"] == "quote"] == [1000.0, 1001.0, 1002.0, 3000.0]
    (gap,) = [e for e in events if e["type"] == "gap"]
    assert gap["seconds"] == 38
    assert [e["doubtful"] for e in events if e["type"] == "quote"] == [False, False, False, True]
    assert events[-1]["is_stale"]


def test_raw_bars_know_their_length() -> None:
    assert len(RawBars()) == 0


class TestSplits:
    """After a split a source restates its older prices, so what was stored before does not fit any more."""

    def serve(self, clock: Clock, *closes: float) -> tuple[ScriptedProvider, Any, MarketDataService]:
        provider, db = scripted(clock, *closes), memory_database()
        return provider, db, service(clock, provider, db=db)

    def test_stored_bars_in_the_old_scale_are_removed(self) -> None:
        clock = Clock(NSE_OPEN)
        provider, db, data = self.serve(clock, *calm(120))
        assert len(data.get_candles(SHARE, "D1", 120)) == 120

        # A day later the source sends only the last forty bars, at a fifth of the old price: a split of 5 for 1.
        clock.advance(days=1)
        provider.set_closes(SHARE, Timeframe.D1, calm(121, 200.0)[-40:])
        data.clear_cache()
        series = data.get_candles(SHARE, "D1", 120)

        assert len(series) == 40
        assert max(c.close for c in series.candles) < 210
        with db.read_session() as session:
            (event,) = session.query(AuditLogRecord).filter_by(event_type="PRICE_HISTORY_RESTATED")
        details = event.payload_json
        assert (details["instrument"], details["factor"], details["removed_bars"]) == (SHARE, pytest.approx(0.2), 81)

    def test_a_small_correction_keeps_the_history(self) -> None:
        clock = Clock(NSE_OPEN)
        provider, _db, data = self.serve(clock, *calm(120))
        data.get_candles(SHARE, "D1", 120)
        clock.advance(days=1)
        provider.set_closes(SHARE, Timeframe.D1, [c * 1.001 for c in calm(121)[-40:]])
        data.clear_cache()
        assert len(data.get_candles(SHARE, "D1", 120)) == 120
