"""The exchanges' lists of instruments. The entries below have the form of Upstox's files, read on 30 December 2026."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from adapters.brokers.alpaca import AlpacaAdapter
from adapters.brokers.oanda import OandaAdapter
from adapters.brokers.upstox import UpstoxAdapter
from adapters.brokers.zerodha import ZerodhaAdapter
from core.contracts.schemas import MarketClass, OrderSide
from core.exceptions import ApexError, BrokerCannotError, ConflictError, InvalidRequestError
from infrastructure.database.session import DatabaseManager
from services.brokers.adapter import BrokerAdapter
from services.execution.costs import Product, holding_rates, trading_costs
from services.markets import instruments, listings
from services.markets.compliance import live_route
from services.markets.instruments import (
    MarketCategory,
    SupportState,
    find_instrument,
    get_instrument,
    search_instruments,
)
from services.markets.listings import Kind, ListingBook, read_listings
from services.markets.names import contract_not_here, instruments_in
from tests.support.server import running_server

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=UTC)


def _ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 18, 29, 59, tzinfo=UTC).timestamp() * 1000)


def _share(code: str, name: str, isin: str, series: str = "EQ", **more: Any) -> dict[str, Any]:
    return {
        "segment": "NSE_EQ", "name": name, "exchange": "NSE", "isin": isin, "instrument_type": series,
        "instrument_key": f"NSE_EQ|{isin}", "lot_size": 1, "tick_size": 5.0, "trading_symbol": code,
        "qty_multiplier": 1.0, **more,
    }  # fmt: skip


def _future(segment: str, root: str, day: date, *, lot: float, times: float = 1.0, tick: float = 10.0, **more: Any
            ) -> dict[str, Any]:  # fmt: skip
    return {
        "segment": segment, "name": root, "expiry": _ms(day), "instrument_type": "FUT", "underlying_symbol": root,
        "instrument_key": f"{segment}|{root}{day:%y%m}", "lot_size": lot, "qty_multiplier": times, "tick_size": tick,
        "trading_symbol": f"{root} FUT {day:%d %b %y}".upper(), **more,
    }  # fmt: skip


JAN, FEB = date(2027, 1, 25), date(2027, 2, 23)
NSE = [
    _share("RELIANCE", "RELIANCE INDUSTRIES LTD", "INE002A01018", short_name="Reliance Industries"),
    _share("TATAPOWER", "TATA POWER CO LTD", "INE245A01021", short_name="Tata Power"),
    _share("SUZLON", "SUZLON ENERGY LIMITED", "INE040H01021"),
    _share("GOLDBEES", "NIP IND ETF GOLD BEES", "INF204KB17I5"),
    _share("KCK", "KCK INDUSTRIES LTD", "INE0J1E01027", "SM", lot_size=2500),
    _share("IRBINVIT", "IRB INVIT FUND", "INE183W23014", "IV"),
    _share("MBLINFRA", "MBL INFRASTRUCTURE LTD", "INE912H01013", "BE"),
    _share("749RJ35", "SDL RJ 7.49% 2035", "IN2920250163", "SG"),
    {"segment": "NSE_INDEX", "name": "Nifty 50", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|Nifty 50",
     "trading_symbol": "NIFTY"},
    {"segment": "NSE_INDEX", "name": "Nifty IT", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|Nifty IT",
     "trading_symbol": "NIFTY IT"},
    _future("NSE_FO", "NIFTY", JAN, lot=65, underlying_key="NSE_INDEX|Nifty 50"),
    _future("NSE_FO", "NIFTY", FEB, lot=65, underlying_key="NSE_INDEX|Nifty 50"),
    _future("NSE_FO", "RELIANCE", JAN, lot=500, underlying_key="NSE_EQ|INE002A01018"),
    _future("NCD_FO", "USDINR", JAN, lot=1, times=1000.0, tick=0.25),
    {**_future("NSE_FO", "NIFTY", JAN, lot=65), "instrument_type": "CE", "strike_price": 25000.0},
]  # fmt: skip
BSE = [{**_share("RELIANCE", "RELIANCE INDUSTRIES LTD.", "INE002A01018", "A"), "segment": "BSE_EQ",
        "instrument_key": "BSE_EQ|INE002A01018"}]  # fmt: skip
MCX = [
    _future("MCX_FO", "GOLD", date(2027, 2, 5), lot=1, times=100.0, tick=100.0, price_quote_unit="GRMS"),
    _future("MCX_FO", "CRUDEOIL", date(2027, 1, 19), lot=100, times=100.0, tick=100.0, price_quote_unit="BBL"),
    _future("MCX_FO", "COTTON", date(2027, 1, 29), lot=25, times=25.0, tick=1000.0, price_quote_unit="BALES"),
]


def _packed(entries: list[dict[str, Any]]) -> bytes:
    return gzip.compress(json.dumps(entries).encode())


class Files:
    """Stands in for the place where the lists are published."""

    def __init__(self) -> None:
        self.files = {"NSE": _packed(NSE), "BSE": _packed(BSE), "MCX": _packed(MCX)}
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = Path(request.url.path).name.split(".")[0]
        self.asked.append(str(request.url))
        body = self.files.get(name)
        return httpx.Response(404) if body is None else httpx.Response(200, content=body)


@pytest.fixture
def files(monkeypatch: pytest.MonkeyPatch) -> Iterator[Files]:
    monkeypatch.setattr(listings, "_FEWEST", {"XNSE": 5, "XBOM": 1, "XMCX": 1})
    yield Files()
    instruments.use_listed({})


@pytest.fixture
def book(tmp_path: Path, files: Files) -> ListingBook:
    db = DatabaseManager(f"sqlite:///{tmp_path / 'lists.db'}", audit_secret="s" * 32)
    db.create_tables()
    moment = [NOW]
    made = ListingBook(
        db, allowed=True, clock=lambda: moment[0], client=httpx.Client(transport=httpx.MockTransport(files))
    )
    made.moment = moment  # type: ignore[attr-defined]
    return made


def test_a_file_becomes_shares_funds_indexes_and_futures() -> None:
    rows = {r.symbol: r for r in read_listings(_packed(NSE), "XNSE")}
    assert set(rows) == {
        "RELIANCE.NS", "TATAPOWER.NS", "SUZLON.NS", "GOLDBEES.NS", "KCK.NS", "IRBINVIT.NS", "MBLINFRA.NS",
        "NIFTY-IT.IX", "NIFTY-25JAN27.FUT", "NIFTY-23FEB27.FUT", "RELIANCE-25JAN27.FUT", "USDINR-25JAN27.FUT",
    }  # a bond, an option, and an index that is built in are not among them  # fmt: skip
    assert [rows[s].kind for s in ("SUZLON.NS", "GOLDBEES.NS", "KCK.NS", "IRBINVIT.NS")] == [
        Kind.SHARE, Kind.FUND, Kind.SMALL_COMPANY, Kind.TRUST,
    ]  # fmt: skip
    assert rows["SUZLON.NS"].name == "Suzlon Energy Ltd"
    assert (rows["RELIANCE-25JAN27.FUT"].underlying, rows["NIFTY-25JAN27.FUT"].underlying) == ("RELIANCE.NS", "NIFTY50")


def test_a_damaged_or_endless_file_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ApexError, match="damaged"):
        read_listings(_packed(NSE)[:-20], "XNSE")
    monkeypatch.setattr(listings, "_MOST_BYTES", 100)
    with pytest.raises(ApexError, match="far too large"):
        read_listings(_packed(NSE), "XNSE")


def test_every_part_of_the_application_knows_the_listed_instruments(book: ListingBook) -> None:
    assert find_instrument("SUZLON.NS").isin is None  # type: ignore[union-attr]  # only a standard share so far
    report = book.refresh()
    assert report["problems"] == {} and report["total"] == 16
    share = get_instrument("SUZLON.NS")
    assert (share.isin, share.provider_symbols["upstox"], share.mic, share.country) == (
        "INE040H01021", "NSE_EQ|INE040H01021", "XNSE", "IN",
    )  # fmt: skip
    small = get_instrument("KCK.NS")
    assert (small.lot_step, small.min_quantity) == (2500, 2500) and "lots of 2500" in " ".join(small.notes)
    assert "No same-day trades" in " ".join(get_instrument("MBLINFRA.NS").notes)
    index = get_instrument("nifty-it.ix")
    assert index.support is SupportState.DATA_ONLY and index.category is MarketCategory.INDICES


def test_a_future_knows_its_size_its_end_and_what_it_follows(book: ListingBook) -> None:
    book.refresh()
    nifty = get_instrument("NIFTY-25JAN27.FUT")
    assert (nifty.contract_size, nifty.tick_size, nifty.expiry, nifty.mic) == (65.0, 0.1, JAN, "XNSE")
    assert nifty.exchange == "NFO"  # never mistaken for a share on the exchange's cash market
    assert get_instrument("RELIANCE-25JAN27.FUT").issuer == get_instrument("RELIANCE.NS").issuer == "RELIANCE"
    gold, crude = get_instrument("GOLD-05FEB27.MCX"), get_instrument("CRUDEOIL-19JAN27.MCX")
    assert (gold.contract_size, gold.tick_size, gold.mic, gold.calendar_id) == (100.0, 1.0, "XIMC", "XMCX")
    assert crude.category is MarketCategory.ENERGY and gold.category is MarketCategory.COMMODITIES
    rupee = get_instrument("USDINR-25JAN27.FUT")
    assert (rupee.contract_size, rupee.tick_size, rupee.name) == (1000.0, 0.0025, "USD/INR futures, 25 Jan 2027")
    assert [c.symbol for c in book.contracts(get_instrument("NIFTY50"))] == ["NIFTY-25JAN27.FUT", "NIFTY-23FEB27.FUT"]
    assert [c.symbol for c in book.contracts(nifty)] == ["NIFTY-25JAN27.FUT", "NIFTY-23FEB27.FUT"]


def test_a_typing_mistake_does_not_become_a_share(book: ListingBook) -> None:
    assert find_instrument("RELIANC.NS") is not None  # without a list nobody can know
    book.refresh()
    assert find_instrument("RELIANC.NS") is None
    with pytest.raises(InvalidRequestError, match=r"Did you mean RELIANCE\.NS"):
        get_instrument("RELIANC.NS")
    with pytest.raises(InvalidRequestError, match=r"Did you mean TATAPOWER\.NS\?"):
        get_instrument("TATAPOWER")


def test_what_leaves_the_list_is_kept_and_marked(book: ListingBook, files: Files) -> None:
    book.refresh()
    files.files["NSE"] = _packed([e for e in NSE if e["trading_symbol"] != "SUZLON"])
    book.refresh()
    assert "no longer in the exchange's list" in " ".join(get_instrument("SUZLON.NS").notes)
    assert "SUZLON.NS" not in [i.symbol for i in search_instruments("suzlon")]
    book.moment[0] = NOW + timedelta(days=40)  # type: ignore[attr-defined]
    assert [c.symbol for c in book.contracts(get_instrument("NIFTY50"))] == ["NIFTY-23FEB27.FUT"]


def test_a_list_that_fails_leaves_the_old_one_in_use(book: ListingBook, files: Files) -> None:
    book.refresh()
    files.files["NSE"] = _packed(NSE[:2])  # far fewer than usual
    files.files.pop("MCX")
    report = book.refresh()
    assert "only 2 usable entries" in report["problems"]["NSE"] and "404" in report["problems"]["MCX"]
    assert get_instrument("SUZLON.NS").isin and get_instrument("GOLD-05FEB27.MCX")
    files.files.clear()
    with pytest.raises(ApexError, match="404"):
        book.refresh()


def test_the_list_is_read_once_each_morning_and_only_with_an_account(book: ListingBook, files: Files) -> None:
    assert book.refresh_if_due() == "16 instruments"
    assert book.refresh_if_due() == "up to date"
    asked = len(files.asked)
    book.moment[0] = datetime(2026, 12, 31, 1, 0, tzinfo=UTC)  # type: ignore[attr-defined]  # 6:30 in Mumbai
    assert book.refresh_if_due() == "up to date" and len(files.asked) == asked
    book.moment[0] = datetime(2026, 12, 31, 2, 0, tzinfo=UTC)  # type: ignore[attr-defined]  # 7:30 in Mumbai
    assert book.refresh_if_due() == "16 instruments"
    book.allowed = False
    assert book.refresh_if_due() == "not in use"
    with pytest.raises(ConflictError, match="Upstox account"):
        book.refresh()
    assert all(url.startswith("https://assets.upstox.com/") for url in files.asked)


def test_a_new_start_finds_the_list_in_the_database(book: ListingBook) -> None:
    book.refresh()
    instruments.use_listed({})
    again = ListingBook(book._db, allowed=False, clock=lambda: NOW)
    assert again.load() == 16
    assert get_instrument("SUZLON.NS").isin == "INE040H01021" and again.status()["counts"]["future"] == 7


def test_a_split_changes_the_isin_and_the_newer_list_wins(book: ListingBook, files: Files) -> None:
    files.files["NSE"] = _packed([{**e, "isin": "INE002A01099", "instrument_key": "NSE_EQ|INE002A01099"}
                                  if e["trading_symbol"] == "RELIANCE" else e for e in NSE])  # fmt: skip
    book.refresh()
    assert get_instrument("RELIANCE.NS").provider_symbols["upstox"] == "NSE_EQ|INE002A01099"


def test_the_best_match_comes_first_and_a_question_can_name_any_share(book: ListingBook) -> None:
    book.refresh()
    assert [i.symbol for i in search_instruments("reliance")] == [
        "RELIANCE.NS", "RELIANCE.BO", "RELIANCE-25JAN27.FUT",
    ]  # fmt: skip
    assert search_instruments("nifty it")[0].symbol == "NIFTY-IT.IX"
    assert search_instruments("gold", category=MarketCategory.INDIAN_EQUITIES)[0].symbol == "GOLDBEES.NS"
    assert instruments_in("How is Tata Power doing?") == ["TATAPOWER.NS"]
    assert instruments_in("SUZLON or RELIANCE?") == ["RELIANCE.NS"]  # the known names are enough
    assert instruments_in("Is SUZLON a good BUY?") == ["SUZLON.NS"]
    assert instruments_in("should I buy now") == []


def test_a_question_about_a_contract_finds_that_contract(book: ListingBook, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("services.markets.names._today", lambda: date(2026, 12, 30))
    book.refresh()
    for symbol in (
        "NIFTY-25JAN27.FUT",
        "NIFTY-23FEB27.FUT",
        "RELIANCE-25JAN27.FUT",
        "USDINR-25JAN27.FUT",
        "NIFTY-IT.IX",
    ):
        assert instruments_in(f"How is {symbol} today?") == [symbol]
    # A general name means the one that ends next.
    assert instruments_in("NIFTY future") == ["NIFTY-25JAN27.FUT"]
    assert instruments_in("Should I buy Reliance futures or USDINR futures?") == [
        "RELIANCE-25JAN27.FUT", "USDINR-25JAN27.FUT",
    ]  # fmt: skip
    assert (instruments_in("Tata Power futures"), contract_not_here("Tata Power futures")) == (
        ["TATAPOWER.NS"], "future",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("symbol", "side", "price", "expected"),
    [
        # 65 x 25,000 = 16.25 lakh: 20 + 29.7375 + 1.625, stamp or tax, and 18% of the first three
        ("NIFTY-25JAN27.FUT", OrderSide.BUY, 25_000.0, 20 + 29.7375 + 1.625 + 32.5 + 0.18 * 51.3625),
        ("NIFTY-25JAN27.FUT", OrderSide.SELL, 25_000.0, 20 + 29.7375 + 1.625 + 812.5 + 0.18 * 51.3625),
        # 1,000 x 94 = 94,000
        ("USDINR-25JAN27.FUT", OrderSide.SELL, 94.0, 20 + 0.329 + 0.094 + 0.18 * 20.423),
        # 100 x 1,24,000 = 1.24 crore
        ("GOLD-05FEB27.MCX", OrderSide.SELL, 124_000.0, 20 + 260.4 + 12.4 + 1240.0 + 0.18 * 292.8),
        # Farm goods pay no transaction tax: 25 x 50,000 = 12.5 lakh
        ("COTTON-29JAN27.MCX", OrderSide.SELL, 50_000.0, 20 + 26.25 + 1.25 + 0.18 * 47.5),
    ],
)  # fmt: skip
def test_charges_of_indian_futures(
    book: ListingBook, symbol: str, side: OrderSide, price: float, expected: float
) -> None:
    book.refresh()
    costs = trading_costs(get_instrument(symbol), side, 1, price)
    assert costs.total == pytest.approx(expected, rel=1e-9) and not costs.assumed
    assert holding_rates(get_instrument(symbol)).on(1, value=1e6, borrowed=1e6) == 0.0


def test_a_fund_pays_a_smaller_tax_than_a_share(book: ListingBook) -> None:
    book.refresh()
    fund = get_instrument("GOLDBEES.NS")
    assert fund.market is MarketClass.ETFS
    assert "securities_transaction_tax" not in trading_costs(fund, OrderSide.BUY, 100, 100.0).items
    sale = trading_costs(fund, OrderSide.SELL, 100, 100.0).items["securities_transaction_tax"]
    assert sale == pytest.approx(0.1)
    same_day = trading_costs(fund, OrderSide.SELL, 100, 100.0, product=Product.INTRADAY)
    assert same_day.items["securities_transaction_tax"] == pytest.approx(2.5)


@pytest.mark.parametrize("adapter", [UpstoxAdapter, ZerodhaAdapter, AlpacaAdapter, OandaAdapter])
@pytest.mark.parametrize("symbol", ["NIFTY-25JAN27.FUT", "RELIANCE-25JAN27.FUT", "USDINR-25JAN27.FUT", "NIFTY-IT.IX"])
def test_no_broker_takes_a_contract_or_an_index_for_something_else(
    book: ListingBook, adapter: type[BrokerAdapter], symbol: str
) -> None:
    book.refresh()
    with pytest.raises(BrokerCannotError):
        adapter.symbol_for(object.__new__(adapter), get_instrument(symbol))
    assert not live_route(get_instrument(symbol), "upstox", "IN").permitted


def test_zerodha_takes_only_the_ordinary_series(book: ListingBook) -> None:
    book.refresh()
    zerodha = object.__new__(ZerodhaAdapter)
    assert zerodha.symbol_for(get_instrument("TATAPOWER.NS")) == "NSE:TATAPOWER"
    with pytest.raises(BrokerCannotError, match="series BE"):
        zerodha.symbol_for(get_instrument("MBLINFRA.NS"))


def test_the_routes_show_the_list_and_the_contracts(tmp_path: Path, files: Files) -> None:
    with running_server(tmp_path, upstox_private_use=True) as server:
        person = server.person()
        server.container.listings._client = httpx.Client(transport=httpx.MockTransport(files))
        read = person.post("/markets/listings/refresh")
        assert read.status_code == 200, read.text
        status = person.get("/markets/listings").json()
        assert status["counts"]["future"] == 7
        contracts = person.get("/markets/instruments/NIFTY50/contracts").json()
        assert [c["symbol"] for c in contracts] == ["NIFTY-25JAN27.FUT", "NIFTY-23FEB27.FUT"]
        found = person.get("/markets/instruments", params={"search": "tata power"}).json()
        assert "TATAPOWER.NS" in str(found)


def test_a_viewer_cannot_start_a_download(tmp_path: Path, files: Files) -> None:
    with running_server(tmp_path) as server:
        server.person()
        viewer = server.person("viewer", role="viewer")
        assert viewer.get("/markets/listings").status_code == 200
        assert viewer.post("/markets/listings/refresh").status_code == 403
    assert not files.asked
