"""Each adapter is checked against the response shape its source documents or was seen to return.

Values are invented. Shapes for Upstox, Twelve Data, and Alpha Vantage were compared with live answers on
28 December 2026, and those for Binance, Kraken, Coinbase, and Frankfurter on 29 December 2026.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from core.contracts.vocabulary import DataClass, Timeframe
from services.market_data.providers.base import (
    CircuitBreaker,
    Feature,
    JsonHttpClient,
    ProviderError,
    RateGate,
)
from services.market_data.providers.crypto import BinanceProvider, CoinbaseProvider, KrakenProvider
from services.market_data.providers.keyed import AlphaVantageProvider, FrankfurterProvider, TwelveDataProvider
from services.market_data.providers.upstox import UpstoxProvider
from services.markets.instruments import get_instrument

Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def answers(body: Any, status: int = 200, seen: list[httpx.Request] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=body)

    return client(handler)


class TestBinance:
    ROW = [1767225600000, "100.0", "110.0", "95.0", "105.0", "12.5", 1767229199999, "1300.0", 42, "7.5", "780.0", "0"]

    def test_bars_include_buyer_initiated_volume(self) -> None:
        seen: list[httpx.Request] = []
        provider = BinanceProvider(client=answers([self.ROW], seen=seen))
        bars = provider.fetch_candles(get_instrument("BTCUSDT"), Timeframe.H1, 10)
        assert bars.stamps == [datetime(2026, 1, 1, tzinfo=UTC)]
        assert (bars.opens, bars.highs, bars.lows, bars.closes, bars.volumes) == ([100], [110], [95], [105], [12.5])
        assert bars.taker_buy == [7.5]
        assert dict(seen[0].url.params) == {"symbol": "BTCUSDT", "interval": "1h", "limit": "11"}

    def test_minute_and_month_are_not_confused(self) -> None:
        seen: list[httpx.Request] = []
        provider = BinanceProvider(client=answers([self.ROW], seen=seen))
        provider.fetch_candles(get_instrument("BTCUSDT"), Timeframe.M1, 5)
        provider.fetch_candles(get_instrument("BTCUSDT"), Timeframe.MN1, 5)
        assert [r.url.params["interval"] for r in seen] == ["1m", "1M"]

    def test_quote_is_two_sided_and_timestamped_by_the_exchange(self) -> None:
        body = {"bidPrice": "99.5", "askPrice": "100.5", "lastPrice": "100.0", "closeTime": 1767225600000}
        quote = BinanceProvider(client=answers(body)).fetch_quote(get_instrument("BTCUSDT"))
        assert (quote.bid, quote.ask, quote.last) == (99.5, 100.5, 100.0)
        assert quote.timestamp == datetime(2026, 1, 1, tzinfo=UTC)
        assert quote.data_class is DataClass.LIVE and not quote.spread_is_estimated

    def test_aggressor_side_follows_the_maker_flag(self) -> None:
        rows = [
            {"a": 1, "p": "100", "q": "2", "f": 1, "l": 1, "T": 1767225600000, "m": True, "M": True},
            {"a": 2, "p": "101", "q": "3", "f": 2, "l": 2, "T": 1767225601000, "m": False, "M": True},
        ]
        trades = BinanceProvider(client=answers(rows)).fetch_trades(get_instrument("BTCUSDT"), 2)
        assert [t.buyer_initiated for t in trades] == [False, True]

    def test_unknown_symbol_is_not_counted_as_an_outage(self) -> None:
        provider = BinanceProvider(client=answers({"code": -1121, "msg": "Invalid symbol."}, status=400))
        with pytest.raises(ProviderError) as caught:
            provider.fetch_candles(get_instrument("BTCUSDT"), Timeframe.D1, 5)
        assert not caught.value.provider_fault

    @pytest.mark.parametrize(
        "book",
        [
            {"bids": [], "asks": [["101", "1"]]},
            {"bids": [["102", "1"]], "asks": [["101", "1"]]},
        ],
    )
    def test_empty_and_crossed_books_are_refused(self, book: dict[str, Any]) -> None:
        with pytest.raises(ProviderError):
            BinanceProvider(client=answers(book)).fetch_order_book(get_instrument("BTCUSDT"), 10)

    def test_order_book_is_sorted_and_drops_empty_levels(self) -> None:
        book = {
            "lastUpdateId": 9,
            "bids": [["99", "1"], ["100", "2"], ["98", "0"]],
            "asks": [["102", "1"], ["101", "4"]],
        }
        snapshot = BinanceProvider(client=answers(book)).fetch_order_book(get_instrument("BTCUSDT"), 10)
        assert snapshot.bids == ((100.0, 2.0), (99.0, 1.0))
        assert snapshot.asks == ((101.0, 4.0), (102.0, 1.0))
        assert snapshot.sequence == 9


class TestKraken:
    def test_bars_are_read_under_krakens_own_pair_name(self) -> None:
        body = {"error": [], "result": {"XXBTZUSD": [[1767225600, "1", "3", "0.5", "2", "1.8", "7", 3]], "last": 1}}
        bars = KrakenProvider(client=answers(body)).fetch_candles(get_instrument("BTCUSD"), Timeframe.D1, 5)
        assert (bars.opens, bars.highs, bars.lows, bars.closes, bars.volumes) == ([1], [3], [0.5], [2], [7])

    def test_weeks_are_not_taken_from_kraken(self) -> None:
        # Its weekly bars start on Thursdays, so an unfinished week would be read as a finished one.
        assert not KrakenProvider(client=answers({})).supports_timeframe(Timeframe.W1)

    def test_error_list_is_reported(self) -> None:
        body = {"error": ["EQuery:Unknown asset pair"]}
        with pytest.raises(ProviderError, match="Unknown asset pair") as caught:
            KrakenProvider(client=answers(body)).fetch_quote(get_instrument("BTCUSD"))
        assert not caught.value.provider_fault

    def test_history_before_the_window_is_refused(self) -> None:
        provider = KrakenProvider(client=answers({}))
        with pytest.raises(ProviderError, match="720"):
            provider.fetch_candles(get_instrument("BTCUSD"), Timeframe.D1, 5, datetime(2020, 1, 1, tzinfo=UTC))

    def test_trades_use_the_reported_side(self) -> None:
        body = {
            "error": [],
            "result": {
                "XXBTZUSD": [["10", "1", 1767225600.5, "b", "m", "", 1], ["11", "2", 1767225601.5, "s", "l", "", 2]],
                "last": "1",
            },
        }
        trades = KrakenProvider(client=answers(body)).fetch_trades(get_instrument("BTCUSD"), 2)
        assert [(t.trade_id, t.buyer_initiated) for t in trades] == [("1", True), ("2", False)]


class TestCoinbase:
    def test_column_order_is_low_high_open_close(self) -> None:
        bars = CoinbaseProvider(client=answers([[1767225600, 95, 110, 100, 105, 12.5]])).fetch_candles(
            get_instrument("BTCUSD"), Timeframe.H1, 5
        )
        assert (bars.opens, bars.highs, bars.lows, bars.closes) == ([100], [110], [95], [105])

    def test_side_is_the_resting_order(self) -> None:
        rows = [
            {"trade_id": 2, "price": "11", "size": "1", "side": "buy", "time": "2026-01-01T00:00:02.5Z"},
            {"trade_id": 1, "price": "10", "size": "1", "side": "sell", "time": "2026-01-01T00:00:01Z"},
        ]
        trades = CoinbaseProvider(client=answers(rows)).fetch_trades(get_instrument("BTCUSD"), 2)
        assert [(t.trade_id, t.buyer_initiated) for t in trades] == [("1", True), ("2", False)]


class TestTwelveData:
    def test_daily_dates_and_intraday_times(self) -> None:
        daily = {
            "values": [{"datetime": "2026-01-02", "open": "1", "high": "2", "low": "1", "close": "2"}],
            "status": "ok",
        }
        seen: list[httpx.Request] = []
        bars = TwelveDataProvider("k", client=answers(daily, seen=seen)).fetch_candles(
            get_instrument("EURUSD"), Timeframe.D1, 5
        )
        assert bars.stamps == [datetime(2026, 1, 2, tzinfo=UTC)] and bars.volumes == [0.0]
        # Without this the API answers in its own default zone for intraday bars.
        assert seen[0].url.params["timezone"] == "UTC"
        hourly = {"values": [{"datetime": "2026-01-02 09:00:00", "open": "1", "high": "2", "low": "1", "close": "2"}]}
        bars = TwelveDataProvider("k", client=answers(hourly)).fetch_candles(get_instrument("EURUSD"), Timeframe.H1, 5)
        assert bars.stamps == [datetime(2026, 1, 2, 9, tzinfo=UTC)]

    def test_quote_spread_is_marked_as_estimated(self) -> None:
        body = {"close": "1.10000", "timestamp": 1767225600, "last_quote_at": 1767225660, "is_market_open": True}
        quote = TwelveDataProvider("k", client=answers(body)).fetch_quote(get_instrument("EURUSD"))
        assert quote.spread_is_estimated and quote.bid < 1.1 < quote.ask
        assert quote.timestamp == datetime(2026, 1, 1, 0, 1, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("code", "phrase", "retry"),
        [(401, "key was not accepted", None), (404, "symbol was not found", None), (429, "rate limit", 60.0)],
    )
    def test_errors_are_explained_without_echoing_the_key(self, code: int, phrase: str, retry: float | None) -> None:
        body = {"code": code, "message": "apikey SECRETKEY123 is wrong", "status": "error"}
        with pytest.raises(ProviderError) as caught:
            TwelveDataProvider("SECRETKEY123", client=answers(body)).fetch_quote(get_instrument("EURUSD"))
        assert phrase in caught.value.message
        assert "SECRETKEY123" not in caught.value.message
        assert caught.value.retry_after == retry

    def test_a_key_is_needed(self) -> None:
        assert not TwelveDataProvider(None).configured()


class TestAlphaVantage:
    def test_currency_quote_uses_the_real_bid_and_ask(self) -> None:
        body = {
            "Realtime Currency Exchange Rate": {
                "5. Exchange Rate": "1.10",
                "6. Last Refreshed": "2026-01-01 00:00:00",
                "8. Bid Price": "1.0999",
                "9. Ask Price": "1.1001",
            }
        }
        quote = AlphaVantageProvider("k", client=answers(body)).fetch_quote(get_instrument("EURUSD"))
        assert (quote.bid, quote.ask, quote.spread_is_estimated) == (1.0999, 1.1001, False)

    def test_share_quote_is_end_of_day(self) -> None:
        body = {"Global Quote": {"05. price": "200.0", "07. latest trading day": "2026-06-10"}}
        quote = AlphaVantageProvider("k", client=answers(body)).fetch_quote(get_instrument("AAPL"))
        assert quote.data_class is DataClass.END_OF_DAY
        assert quote.timestamp == datetime(2026, 6, 10, 20, 0, tzinfo=UTC)

    def test_limit_message_pauses_the_source_and_hides_the_key(self) -> None:
        body = {"Information": "We have detected your API key as SECRETKEY123 and our limit is ..."}
        with pytest.raises(ProviderError) as caught:
            AlphaVantageProvider("SECRETKEY123", client=answers(body)).fetch_quote(get_instrument("AAPL"))
        assert caught.value.retry_after == 3600.0
        assert "SECRETKEY123" not in caught.value.message


class TestFrankfurter:
    def test_one_rate_a_day_becomes_a_flat_bar(self) -> None:
        body = [{"date": "2026-01-02", "base": "USD", "quote": "INR", "rate": 88.1}]
        bars = FrankfurterProvider(client=answers(body)).fetch_candles(get_instrument("USDINR"), Timeframe.D1, 5)
        assert bars.closes == [88.1] and bars.highs == bars.lows
        assert not FrankfurterProvider.capabilities.has_volume

    def test_one_central_bank_is_asked_for_and_not_the_average_of_all(self) -> None:
        seen: list[httpx.Request] = []
        FrankfurterProvider(client=answers([], seen=seen)).fetch_candles(
            get_instrument("USDINR"), Timeframe.D1, 5, datetime(2026, 6, 10, tzinfo=UTC)
        )
        assert dict(seen[0].url.params) == {
            "from": "2026-05-22", "to": "2026-06-10", "base": "USD", "quotes": "INR", "providers": "ECB",
        }  # fmt: skip

    def test_many_long_histories_are_shortened_and_do_not_pause_the_source(self) -> None:
        seen: list[httpx.Request] = []
        provider = FrankfurterProvider(client=answers([], seen=seen))
        provider.http.gate = None
        for _ in range(9):
            provider.fetch_candles(get_instrument("USDINR"), Timeframe.D1, 2000)
        starts = [r.url.params["from"] for r in seen]
        five_years = f"{datetime.now(UTC).year - 5}-01-01"
        assert all(s < five_years for s in starts[:8]) and starts[8] == five_years
        with pytest.raises(ProviderError, match="old rates") as caught:
            provider.fetch_candles(get_instrument("USDINR"), Timeframe.D1, 100, datetime(2015, 6, 10, tzinfo=UTC))
        assert not caught.value.provider_fault and len(seen) == 9

    def test_only_currencies_are_supported(self) -> None:
        provider = FrankfurterProvider(client=answers([]))
        assert provider.supports(get_instrument("USDINR"), Feature.CANDLES)
        assert not provider.supports(get_instrument("AAPL"), Feature.CANDLES)
        assert not provider.supports(get_instrument("USDINR"), Feature.QUOTE)


class TestUpstox:
    @staticmethod
    def _body(*rows: list[Any]) -> dict[str, Any]:
        return {"status": "success", "data": {"candles": list(rows)}}

    def test_off_until_private_use_is_confirmed(self) -> None:
        provider = UpstoxProvider(False)
        assert not provider.configured()
        assert "private use" in provider.not_configured_reason()

    def test_daily_bar_is_labelled_with_the_indian_date(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.raw_path.decode())
            if "/intraday/" in paths[-1]:
                return httpx.Response(200, json=self._body())
            return httpx.Response(200, json=self._body(["2026-06-10T00:00:00+05:30", 100, 110, 95, 105, 1000, 0]))

        bars = UpstoxProvider(True, client=client(handler)).fetch_candles(
            get_instrument("RELIANCE.NS"), Timeframe.D1, 5
        )
        # Midnight in Mumbai is still 9 June in UTC. The bar must stay on 10 June.
        assert bars.stamps == [datetime(2026, 6, 10, tzinfo=UTC)]
        assert "NSE_EQ%7CINE002A01018" in paths[0]
        assert paths[1].split("?")[0].count("/days/1/") == 1

    def test_long_requests_are_split_into_allowed_ranges(self) -> None:
        spans: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            parts = request.url.path.split("/")
            if "intraday" in parts:
                return httpx.Response(200, json=self._body())
            newest, oldest = datetime.fromisoformat(parts[-2]), datetime.fromisoformat(parts[-1])
            spans.append((newest - oldest).days)
            return httpx.Response(200, json=self._body([f"{parts[-1]}T09:15:00+05:30", 1, 1, 1, 1, 1, 0]))

        UpstoxProvider(True, client=client(handler)).fetch_candles(get_instrument("RELIANCE.NS"), Timeframe.M5, 4000)
        assert len(spans) > 1 and max(spans) <= 28

    def test_error_body_is_explained(self) -> None:
        body = {"status": "error", "errors": [{"errorCode": "UDAPI100011", "message": "Invalid Instrument key"}]}
        with pytest.raises(ProviderError, match="UDAPI100011.*Invalid Instrument key") as caught:
            UpstoxProvider(True, client=answers(body, status=400)).fetch_quote(get_instrument("RELIANCE.NS"))
        assert not caught.value.provider_fault

    @pytest.mark.parametrize(
        ("timeframe", "first"),
        [(Timeframe.W1, "2000-01-01"), (Timeframe.MN1, "2000-01-01"), (Timeframe.H1, "2022-01-01")],
    )
    def test_nothing_is_asked_from_before_the_archive(self, timeframe: Timeframe, first: str) -> None:
        """Upstox refuses a whole weekly or monthly request that begins earlier, and the page called it failing."""
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            row = ["2010-01-04T00:00:00+05:30", 1.0, 2.0, 0.5, 1.5, 10, 0]
            return httpx.Response(200, content=json.dumps({"status": "success", "data": {"candles": [row]}}).encode())

        provider = UpstoxProvider(True, client=client(handler))
        end = datetime(2023, 1, 2, tzinfo=UTC)
        assert provider.fetch_candles(get_instrument("RELIANCE.NS"), timeframe, 5_000, end).stamps
        begins = [p.rsplit("/", 1)[1] for p in paths]
        assert min(begins) == first
        assert len(begins) == len(set(begins))


class TestHttpClient:
    HOST = "prices.example"

    def make(self, handler: Handler, gate: RateGate | None = None) -> JsonHttpClient:
        return JsonHttpClient("Example", self.HOST, client=client(handler), gate=gate, sleep=lambda _s: None)

    def test_retries_a_server_error_once(self) -> None:
        calls: list[int] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={"ok": True})

        assert self.make(handler).get(f"https://{self.HOST}/x") == {"ok": True}
        assert len(calls) == 2

    def test_gives_up_after_the_second_failure(self) -> None:
        with pytest.raises(ProviderError, match="server error 500"):
            self.make(lambda _r: httpx.Response(500)).get(f"https://{self.HOST}/x")

    def test_timeout_is_a_provider_fault(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow")

        with pytest.raises(ProviderError, match="time limit") as caught:
            self.make(handler).get(f"https://{self.HOST}/x")
        assert caught.value.provider_fault

    def test_connection_error_never_reveals_the_url(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"cannot reach {request.url}")

        with pytest.raises(ProviderError) as caught:
            self.make(handler).get(f"https://{self.HOST}/x", {"apikey": "SECRETKEY123"})
        assert "SECRETKEY123" not in str(caught.value) and self.HOST not in str(caught.value)

    def test_redirects_and_other_hosts_are_refused(self) -> None:
        moved = httpx.Response(302, headers={"location": "https://evil.example/"})
        with pytest.raises(ProviderError, match="redirect"):
            self.make(lambda _r: moved).get(f"https://{self.HOST}/x")
        with pytest.raises(ProviderError, match="unexpected address"):
            self.make(lambda _r: httpx.Response(200, json={})).get("https://evil.example/x")
        with pytest.raises(ProviderError, match="unexpected address"):
            self.make(lambda _r: httpx.Response(200, json={})).get(f"http://{self.HOST}/x")

    def test_rate_limit_answer_carries_the_wait(self) -> None:
        with pytest.raises(ProviderError) as caught:
            self.make(lambda _r: httpx.Response(429, headers={"retry-after": "17"})).get(f"https://{self.HOST}/x")
        assert caught.value.retry_after == 17.0

    def test_oversized_and_broken_answers_are_refused(self) -> None:
        http = self.make(lambda _r: httpx.Response(200, content=b"x" * 2048))
        http.MAX_BYTES = 1024  # type: ignore[misc]
        with pytest.raises(ProviderError, match="larger than allowed"):
            http.get(f"https://{self.HOST}/x")
        with pytest.raises(ProviderError, match="not valid JSON"):
            self.make(lambda _r: httpx.Response(200, content=b"<html>")).get(f"https://{self.HOST}/x")

    def test_calls_at_the_same_time_take_turns(self) -> None:
        """Agents ask in parallel. The slot that comes free may go to another thread, which is no reason to give up."""
        done: list[int] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            done.append(1)
            return httpx.Response(200, content=b"{}")

        gate = RateGate(((2, 0.05),))
        http = JsonHttpClient("Example", self.HOST, client=client(handler), gate=gate)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: http.get(f"https://{self.HOST}/x"), range(8)))
        assert len(done) == 8

    def test_quota_is_enforced_before_calling(self) -> None:
        calls: list[int] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(200, content=json.dumps({}).encode())

        http = self.make(handler, RateGate(((2, 60.0),)))
        http.get(f"https://{self.HOST}/x")
        http.get(f"https://{self.HOST}/x")
        with pytest.raises(ProviderError, match="quota") as caught:
            http.get(f"https://{self.HOST}/x")
        assert len(calls) == 2 and not caught.value.provider_fault


class TestCircuitBreaker:
    def test_opens_then_allows_one_trial_then_closes(self) -> None:
        now = [0.0]
        breaker = CircuitBreaker(2, 10.0, lambda: now[0])
        assert breaker.allow()
        breaker.record_failure()
        assert breaker.allow()
        breaker.record_failure()
        assert not breaker.allow() and breaker.state == "open"
        now[0] = 10.0
        assert breaker.state == "half_open"
        assert breaker.allow()
        assert not breaker.allow(), "only one trial call may run at a time"
        breaker.record_success()
        assert breaker.allow() and breaker.state == "closed"

    def test_failed_trial_doubles_the_pause(self) -> None:
        now = [0.0]
        breaker = CircuitBreaker(1, 10.0, lambda: now[0])
        breaker.record_failure()
        now[0] = 10.0
        assert breaker.allow()
        breaker.record_failure()
        now[0] = 25.0
        assert not breaker.allow()
        now[0] = 30.0
        assert breaker.allow()

    def test_a_trial_that_learns_nothing_does_not_block_the_next(self) -> None:
        now = [0.0]
        breaker = CircuitBreaker(1, 10.0, lambda: now[0])
        breaker.record_failure()
        now[0] = 10.0
        assert breaker.allow()
        breaker.release()
        assert breaker.allow()

    def test_retry_after_opens_immediately(self) -> None:
        now = [0.0]
        breaker = CircuitBreaker(5, 10.0, lambda: now[0])
        breaker.record_failure(retry_after=120.0)
        now[0] = 119.0
        assert not breaker.allow()
        now[0] = 120.0
        assert breaker.allow()


def test_rate_gate_honours_every_window() -> None:
    now = [0.0]
    gate = RateGate(((2, 1.0), (3, 10.0)), lambda: now[0])
    assert gate.try_acquire() == 0 and gate.try_acquire() == 0
    assert 0 < gate.try_acquire() <= 1.0
    now[0] = 1.5
    assert gate.try_acquire() == 0
    now[0] = 3.0
    assert gate.try_acquire() == pytest.approx(7.0)
    assert gate.used(10.0) == 3
