"""Unified instrument registry for every market category.

One :class:`Instrument` describes how a symbol is priced, sized, and traded: its currency, contract size,
tick, lot step, venue calendar, and the name each data provider uses for it. Listing an instrument here says
nothing about whether a price is available; the market-data service answers that at run time.

Any NSE or BSE share can be used without being listed: ``get_instrument("ANYNAME.NS")`` builds the standard
cash-equity specification for it.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Protocol

from core.contracts.schemas import MarketClass
from core.exceptions import InvalidRequestError
from core.money import plain
from services.markets.calendars import TradingCalendar, get_calendar

#: Country of each exchange calendar that shares and funds use.
_COUNTRIES = MappingProxyType(
    {"XNSE": "IN", "XBOM": "IN", "XNYS": "US", "XLON": "GB", "XETR": "DE", "XTKS": "JP", "XHKG": "HK"}
)
#: Futures sections of the Indian exchanges, by the names brokers use, and the exchange each belongs to.
_DERIVATIVE_MICS = MappingProxyType({"NFO": "XNSE", "CDS": "XNSE", "BFO": "XBOM", "MCX": "XIMC"})


class MarketCategory(StrEnum):
    GLOBAL_EQUITIES = "global_equities"
    INDIAN_EQUITIES = "indian_equities"
    INTERNATIONAL_EQUITIES = "international_equities"
    FOREIGN_EXCHANGE = "foreign_exchange"
    CRYPTOCURRENCIES = "cryptocurrencies"
    COMMODITIES = "commodities"
    FUTURES = "futures"
    OPTIONS = "options"
    FIXED_INCOME = "fixed_income"
    INDICES = "indices"
    ENERGY = "energy"
    CARBON = "carbon_environmental"
    PREDICTION_MARKETS = "prediction_markets"


class SupportState(StrEnum):
    """What the platform will do with an instrument. Real orders have rules of their own (``services/execution``)."""

    PAPER = "paper_trading"
    DATA_ONLY = "data_only"
    RESEARCH_ONLY = "research_only"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    category: MarketCategory
    market: MarketClass
    quote_currency: str
    calendar_id: str
    base_currency: str | None = None
    exchange: str | None = None
    contract_size: float = 1.0
    tick_size: float = 0.01
    precision: int = 2
    lot_step: float = 1.0
    min_quantity: float = 1.0
    max_quantity: float = 1_000_000.0
    quantity_unit: str = "units"
    pip_size: float | None = None
    typical_spread: float = 0.01
    max_leverage: float = 1.0
    support: SupportState = SupportState.PAPER
    isin: str | None = None
    sector: str | None = None
    provider_symbols: Mapping[str, str] = field(default_factory=dict)
    tick_table: str | None = None
    cost_model: str = "generic"
    short_selling_allowed: bool = True
    notes: tuple[str, ...] = ()
    #: The last day of a future, and what it follows.
    expiry: date | None = None
    underlying: str | None = None
    #: The exchange's group for a share, for example "EQ" or "BE".
    series: str | None = None

    @property
    def calendar(self) -> TradingCalendar:
        return get_calendar(self.calendar_id)

    @property
    def issuer(self) -> str:
        """What the holder is really exposed to: one company on two exchanges, or one coin against two currencies."""
        if self.exchange in ("XNSE", "XBOM"):
            return self.symbol.rsplit(".", 1)[0]
        if self.underlying is not None:
            return self.underlying.rsplit(".", 1)[0]
        if self.market is MarketClass.CRYPTO and self.base_currency:
            return self.base_currency
        return self.symbol

    @property
    def country(self) -> str | None:
        """Where the security is listed. Currencies, coins, and world commodity prices belong to no country."""
        if self.expiry is not None:
            return "IN"
        if self.market not in (MarketClass.STOCKS, MarketClass.ETFS):
            return None
        return _COUNTRIES.get(self.calendar_id)

    @property
    def mic(self) -> str | None:
        """The exchange's own code (ISO 10383), where the listing exchange is known."""
        if self.exchange is not None and self.exchange in _DERIVATIVE_MICS:
            return _DERIVATIVE_MICS[self.exchange]
        return self.exchange if self.exchange in _COUNTRIES and self.exchange != "XNYS" else None

    @property
    def pip(self) -> float:
        """Smallest conventional move: a pip for currencies, a tick elsewhere."""
        return self.pip_size if self.pip_size is not None else self.tick_size

    def tick_for(self, price: float) -> float:
        """Minimum price step at ``price``. NSE cash equities use a price-dependent table."""
        if self.tick_table == "nse_cash":
            for ceiling, tick in _NSE_CASH_TICKS:
                if price <= ceiling:
                    return tick
        return self.tick_size

    def sized(self, quantity: float) -> str:
        """A quantity with its unit: "40 shares", "1 share", "0.5 BTC"."""
        unit = self.quantity_unit
        if quantity == 1 and unit.islower():
            unit = unit.removesuffix("s")
        return f"{plain(quantity)} {unit}"

    def round_price(self, price: float) -> float:
        tick = self.tick_for(price)
        return round(round(price / tick) * tick, max(self.precision, _decimals(tick)))

    def notional(self, quantity: float, price: float) -> float:
        """Position value in the quote currency."""
        return abs(quantity) * self.contract_size * price

    def quantity_errors(self, quantity: float) -> list[str]:
        """Why a quantity cannot be traded, or an empty list."""
        errors: list[str] = []
        unit = self.quantity_unit
        if quantity < self.min_quantity - 1e-12:
            errors.append(f"Quantity {plain(quantity)} is below the minimum of {plain(self.min_quantity)} {unit}.")
        if quantity > self.max_quantity + 1e-12:
            errors.append(f"Quantity {plain(quantity)} is above the maximum of {plain(self.max_quantity)} {unit}.")
        steps = quantity / self.lot_step
        if abs(steps - round(steps)) > 1e-6:
            errors.append(f"Quantity {plain(quantity)} is not a multiple of the {plain(self.lot_step)} {unit} step.")
        return errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "category": self.category.value,
            "market": self.market.value,
            "base_currency": self.base_currency,
            "quote_currency": self.quote_currency,
            "exchange": self.exchange,
            "mic": self.mic,
            "country": self.country,
            "series": self.series,
            "expiry": self.expiry.isoformat() if self.expiry else None,
            "underlying": self.underlying,
            "calendar": self.calendar_id,
            "timezone": self.calendar.timezone,
            "contract_size": self.contract_size,
            "tick_size": self.tick_size,
            "price_dependent_ticks": self.tick_table is not None,
            "precision": self.precision,
            "lot_step": self.lot_step,
            "min_quantity": self.min_quantity,
            "max_quantity": self.max_quantity,
            "quantity_unit": self.quantity_unit,
            "typical_spread": self.typical_spread,
            "max_leverage": self.max_leverage,
            "support": self.support.value,
            "isin": self.isin,
            "sector": self.sector,
            "data_providers": sorted(self.provider_symbols),
            "provider_symbols": dict(self.provider_symbols),
            "short_selling_allowed": self.short_selling_allowed,
            "notes": list(self.notes),
        }


