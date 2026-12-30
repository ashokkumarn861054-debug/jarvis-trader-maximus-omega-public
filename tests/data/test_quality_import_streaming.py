"""Data cleaning, file import, storage, and live fan-out."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import websockets

from core.contracts.schemas import OHLCVCandle
from core.contracts.vocabulary import DataClass, Timeframe
from core.exceptions import DataQualityError, InvalidRequestError, RateLimitExceededError
from services.market_data import importers, storage
from services.market_data.providers.base import RawBars
from services.market_data.providers.crypto import BinanceProvider
from services.market_data.providers.simulated import SimulatedProvider, bar_open_times
from services.market_data.quality import assess_quality, bar_close_time, clean_bars, count_missing_bars
from services.market_data.service import MarketDataService
from services.market_data.streaming import PriceStream, parse_binance_ticker
from services.markets.calendars import get_calendar
from services.markets.instruments import get_instrument
from tests.support.database import memory_database
from tests.support.market import WEDNESDAY, Clock, ScriptedProvider, random_walk

NAN = float("nan")
CRYPTO = get_calendar("24X7")


def hourly(*rows: tuple[int, float, float, float, float, float]) -> RawBars:
    bars = RawBars()
    for hour, o, h, low, c, v in rows:
        bars.add(datetime(2026, 6, 10, hour, tzinfo=UTC), o, h, low, c, v)
    return bars


class TestCleaning:
    def test_impossible_rows_are_dropped_and_counted_never_repaired(self) -> None:
        raw = hourly(
            (1, 10, 12, 9, 11, 1),
            (2, NAN, 12, 9, 11, 1),
            (3, 10, 9, 8, 11, 1),
            (4, 10, 12, 11, 11, 1),
            (5, -1, 12, -2, 11, 1),
            (6, 10, 12, 9, 11, -5),
        )
        result = clean_bars(raw, Timeframe.H1, CRYPTO, WEDNESDAY)
        assert [c.timestamp.hour for c in result.candles] == [1]
        assert result.dropped == {
            "not_a_number": 1,
            "impossible_range": 2,
            "non_positive_price": 1,
            "negative_volume": 1,
        }

    def test_order_duplicates_and_future_rows(self) -> None:
        raw = hourly((3, 3, 3, 3, 3, 1), (1, 1, 1, 1, 1, 1), (3, 4, 4, 4, 4, 1), (20, 9, 9, 9, 9, 1))
        result = clean_bars(raw, Timeframe.H1, CRYPTO, WEDNESDAY)
        assert [(c.timestamp.hour, c.close) for c in result.candles] == [(1, 1.0), (3, 4.0)]
        assert result.dropped == {"duplicate_timestamp": 1, "future_timestamp": 1}

    def test_rounding_noise_is_tolerated(self) -> None:
        raw = hourly((1, 10.0, 10.0 - 1e-10, 9.0, 10.0, 1))
        assert len(clean_bars(raw, Timeframe.H1, CRYPTO, WEDNESDAY).candles) == 1

    def test_daily_close_waits_for_the_closing_auction(self) -> None:
        nse = get_calendar("XNSE")
        day = datetime(2026, 6, 10, tzinfo=UTC)
        assert bar_close_time(day, Timeframe.D1, nse) == datetime(2026, 6, 10, 10, 10, tzinfo=UTC)
        assert (
            bar_close_time(datetime(2026, 6, 8, tzinfo=UTC), Timeframe.W1, nse).date() == datetime(2026, 6, 12).date()
        )
        # The last trading day of May 2026 is Friday 29 May.
        assert bar_close_time(datetime(2026, 5, 1, tzinfo=UTC), Timeframe.MN1, nse).day == 29

    def test_a_bar_dated_on_a_weekend_is_not_final_until_that_date_is_over(self) -> None:
        fx = get_calendar("FX")
        sunday = datetime(2026, 6, 14, tzinfo=UTC)
        assert bar_close_time(sunday, Timeframe.D1, fx) == datetime(2026, 6, 15, tzinfo=UTC)
        raw = RawBars()
        for day in (11, 12, 14):
            raw.add(datetime(2026, 6, day, tzinfo=UTC), 1.1, 1.2, 1.0, 1.15, 0)
        # Sunday 22:00 UTC: the market has reopened and the Sunday bar is still being formed.
        result = clean_bars(raw, Timeframe.D1, fx, datetime(2026, 6, 14, 22, 0, tzinfo=UTC))
        assert [c.timestamp.day for c in result.candles] == [11, 12]
        assert result.forming is not None and result.forming.timestamp.day == 14


class TestQualityScore:
    def test_weekend_dated_daily_bars_are_reported(self) -> None:
        fx = get_calendar("FX")
        candles = [
            OHLCVCandle(timestamp=datetime(2026, 6, day, tzinfo=UTC), open=1, high=2, low=1, close=2, volume=0)
            for day in (11, 12, 13, 14, 15)
        ]
        report = assess_quality(candles, Timeframe.D1, fx, datetime(2026, 6, 16, tzinfo=UTC), expects_volume=False)
        assert report.metrics["closed_day_bars"] == 2
        assert any("weekend or holiday" in issue for issue in report.issues)
        assert report.score == 98

    def test_clean_series_scores_full_marks(self) -> None:
        series = random_walk(200, begin=WEDNESDAY - timedelta(hours=200))
        report = assess_quality(series.candles, Timeframe.H1, CRYPTO, WEDNESDAY, requested=200)
        assert report.score == 100 and report.issues == ()

    def test_gaps_are_found_with_the_calendar(self) -> None:
        series = random_walk(200, begin=WEDNESDAY - timedelta(hours=200))
        holes = tuple(c for i, c in enumerate(series.candles) if not 50 <= i < 70)
        report = assess_quality(holes, Timeframe.H1, CRYPTO, WEDNESDAY)
        assert report.metrics["missing_bars"] == 20 and report.score <= 90

    def test_weekends_and_holidays_are_not_gaps(self) -> None:
        nse = get_calendar("XNSE")
        clock = Clock(datetime(2026, 6, 30, 12, 0, tzinfo=UTC))
        stamps = [s for s in bar_open_times(nse, Timeframe.D1, 60, clock())]
        candles = [OHLCVCandle(timestamp=s, open=1, high=2, low=1, close=2, volume=1) for s in stamps]
        assert count_missing_bars(candles, Timeframe.D1, nse) == 0
        del candles[10]
        assert count_missing_bars(candles, Timeframe.D1, nse) == 1

    def test_unknown_holidays_give_no_gap_count(self) -> None:
        tokyo = get_calendar("XTKS")
        candles = [
            OHLCVCandle(timestamp=datetime(2026, 1, d, tzinfo=UTC), open=1, high=1, low=1, close=1, volume=1)
            for d in (5, 9)
        ]
        assert count_missing_bars(candles, Timeframe.D1, tokyo) is None

    def test_split_sized_jump_is_flagged(self) -> None:
        series = random_walk(200, begin=WEDNESDAY - timedelta(hours=200))
        halved = [
            c if i < 100 else c.model_copy(update={k: getattr(c, k) / 2 for k in ("open", "high", "low", "close")})
            for i, c in enumerate(series.candles)
        ]
        report = assess_quality(halved, Timeframe.H1, CRYPTO, WEDNESDAY)
        assert report.metrics["outlier_moves"] == 1 and any("splits" in i for i in report.issues)

    def test_no_bars_scores_zero(self) -> None:
        assert assess_quality([], Timeframe.H1, CRYPTO, WEDNESDAY).score == 0


class TestCsvImport:
    def test_common_layouts(self) -> None:
        plain = b'Date,Open,High,Low,Close,Volume\n2026-01-02,1,2,0.5,1.5,"1,000"\n'
        bars = importers.parse_ohlcv_csv(plain, Timeframe.D1)
        assert bars.stamps == [datetime(2026, 1, 2, tzinfo=UTC)] and bars.volumes == [1000.0]
        semicolons = b"timestamp;o;h;l;c\n1767225600;1;2;0.5;1.5\n"
        assert importers.parse_ohlcv_csv(semicolons, Timeframe.H1).stamps == [datetime(2026, 1, 1, tzinfo=UTC)]
        metatrader = (
            b"<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICK_VOLUME>\n2026.01.02\t09:15:00\t1\t2\t0.5\t1.5\t7\n"
        )
        bars = importers.parse_ohlcv_csv(metatrader, Timeframe.M15, timezone="Asia/Kolkata")
        assert bars.stamps == [datetime(2026, 1, 2, 3, 45, tzinfo=UTC)]

    def test_local_times_need_the_right_zone(self) -> None:
        rows = b"datetime,open,high,low,close\n2026-06-10 09:30:00,1,1,1,1\n"
        bars = importers.parse_ohlcv_csv(rows, Timeframe.H1, timezone="America/New_York")
        assert bars.stamps == [datetime(2026, 6, 10, 13, 30, tzinfo=UTC)]
        with pytest.raises(InvalidRequestError, match="Unknown time zone"):
            importers.parse_ohlcv_csv(rows, Timeframe.H1, timezone="Mars/Olympus")

    def test_ambiguous_dates_are_refused_unless_the_format_is_given(self) -> None:
        rows = b"date,open,high,low,close\n03/04/2026,1,1,1,1\n"
        with pytest.raises(InvalidRequestError, match="more than one way"):
            importers.parse_ohlcv_csv(rows, Timeframe.D1)
        bars = importers.parse_ohlcv_csv(rows, Timeframe.D1, date_format="%d/%m/%Y")
        assert bars.stamps == [datetime(2026, 4, 3, tzinfo=UTC)]

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            (b"", "empty"),
            (b"date,open,high,low\n2026-01-01,1,1,1\n", "no column for: close"),
            (b"date,open,high,low,close\n", "no rows"),
            (b"date,open,high,low,close\n2026-01-01,1\n", "Row 2 has fewer columns"),
        ],
    )
    def test_broken_files_are_explained(self, content: bytes, message: str) -> None:
        with pytest.raises(InvalidRequestError, match=message):
            importers.parse_ohlcv_csv(content, Timeframe.D1)

    def test_zip_rules(self) -> None:
        def pack(**files: bytes) -> bytes:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in files.items():
                    archive.writestr(name.replace("_", "."), data)
            return buffer.getvalue()

        assert importers.unpack("x.zip", pack(a_csv=b"hello")) == ("a.csv", b"hello")
        assert importers.unpack("x.csv", b"plain") == ("x.csv", b"plain")
        with pytest.raises(InvalidRequestError, match="exactly one CSV"):
            importers.unpack("x.zip", pack(a_csv=b"1", b_csv=b"2"))
        with pytest.raises(InvalidRequestError, match="damaged"):
            importers.unpack("x.zip", b"PK\x03\x04 nonsense")

    def test_zip_bomb_is_stopped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(importers, "MAX_UNPACKED_BYTES", 1000)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("a.csv", b"0" * 5_000_000)
        assert len(buffer.getvalue()) < 10_000
        with pytest.raises(InvalidRequestError, match="too large"):
            importers.unpack("x.zip", buffer.getvalue())


UDIFF_HEADER = (
    "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,"
    "FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,"
    "TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4"
)


def udiff_row(symbol: str, series: str = "EQ", close: str = "105.00", day: str = "2026-06-10", src: str = "NSE") -> str:
    return (
        f"{day},{day},CM,{src},STK,1,INE000A01010,{symbol},{series},,,,,{symbol} LTD,100.00,110.00,95.00,{close},"
        f"{close},99.00,,{close},,,1000,105000.00,42,F1,1,,,,,"
    )


class TestExchangeFile:
    def content(self, *rows: str) -> bytes:
        return ("\n".join([UDIFF_HEADER, *rows]) + "\n").encode()

    def test_only_ordinary_shares_are_read(self) -> None:
        content = self.content(
            udiff_row("ALPHA"), udiff_row("ALPHA", "BL", "300.00"), udiff_row("BOND", "N1"), udiff_row("BETA", "BE")
        )
        assert importers.looks_like_udiff(content)
        parsed = importers.parse_udiff_cash(content)
        assert [(r.symbol, r.close, r.series) for r in parsed.rows] == [
            ("ALPHA.NS", 105.0, "EQ"),
            ("BETA.NS", 105.0, "BE"),
        ]
        assert parsed.skipped == {"other_segment_or_series": 2}
        bars = importers.udiff_bars(parsed.rows)
        assert bars["ALPHA.NS"].stamps == [datetime(2026, 6, 10, tzinfo=UTC)]

    def test_bse_rows_get_the_bse_suffix(self) -> None:
        assert importers.parse_udiff_cash(self.content(udiff_row("ALPHA", "A", src="BSE"))).rows[0].symbol == "ALPHA.BO"

    def test_mixed_days_and_other_files_are_refused(self) -> None:
        with pytest.raises(DataQualityError, match="mixes trading days"):
            importers.parse_udiff_cash(self.content(udiff_row("A"), udiff_row("B", day="2026-06-11")))
        with pytest.raises(InvalidRequestError, match="Missing columns"):
            importers.parse_udiff_cash(b"a,b\n1,2\n")

    def test_imported_file_serves_later_requests(self) -> None:
        clock = Clock(datetime(2026, 6, 11, 2, 0, tzinfo=UTC))
        md = MarketDataService((), db=memory_database(), clock=clock)
        raw = RawBars()
        for day in range(1, 11):
            if datetime(2026, 6, day).weekday() < 5:
                raw.add(datetime(2026, 6, day, tzinfo=UTC), 100, 110, 95, 100 + day, 1000)
        series, quality = md.import_bars("RELIANCE.NS", Timeframe.D1, raw, "file:test")
        assert quality["score"] == 100 and series.data_class is DataClass.HISTORICAL_FILE
        again = md.get_candles("RELIANCE.NS", "D1", 5)
        assert again.source == "file:test" and again.candles[-1].close == 110
        quote = md.get_quote("RELIANCE.NS")
        assert quote.data_class is DataClass.HISTORICAL_FILE and quote.last == 110 and not quote.is_stale


class TestStorage:
    def test_repeated_import_updates_instead_of_duplicating(self) -> None:
        db = memory_database()
        row = {
            "symbol": "X", "timeframe": "D1", "source": "s", "data_class": "end_of_day", "ts": 0,
            "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0,
        }  # fmt: skip
        with db.session() as session:
            storage.upsert_bars(session, [row])
            storage.upsert_bars(session, [{**row, "close": 2.0, "high": 2.0}])
        with db.read_session() as session:
            series = storage.load_series(session, "X", Timeframe.D1, 10)
        assert series is not None and [c.close for c in series.candles] == [2.0]

    def test_delete(self) -> None:
        db = memory_database()
        with db.session() as session:
            storage.save_series(session, random_walk(1200, data_class=DataClass.END_OF_DAY))
        with db.session() as session:
            assert storage.coverage(session)[0].bars == 1200
            assert storage.delete_bars(session, "BTCUSD", "fixture") == 1200
            assert storage.coverage(session) == []


class TestSimulatedFeed:
    def test_quote_agrees_with_the_bar_that_contains_it(self) -> None:
        clock = Clock(datetime(2026, 6, 10, 15, 37, tzinfo=UTC))
        md = MarketDataService([SimulatedProvider(True, clock)], clock=clock, monotonic=clock.monotonic)
        quote = md.get_quote("EURUSD")
        forming = md.get_candles("EURUSD", "H1", 5).forming
        assert forming is not None
        assert forming.low - 0.0002 <= quote.mid <= forming.high + 0.0002
        assert forming.close == pytest.approx(quote.mid, abs=0.0002)

    def test_same_moment_gives_the_same_price(self) -> None:
        clock = Clock()
        first = SimulatedProvider(True, clock).fetch_candles(get_instrument("AAPL"), Timeframe.D1, 50)
        second = SimulatedProvider(True, clock).fetch_candles(get_instrument("AAPL"), Timeframe.D1, 50)
        assert first == second

    def test_there_is_no_direction_to_choose(self) -> None:
        """The old feed let the caller pick an up or down trend. This one takes no such argument."""
        clock = Clock()
        md = MarketDataService([SimulatedProvider(True, clock)], clock=clock)
        with pytest.raises(TypeError):
            md.get_candles("EURUSD", "H1", 50, regime="trend_up")  # type: ignore[call-arg]

    def test_bars_follow_the_venue_calendar(self) -> None:
        clock = Clock(datetime(2026, 6, 15, 12, 0, tzinfo=UTC))
        md = MarketDataService([SimulatedProvider(True, clock)], clock=clock)
        assert all(c.timestamp.weekday() < 5 for c in md.get_candles("RELIANCE.NS", "D1", 40).candles)
        assert {c.timestamp.weekday() for c in md.get_candles("BTCUSD", "D1", 40).candles} == set(range(7))


class TestStreaming:
    def test_ticker_message(self) -> None:
        good = {"e": "24hrTicker", "E": 1767225600000, "s": "BTCUSDT", "c": "100", "b": "99", "a": "101"}
        quote = parse_binance_ticker(json.dumps(good), get_instrument("BTCUSDT"))
        assert quote is not None and (quote.bid, quote.ask, quote.last) == (99.0, 101.0, 100.0)
        for bad in ("not json", "[]", json.dumps({**good, "e": "trade"}), json.dumps({**good, "b": "102"})):
            assert parse_binance_ticker(bad, get_instrument("BTCUSDT")) is None

    def test_polling_shares_one_upstream_and_skips_repeats(self) -> None:
        async def scenario() -> tuple[list[dict[str, Any]], int]:
            clock = Clock()
            source = ScriptedProvider(clock)
            source.set_price("BTCUSD", 100.0, 101.0)
            md = MarketDataService([source], clock=clock)
            stream = PriceStream(md, poll_seconds=0.01, heartbeat_seconds=0.05)
            seen: list[dict[str, Any]] = []

            async def listen() -> None:
                async for event in stream.subscribe("btc-usd"):
                    seen.append(event)
                    if event["type"] == "heartbeat":
                        return

            await asyncio.gather(listen(), listen())
            await stream.close()
            return seen, len(source.calls)

        seen, calls = asyncio.run(scenario())
        assert [e["type"] for e in seen].count("quote") == 2, "one per listener, repeats skipped"
        assert calls == 1
        assert seen[0]["bid"] == 100.0 and seen[0]["data_class"] == "live"

    def test_missing_price_is_reported_not_filled_in(self) -> None:
        async def scenario() -> dict[str, Any]:
            stream = PriceStream(MarketDataService(()), poll_seconds=0.01)
            async for event in stream.subscribe("EURUSD"):
                await stream.close()
                return event
            raise AssertionError

        event = asyncio.run(scenario())
        assert event["type"] == "status" and event["state"] == "no_data" and "No price for EURUSD" in event["detail"]

    def test_slow_listener_loses_the_oldest_updates(self) -> None:
        async def scenario() -> tuple[int, float]:
            clock = Clock()
            source = ScriptedProvider(clock)
            source.set_price("BTCUSD", 1.0, 2.0)
            stream = PriceStream(MarketDataService([source], clock=clock), poll_seconds=60)
            events = stream.subscribe("BTCUSD")
            await events.__anext__()
            channel = stream._channels["BTCUSD"]
            for i in range(200):
                stream._publish(channel, {"type": "quote", "bid": float(i), "ask": 0.0, "timestamp": str(i)})
            queue = next(iter(channel.listeners))
            size = queue.qsize()
            first = (await events.__anext__())["bid"]
            await events.aclose()
            return size, first

        size, first = asyncio.run(scenario())
        assert size == PriceStream.QUEUE_SIZE and first == 200 - PriceStream.QUEUE_SIZE

    def test_symbol_limit(self) -> None:
        async def scenario() -> None:
            stream = PriceStream(MarketDataService(()), max_symbols=1, poll_seconds=60)
            first = stream.subscribe("BTCUSD")
            await first.__anext__()
            try:
                with pytest.raises(RateLimitExceededError):
                    await stream.subscribe("ETHUSD").__anext__()
            finally:
                await first.aclose()
            assert stream.active_symbols == []

        asyncio.run(scenario())

    def test_one_person_cannot_take_every_place(self) -> None:
        async def scenario() -> None:
            stream = PriceStream(MarketDataService(()), max_per_person=2, poll_seconds=60)
            mine = [stream.subscribe("BTCUSD", "me"), stream.subscribe("ETHUSD", "me")]
            for events in mine:
                await events.__anext__()
            with pytest.raises(RateLimitExceededError, match="Close a page"):
                await stream.subscribe("BTCUSD", "me").__anext__()
            other = stream.subscribe("BTCUSD", "you")
            await other.__anext__()
            await mine[0].aclose()
            again = stream.subscribe("BTCUSD", "me")
            await again.__anext__()
            for events in (other, again, mine[1]):
                await events.aclose()
            assert stream.active_symbols == [] and not stream._open

        asyncio.run(scenario())

    def test_real_websocket_connection_reconnects(self) -> None:
        """Runs a local WebSocket server that speaks Binance's documented ticker format and drops the line once."""

        async def scenario() -> list[dict[str, Any]]:
            connections = 0

            async def serve(socket: Any) -> None:
                nonlocal connections
                connections += 1
                price = 100 + connections
                await socket.send(
                    json.dumps(
                        {
                            "e": "24hrTicker",
                            "E": 1767225600000 + connections,
                            "c": str(price),
                            "b": str(price),
                            "a": str(price + 1),
                        }
                    )
                )
                if connections == 1:
                    await socket.close()
                else:
                    await asyncio.sleep(5)

            async with websockets.serve(serve, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                md = MarketDataService([BinanceProvider()])
                stream = PriceStream(md, stream_url=f"ws://127.0.0.1:{port}/ws")
                seen: list[dict[str, Any]] = []
                async for event in stream.subscribe("BTCUSDT"):
                    seen.append(event)
                    if sum(e["type"] == "quote" for e in seen) == 2:
                        break
                await stream.close()
                return seen

        seen = asyncio.run(asyncio.wait_for(scenario(), 15))
        assert [e["bid"] for e in seen if e["type"] == "quote"] == [101.0, 102.0]
        assert any(e["type"] == "status" and e["state"] == "reconnecting" for e in seen)