#: NSE capital-market tick sizes in force since 15 April 2025 (upper price bound, tick).
_NSE_CASH_TICKS: tuple[tuple[float, float], ...] = (
    (249.99, 0.01),
    (1_000.0, 0.05),
    (5_000.0, 0.10),
    (10_000.0, 0.50),
    (20_000.0, 1.00),
    (float("inf"), 5.00),
)

_NSE_SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")


def _decimals(step: float) -> int:
    text = f"{step:.10f}".rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


def normalize_symbol(raw: str) -> str:
    """Canonical form: upper case, currency pairs without a separator (``eur/usd`` becomes ``EURUSD``)."""
    key = raw.strip().upper()
    if not key or len(key) > 32:
        raise InvalidRequestError("Instrument symbol must be between 1 and 32 characters.")
    if key.endswith((".NS", ".BO")):
        return key
    pair = key.replace("/", "").replace(" ", "")
    if pair in _REGISTRY:
        return pair
    dashless = pair.replace("-", "")
    if dashless in _REGISTRY:
        return dashless
    return key


def _fx(base: str, quote: str, spread_pips: float, max_leverage: float = 30.0) -> Instrument:
    jpy = quote == "JPY"
    pip = 0.01 if jpy else 0.0001
    symbol = f"{base}{quote}"
    inr = "INR" in (base, quote)
    if inr:
        pip = 0.0025
    return Instrument(
        symbol=symbol,
        name=f"{base}/{quote}",
        category=MarketCategory.FOREIGN_EXCHANGE,
        market=MarketClass.FOREX,
        base_currency=base,
        quote_currency=quote,
        calendar_id="FX",
        contract_size=100_000.0,
        tick_size=0.0025 if inr else pip / 10.0,
        precision=4 if inr else (3 if jpy else 5),
        lot_step=0.01,
        min_quantity=0.01,
        max_quantity=50.0,
        quantity_unit="lots",
        pip_size=pip,
        typical_spread=spread_pips * pip,
        max_leverage=max_leverage,
        provider_symbols={
            "twelve_data": f"{base}/{quote}",
            "alpha_vantage": symbol,
            "ecb": f"{base}/{quote}",
        },
        cost_model="fx_retail",
        notes=(
            (
                "Rupee pairs trade on NSE, BSE, and MSE currency segments, and RBI permits rupee derivatives "
                "only for hedging a contracted exposure.",
            )
            if inr
            else ()
        ),
    )


def nse_share(symbol: str, name: str, isin: str | None = None, sector: str | None = None) -> Instrument:
    providers = {"upstox": f"NSE_EQ|{isin}"} if isin else {}
    return Instrument(
        symbol=f"{symbol}.NS",
        name=name,
        category=MarketCategory.INDIAN_EQUITIES,
        market=MarketClass.STOCKS,
        base_currency=None,
        quote_currency="INR",
        calendar_id="XNSE",
        exchange="XNSE",
        contract_size=1.0,
        tick_size=0.05,
        tick_table="nse_cash",
        precision=2,
        quantity_unit="shares",
        typical_spread=0.10,
        max_leverage=1.0,
        isin=isin,
        sector=sector,
        provider_symbols=MappingProxyType(providers),
        cost_model="india_equity_delivery",
        short_selling_allowed=False,
        notes=("Delivery positions cannot be opened short in the Indian cash market.",),
    )


def bse_share(symbol: str, name: str, isin: str | None = None, sector: str | None = None) -> Instrument:
    providers = {"upstox": f"BSE_EQ|{isin}"} if isin else {}
    return Instrument(
        symbol=f"{symbol}.BO",
        name=name,
        category=MarketCategory.INDIAN_EQUITIES,
        market=MarketClass.STOCKS,
        quote_currency="INR",
        calendar_id="XBOM",
        exchange="XBOM",
        tick_size=0.05,
        quantity_unit="shares",
        typical_spread=0.10,
        isin=isin,
        sector=sector,
        provider_symbols=MappingProxyType(providers),
        cost_model="india_equity_delivery",
        short_selling_allowed=False,
        notes=("Delivery positions cannot be opened short in the Indian cash market.",),
    )


def _us(symbol: str, name: str, sector: str | None = None, *, etf: bool = False) -> Instrument:
    return Instrument(
        symbol=symbol,
        name=name,
        category=MarketCategory.GLOBAL_EQUITIES,
        market=MarketClass.ETFS if etf else MarketClass.STOCKS,
        quote_currency="USD",
        calendar_id="XNYS",
        exchange="US",
        quantity_unit="shares",
        typical_spread=0.02,
        max_leverage=2.0,
        sector=sector,
        provider_symbols={"twelve_data": symbol, "alpha_vantage": symbol},
        cost_model="us_equity",
    )


def _intl(symbol: str, name: str, calendar: str, currency: str, twelve: str, tick: float = 0.01) -> Instrument:
    return Instrument(
        symbol=symbol,
        name=name,
        category=MarketCategory.INTERNATIONAL_EQUITIES,
        market=MarketClass.STOCKS,
        quote_currency=currency,
        calendar_id=calendar,
        exchange=calendar,
        tick_size=tick,
        quantity_unit="shares",
        typical_spread=tick * 2,
        support=SupportState.DATA_ONLY,
        provider_symbols={"twelve_data": twelve},
        cost_model="generic_equity",
        notes=("Needs a paid data plan that covers this exchange.",),
    )


def _crypto(base: str, name: str, *, tick: float, step: float, kraken: str | None = None) -> list[Instrument]:
    precision = _decimals(tick)
    common: dict[str, Any] = {
        "category": MarketCategory.CRYPTOCURRENCIES,
        "market": MarketClass.CRYPTO,
        "base_currency": base,
        "calendar_id": "24X7",
        "contract_size": 1.0,
        "tick_size": tick,
        "precision": precision,
        "lot_step": step,
        "min_quantity": step,
        "quantity_unit": base,
        "typical_spread": tick * 2,
        "max_leverage": 1.0,
        "cost_model": "crypto_spot",
        "short_selling_allowed": False,
    }
    note = ("Spot crypto cannot be sold short in the paper account.",)
    usd = Instrument(
        symbol=f"{base}USD",
        name=f"{name} / US dollar",
        exchange="Kraken, Coinbase",
        quote_currency="USD",
        provider_symbols={
            "kraken": kraken or f"{base}USD",
            "coinbase": f"{base}-USD",
            "twelve_data": f"{base}/USD",
        },
        notes=note,
        **common,
    )
    usdt = Instrument(
        symbol=f"{base}USDT",
        name=f"{name} / Tether",
        exchange="Binance",
        quote_currency="USDT",
        provider_symbols={"binance": f"{base}USDT"},
        notes=(*note, "Priced in Tether, which is not the same as US dollars."),
        **common,
    )
    return [usd, usdt]


def _future(
    symbol: str,
    name: str,
    category: MarketCategory,
    size: float,
    tick: float,
    currency: str = "USD",
    calendar: str = "CMES",
    market: MarketClass = MarketClass.COMMODITIES,
    note: str = "Contract terms are loaded for research; no free feed supplies this contract's prices.",
) -> Instrument:
    return Instrument(
        symbol=symbol,
        name=name,
        category=category,
        market=market,
        quote_currency=currency,
        calendar_id=calendar,
        exchange=calendar,
        contract_size=size,
        tick_size=tick,
        precision=_decimals(tick),
        quantity_unit="contracts",
        max_quantity=100.0,
        typical_spread=tick,
        max_leverage=15.0,
        support=SupportState.RESEARCH_ONLY,
        cost_model="futures",
        notes=(note,),
    )


def _build() -> dict[str, Instrument]:
    items: list[Instrument] = []

    items += [
        _fx("EUR", "USD", 1.0),
        _fx("GBP", "USD", 1.3),
        _fx("USD", "JPY", 1.1),
        _fx("AUD", "USD", 1.2),
        _fx("USD", "CAD", 1.4),
        _fx("USD", "CHF", 1.3),
        _fx("EUR", "GBP", 1.4),
        _fx("NZD", "USD", 1.6, 20.0),
        _fx("EUR", "JPY", 1.6, 20.0),
        _fx("GBP", "JPY", 2.4, 20.0),
        _fx("EUR", "CHF", 1.8, 20.0),
        _fx("AUD", "JPY", 1.9, 20.0),
        _fx("EUR", "AUD", 2.2, 20.0),
        _fx("USD", "SGD", 2.5, 20.0),
        _fx("USD", "INR", 2.0, 20.0),
        _fx("EUR", "INR", 3.0, 20.0),
        _fx("GBP", "INR", 3.0, 20.0),
        _fx("JPY", "INR", 3.0, 20.0),
    ]

    indian = [
        ("RELIANCE", "Reliance Industries", "INE002A01018", "Energy"),
        ("HDFCBANK", "HDFC Bank", "INE040A01034", "Financials"),
        ("ICICIBANK", "ICICI Bank", "INE090A01021", "Financials"),
        ("SBIN", "State Bank of India", "INE062A01020", "Financials"),
        ("AXISBANK", "Axis Bank", "INE238A01034", "Financials"),
        ("KOTAKBANK", "Kotak Mahindra Bank", "INE237A01036", "Financials"),
        ("BAJFINANCE", "Bajaj Finance", "INE296A01032", "Financials"),
        ("TCS", "Tata Consultancy Services", "INE467B01029", "Information Technology"),
        ("INFY", "Infosys", "INE009A01021", "Information Technology"),
        ("TECHM", "Tech Mahindra", "INE669C01036", "Information Technology"),
        ("BHARTIARTL", "Bharti Airtel", "INE397D01024", "Communication Services"),
        ("ITC", "ITC", "INE154A01025", "Consumer Staples"),
        ("LT", "Larsen & Toubro", "INE018A01030", "Industrials"),
        ("BEL", "Bharat Electronics", "INE263A01024", "Industrials"),
        ("ADANIPORTS", "Adani Ports and SEZ", "INE742F01042", "Industrials"),
        ("ADANIENT", "Adani Enterprises", "INE423A01024", "Industrials"),
        ("INDIGO", "InterGlobe Aviation", "INE646L01027", "Industrials"),
        ("M&M", "Mahindra & Mahindra", "INE101A01026", "Consumer Discretionary"),
        ("MARUTI", "Maruti Suzuki India", "INE585B01010", "Consumer Discretionary"),
        ("ETERNAL", "Eternal", "INE758T01015", "Consumer Discretionary"),
        ("CIPLA", "Cipla", "INE059A01026", "Health Care"),
        ("DRREDDY", "Dr. Reddy's Laboratories", "INE089A01031", "Health Care"),
        ("DIVISLAB", "Divi's Laboratories", "INE361B01024", "Health Care"),
    ]
    items += [nse_share(symbol, name, isin, sector) for symbol, name, isin, sector in indian]
    items += [
        bse_share("RELIANCE", "Reliance Industries (BSE)", "INE002A01018", "Energy"),
        bse_share("HDFCBANK", "HDFC Bank (BSE)", "INE040A01034", "Financials"),
        bse_share("TCS", "Tata Consultancy Services (BSE)", "INE467B01029", "Information Technology"),
    ]

    items += [
        _us("AAPL", "Apple", "Information Technology"),
        _us("MSFT", "Microsoft", "Information Technology"),
        _us("NVDA", "NVIDIA", "Information Technology"),
        _us("IBM", "IBM", "Information Technology"),
        _us("AMZN", "Amazon.com", "Consumer Discretionary"),
        _us("TSLA", "Tesla", "Consumer Discretionary"),
        _us("GOOGL", "Alphabet", "Communication Services"),
        _us("META", "Meta Platforms", "Communication Services"),
        _us("JPM", "JPMorgan Chase", "Financials"),
        _us("XOM", "Exxon Mobil", "Energy"),
        _us("JNJ", "Johnson & Johnson", "Health Care"),
        _us("PG", "Procter & Gamble", "Consumer Staples"),
        _us("SPY", "SPDR S&P 500 ETF", etf=True),
        _us("QQQ", "Invesco QQQ Trust", etf=True),
        _us("TLT", "iShares 20+ Year Treasury Bond ETF", etf=True),
        _us("GLD", "SPDR Gold Shares", etf=True),
        _us("USO", "United States Oil Fund", etf=True),
        _us("KRBN", "KraneShares Global Carbon Strategy ETF", etf=True),
    ]

    items += [
        _intl("SHEL.L", "Shell (London)", "XLON", "GBX", "SHEL:LSE", 0.5),
        _intl("SAP.DE", "SAP (Xetra)", "XETR", "EUR", "SAP:XETR", 0.02),
        _intl("7203.T", "Toyota Motor (Tokyo)", "XTKS", "JPY", "7203:JPX", 0.5),
        _intl("0700.HK", "Tencent (Hong Kong)", "XHKG", "HKD", "0700:HKEX", 0.2),
    ]

    items += _crypto("BTC", "Bitcoin", tick=0.01, step=0.00001, kraken="XBTUSD")
    items += _crypto("ETH", "Ether", tick=0.01, step=0.0001)
    items += _crypto("SOL", "Solana", tick=0.01, step=0.01)
    items += _crypto("XRP", "XRP", tick=0.0001, step=0.1)
    items += _crypto("ADA", "Cardano", tick=0.0001, step=0.1)
    items += _crypto("DOGE", "Dogecoin", tick=0.00001, step=1.0, kraken="XDGUSD")
    items.append(
        Instrument(
            symbol="USDTUSD",
            name="Tether / US dollar",
            category=MarketCategory.CRYPTOCURRENCIES,
            market=MarketClass.CRYPTO,
            base_currency="USDT",
            quote_currency="USD",
            calendar_id="24X7",
            exchange="Kraken, Coinbase",
            tick_size=0.0001,
            precision=4,
            quantity_unit="USDT",
            typical_spread=0.0001,
            support=SupportState.DATA_ONLY,
            provider_symbols={"kraken": "USDTUSD", "coinbase": "USDT-USD"},
            cost_model="crypto_spot",
            notes=("Used to convert Tether-priced results into dollars.",),
        )
    )

    metal: dict[str, Any] = {
        "category": MarketCategory.COMMODITIES,
        "market": MarketClass.COMMODITIES,
        "quote_currency": "USD",
        "calendar_id": "FX",
        "lot_step": 0.01,
        "min_quantity": 0.01,
        "max_quantity": 20.0,
        "quantity_unit": "lots",
        "max_leverage": 20.0,
        "cost_model": "fx_retail",
    }
    items += [
        Instrument(
            symbol="XAUUSD",
            name="Gold / US dollar (spot)",
            base_currency="XAU",
            contract_size=100.0,
            tick_size=0.01,
            pip_size=0.1,
            precision=2,
            typical_spread=0.25,
            provider_symbols={"twelve_data": "XAU/USD"},
            notes=("One lot is 100 troy ounces.",),
            **metal,
        ),
        Instrument(
            symbol="XAGUSD",
            name="Silver / US dollar (spot)",
            base_currency="XAG",
            contract_size=5_000.0,
            tick_size=0.001,
            pip_size=0.01,
            precision=3,
            typical_spread=0.02,
            provider_symbols={"twelve_data": "XAG/USD"},
            notes=("One lot is 5,000 troy ounces.",),
            **metal,
        ),
        _future("GC", "COMEX gold futures", MarketCategory.COMMODITIES, 100.0, 0.10),
        _future("HG", "COMEX copper futures", MarketCategory.COMMODITIES, 25_000.0, 0.0005),
        _future("ZC", "CBOT corn futures", MarketCategory.COMMODITIES, 50.0, 0.25),
        _future("CL", "NYMEX WTI crude oil futures", MarketCategory.ENERGY, 1_000.0, 0.01),
        _future("BZ", "Brent crude oil futures", MarketCategory.ENERGY, 1_000.0, 0.01),
        _future("NG", "NYMEX natural gas futures", MarketCategory.ENERGY, 10_000.0, 0.001),
        _future("CRUDEOIL.MCX", "MCX crude oil futures", MarketCategory.ENERGY, 100.0, 1.0, "INR", "XMCX"),
        _future("ES", "CME E-mini S&P 500 futures", MarketCategory.FUTURES, 50.0, 0.25, market=MarketClass.INDICES),
        _future("NQ", "CME E-mini Nasdaq-100 futures", MarketCategory.FUTURES, 20.0, 0.25, market=MarketClass.INDICES),
        _future(
            "NIFTYFUT",
            "NSE Nifty 50 index futures",
            MarketCategory.FUTURES,
            65.0,
            0.1,
            "INR",
            "XNSE",
            MarketClass.INDICES,
            "Lot size 65 since the January 2026 expiries. Needs an exchange or broker derivatives feed.",
        ),
        _future(
            "BANKNIFTYFUT",
            "NSE Nifty Bank index futures",
            MarketCategory.FUTURES,
            30.0,
            0.2,
            "INR",
            "XNSE",
            MarketClass.INDICES,
            "Lot size 30 since the January 2026 expiries. Needs an exchange or broker derivatives feed.",
        ),
        _future(
            "NIFTYOPT",
            "NSE Nifty 50 index options",
            MarketCategory.OPTIONS,
            65.0,
            0.05,
            "INR",
            "XNSE",
            MarketClass.INDICES,
            "Used by the options pricing model. Option-chain prices need an exchange or broker feed.",
        ),
        _future(
            "SPYOPT",
            "SPY equity options",
            MarketCategory.OPTIONS,
            100.0,
            0.01,
            "USD",
            "XNYS",
            MarketClass.ETFS,
            "Used by the options pricing model. Option-chain prices need a licensed feed.",
        ),
        _future(
            "ZN",
            "CBOT 10-year US Treasury note futures",
            MarketCategory.FIXED_INCOME,
            1_000.0,
            0.015625,
            market=MarketClass.UNKNOWN,
        ),
        _future(
            "EUA",
            "EU carbon allowance futures",
            MarketCategory.CARBON,
            1_000.0,
            0.01,
            "EUR",
            "XETR",
            MarketClass.UNKNOWN,
            "Exchange data is licensed. KRBN, a US-listed carbon fund, is the nearest instrument with a free feed.",
        ),
    ]

    def index(symbol: str, name: str, currency: str, cal: str, providers: dict[str, str]) -> Instrument:
        return Instrument(
            symbol=symbol,
            name=name,
            category=MarketCategory.INDICES,
            market=MarketClass.INDICES,
            quote_currency=currency,
            calendar_id=cal,
            tick_size=0.05,
            quantity_unit="index points",
            typical_spread=0.0,
            support=SupportState.DATA_ONLY,
            provider_symbols=providers,
            notes=("An index is a benchmark and cannot be bought directly.",),
        )

    items += [
        index("NIFTY50", "Nifty 50", "INR", "XNSE", {"upstox": "NSE_INDEX|Nifty 50"}),
        index("BANKNIFTY", "Nifty Bank", "INR", "XNSE", {"upstox": "NSE_INDEX|Nifty Bank"}),
        index("INDIAVIX", "India VIX", "INR", "XNSE", {"upstox": "NSE_INDEX|India VIX"}),
        index("SENSEX", "BSE Sensex", "INR", "XBOM", {"upstox": "BSE_INDEX|SENSEX"}),
        index("US500", "S&P 500", "USD", "XNYS", {"twelve_data": "SPX"}),
        index("NDX", "Nasdaq-100", "USD", "XNYS", {"twelve_data": "NDX"}),
    ]
    items.append(
        Instrument(
            symbol="EVENT",
            name="Event and prediction contracts",
            category=MarketCategory.PREDICTION_MARKETS,
            market=MarketClass.UNKNOWN,
            quote_currency="USD",
            calendar_id="24X7",
            quantity_unit="contracts",
            support=SupportState.UNSUPPORTED,
            notes=("SEBI warned on 30 April 2025 that opinion-trading platforms fall outside its protection.",),
        )
    )
    return {item.symbol: item for item in items}


_REGISTRY: dict[str, Instrument] = {}
_REGISTRY.update(_build())


class Listed(Protocol):
    """One line of an exchange's list (``services/markets/listings.py``)."""

    @property
    def symbol(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def key(self) -> str: ...
    @property
    def isin(self) -> str | None: ...
    @property
    def expiry(self) -> date | None: ...
    @property
    def underlying(self) -> str | None: ...
    @property
    def active(self) -> bool: ...

    def instrument(self) -> Instrument: ...


#: The exchanges' complete lists, once they were read. Empty until then.
_listed: Mapping[str, Listed] = {}


def use_listed(rows: Mapping[str, Listed]) -> None:
    """Make the exchanges' lists known to every part of the application. An empty mapping forgets them."""
    global _listed
    _listed = rows


def listed() -> Mapping[str, Listed]:
    return _listed


def find_instrument(symbol: str) -> Instrument | None:
    """An instrument by its symbol.

    While no list of the exchange is loaded, any NSE or BSE code gives a standard share. With the list, a code that is
    not on it is unknown, so a typing mistake does not become a share.
    """
    key = normalize_symbol(symbol)
    found, line = _REGISTRY.get(key), _listed.get(key)
    if found is not None:
        # A split changes a share's ISIN, and with it the key at the data source. The newer list knows it.
        if line is not None and line.isin and line.isin != found.isin:
            return replace(found, isin=line.isin, provider_symbols={**found.provider_symbols, "upstox": line.key})
        return found
    if line is not None:
        return line.instrument()
    suffix = key[-3:]
    if suffix in (".NS", ".BO") and _NSE_SYMBOL.match(key[:-3]) and not _has_list(suffix):
        return standard_share(key)
    return None


def _has_list(suffix: str) -> bool:
    return f"RELIANCE{suffix}" in _listed


def standard_share(key: str) -> Instrument:
    """The usual terms of an NSE or BSE share about which nothing more is known."""
    build = nse_share if key.endswith(".NS") else bse_share
    return build(key[:-3], key[:-3])


def get_instrument(symbol: str) -> Instrument:
    found = find_instrument(symbol)
    if found is None:
        raise InvalidRequestError(f"Unknown instrument '{symbol[:32]}'. {_hint(symbol)}")
    return found


def _hint(symbol: str) -> str:
    key = symbol.strip().upper()[:32]
    known = [*_REGISTRY, *(s for s, row in _listed.items() if row.active)]
    if f"{key}.NS" in _listed:
        return f"Did you mean {key}.NS?"
    close = difflib.get_close_matches(key, dict.fromkeys(known), 3, 0.85)
    close = close or [f"{i.symbol} ({i.name})" for i in search_instruments(key.split(".")[0], limit=3)]
    if close:
        return f"Did you mean {', '.join(close)}?"
    return "Search the instrument list, or add '.NS' or '.BO' for an Indian share."


def all_instruments() -> list[Instrument]:
    """The instruments that are built in, with their sectors. The exchanges' lists are searched, never listed whole."""
    return list(_REGISTRY.values())


def front_contract(underlying: str, today: date) -> Instrument | None:
    """The future of ``underlying`` that ends next."""
    rows = [r for r in _listed.values() if r.underlying == underlying and r.active and r.expiry and r.expiry >= today]
    return min(rows, key=lambda r: r.expiry or today).instrument() if rows else None


def _rank(needle: str, symbol: str, name: str) -> int | None:
    """How well something matches what was typed. 0 is best, ``None`` is not at all."""
    code, title = symbol.lower(), name.lower()
    if needle in (code, code.split(".")[0]):
        return 0
    if code.startswith(needle):
        return 1
    if title.startswith(needle):
        return 2
    if f" {needle}" in title:
        return 3
    return 4 if needle in code or needle in title else None


def _matches(needle: str) -> Iterator[tuple[tuple[int, int, date, int, str], str]]:
    for symbol, item in _REGISTRY.items():
        rank = _rank(needle, symbol, item.name)
        if rank is not None:
            yield (rank, _LAST["BO"] if symbol.endswith(".BO") else 0, date.min, len(symbol), symbol), symbol
    for symbol, row in _listed.items():
        if row.active and symbol not in _REGISTRY:
            rank = _rank(needle, symbol, row.name)
            if rank is not None:
                last = _LAST.get(symbol.rsplit(".", 1)[-1], 1)
                yield (rank, last, row.expiry or date.min, len(symbol), symbol), symbol


#: Among equals, shares on NSE come first, then indexes, the futures, and BSE.
_LAST = {"NS": 1, "IX": 2, "FUT": 3, "MCX": 3, "BO": 4, "BFUT": 5}


def search_instruments(
    query: str = "", *, category: MarketCategory | None = None, limit: int = 200
) -> list[Instrument]:
    """The best matches first. Without a query, the built-in instruments."""
    needle = " ".join(query.lower().split())
    symbols = [s for _, s in sorted(_matches(needle))] if needle else list(_REGISTRY)
    out: list[Instrument] = []
    for symbol in symbols:
        item = find_instrument(symbol)
        if item is not None and (category is None or item.category is category):
            out.append(item)
            if len(out) >= limit:
                break
    return out
