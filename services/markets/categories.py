"""Assessment of the thirteen target market categories.

This is reference data: what each category needs and what this project can do with it today. Run-time
connection state is reported separately by the market-data service and is never copied into this table.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from services.markets.instruments import MarketCategory, all_instruments


@dataclass(frozen=True)
class CategoryAssessment:
    category: MarketCategory
    title: str
    data_providers: tuple[str, ...]
    identifiers: str
    calendars: str
    currency_conventions: str
    contract_specifications: str
    data_types: tuple[str, ...]
    history: str
    latency: str
    licensing: str
    broker_availability: str
    regional_restrictions: str
    authentication: str
    api_cost: str
    testing: str
    execution: str


_NO_BROKER = "None in this application. The paper account is the only place for orders."

ASSESSMENTS: tuple[CategoryAssessment, ...] = (
    CategoryAssessment(
        MarketCategory.GLOBAL_EQUITIES,
        "Global equities (US listings and funds)",
        ("twelve_data", "alpha_vantage", "file import"),
        "Ticker, for example AAPL",
        "NYSE rules, computed and checked against the published 2027 to 2029 calendar",
        "US dollars",
        "One share",
        ("bars", "last price"),
        "Alpha Vantage free keys return the latest 100 days; Twelve Data returns up to 5,000 bars per call",
        "Real time on Twelve Data, end of day on a free Alpha Vantage key",
        "Free keys are for personal or internal use",
        "Alpaca: a practice account, and a real account for reading. Real orders are blocked for residents of India",
        "Indian residents: Liberalised Remittance Scheme limits, no margin",
        "API key",
        "Free: 800 calls a day on Twelve Data",
        "Contract tests on recorded shapes; live check with the vendors' public demo keys",
        "Paper, and practice at Alpaca",
    ),
    CategoryAssessment(
        MarketCategory.INDIAN_EQUITIES,
        "Indian equities (NSE and BSE)",
        ("upstox", "NSE or BSE UDiFF file import"),
        "Trading symbol with .NS or .BO, and ISIN",
        "Official NSE circulars for 2026 and 2027",
        "Indian rupees",
        "One share; tick depends on price",
        ("bars",),
        "Daily bars from January 2000 and minute bars from January 2022 on Upstox",
        "Intraday bars during the session, end of day otherwise",
        "Upstox allows private use only, including paper trading, and expects an Upstox account. NSE's website "
        "terms prohibit automated collection and any virtual-trading use, so no NSE downloader is included",
        "Upstox and Zerodha, once you connect your own account. Real orders stay off until you allow them",
        "SEBI rules for API and algorithmic orders",
        "None for Upstox history; private-use confirmation in settings",
        "Free",
        "Contract tests on recorded shapes; live check against Upstox",
        "Paper, and your own account at Upstox or Zerodha",
    ),
    CategoryAssessment(
        MarketCategory.INTERNATIONAL_EQUITIES,
        "International equities (London, Xetra, Tokyo, Hong Kong)",
        ("twelve_data", "file import"),
        "Ticker with exchange suffix, for example SAP.DE",
        "Session hours only; holidays are not loaded",
        "Local currency; London prices are in pence (GBX) and are converted",
        "One share",
        ("bars",),
        "Depends on the plan",
        "Depends on the plan",
        "Exchange licenses are sold as data add-ons",
        _NO_BROKER,
        "Indian residents: Liberalised Remittance Scheme limits, no margin",
        "API key on a paid plan",
        "Paid",
        "File import tested; no live feed tested",
        "Data only",
    ),
    CategoryAssessment(
        MarketCategory.FOREIGN_EXCHANGE,
        "Foreign exchange",
        ("twelve_data", "alpha_vantage", "ecb"),
        "Six-letter pair, for example EURUSD",
        "Sunday 17:00 to Friday 17:00 New York time",
        "Quote currency, converted to the account currency at a sourced rate",
        "100,000 units of the base currency per lot",
        ("bars", "bid and ask", "daily reference rates"),
        "Daily history on all three; intraday on Twelve Data",
        "Real time on Twelve Data, daily from the European Central Bank",
        "Central-bank reference rates are not dealing prices",
        "OANDA: a practice account only",
        "Indian residents: RBI-authorized persons and platforms only",
        "API key, or none for European Central Bank rates",
        "Free tiers available",
        "Contract tests on recorded shapes; live check with the vendors' public demo keys",
        "Paper, and practice at OANDA",
    ),
    CategoryAssessment(
        MarketCategory.CRYPTOCURRENCIES,
        "Cryptocurrencies (spot)",
        ("binance", "kraken", "coinbase", "twelve_data"),
        "Pair, for example BTCUSD or BTCUSDT",
        "Always open",
        "US dollars or Tether, which are treated as different currencies",
        "One coin",
        ("bars", "bid and ask", "order book", "trades", "streaming"),
        "Long on Binance; the latest 720 bars on Kraken; Coinbase gives 300 bars at a time, which are joined",
        "Real time",
        "Public market-data endpoints; each exchange's terms apply",
        _NO_BROKER,
        "India: providers must be registered with FIU-IND",
        "None for public data",
        "Free",
        "Contract tests on documented shapes; live check against Binance, Kraken, and Coinbase",
        "Paper only, long only",
    ),
    CategoryAssessment(
        MarketCategory.COMMODITIES,
        "Commodities",
        ("twelve_data", "file import"),
        "Spot metal pair or futures root",
        "FX hours for spot metals; CME Globex hours for futures without holidays",
        "US dollars",
        "Loaded for gold, silver, copper, and corn",
        ("bars",),
        "Depends on the plan",
        "Depends on the plan",
        "Exchange futures data is licensed",
        _NO_BROKER,
        "Indian residents: domestic exchanges only for margined products",
        "API key",
        "Spot metals need a plan that includes them",
        "Specification and money tests; no live feed tested",
        "Spot metals paper only; futures research only",
    ),
    CategoryAssessment(
        MarketCategory.FUTURES,
        "Futures",
        ("file import",),
        "Contract root, for example ES or NIFTYFUT",
        "CME Globex or NSE hours",
        "Contract currency",
        "Multiplier and tick loaded for index, metal, energy, and rate contracts",
        ("bars",),
        "Whatever the imported file holds",
        "Not available without a licensed feed",
        "Licensed by the exchange",
        _NO_BROKER,
        "Indian residents: overseas futures margin cannot be remitted",
        "Broker or vendor account",
        "Paid",
        "Basis, roll, and margin calculations are unit tested",
        "Research only",
    ),
    CategoryAssessment(
        MarketCategory.OPTIONS,
        "Options",
        ("file import",),
        "Underlying, expiry, strike, and type",
        "Venue hours",
        "Contract currency",
        "Lot size loaded for Nifty 50 and US equity options",
        ("option chain by file",),
        "Whatever the imported file holds",
        "Not available without a licensed feed",
        "Licensed by the exchange",
        _NO_BROKER,
        "Indian residents: overseas option writing needs margin that cannot be remitted",
        "Broker or vendor account",
        "Paid",
        "Black-Scholes prices, greeks, and implied volatility checked against published values",
        "Research only",
    ),
    CategoryAssessment(
        MarketCategory.FIXED_INCOME,
        "Bonds and fixed income",
        ("twelve_data for bond funds", "file import"),
        "Bond ETF ticker or futures root",
        "NYSE or CME hours",
        "US dollars",
        "Ten-year note futures loaded",
        ("bars",),
        "Bond funds: as for US equities",
        "Bond funds: as for US equities",
        "Cash bond prices are licensed",
        _NO_BROKER,
        "Indian residents: Liberalised Remittance Scheme limits",
        "API key",
        "Free tier covers bond funds",
        "Yield, duration, and convexity calculations are unit tested",
        "Bond funds paper only; futures research only",
    ),
    CategoryAssessment(
        MarketCategory.INDICES,
        "Indices",
        ("upstox", "twelve_data"),
        "Index name, for example NIFTY50",
        "Venue hours",
        "Index points",
        "Not tradable",
        ("bars",),
        "Daily from January 2000 on Upstox",
        "Intraday on Upstox",
        "Index data belongs to the index provider; private use only",
        "An index cannot be bought",
        "None for viewing",
        "Private-use confirmation, or API key",
        "Free for Indian indices on Upstox",
        "Contract tests on recorded shapes; live check against Upstox",
        "Data only",
    ),
    CategoryAssessment(
        MarketCategory.ENERGY,
        "Energy",
        ("twelve_data for energy funds", "file import"),
        "Futures root or fund ticker",
        "CME Globex or MCX hours without holidays",
        "US dollars or rupees",
        "WTI, Brent, natural gas, and MCX crude loaded",
        ("bars",),
        "Whatever the imported file holds",
        "Not available without a licensed feed",
        "Licensed by the exchange",
        _NO_BROKER,
        "Indian residents: domestic exchanges only for margined products",
        "Broker or vendor account",
        "Paid",
        "Specification and money tests; no live feed tested",
        "Research only",
    ),
    CategoryAssessment(
        MarketCategory.CARBON,
        "Carbon and environmental markets",
        ("twelve_data for KRBN", "file import"),
        "Futures root or fund ticker",
        "Venue hours",
        "Euros for EU allowances, dollars for KRBN",
        "EU allowance contract loaded",
        ("bars",),
        "KRBN: as for US equities",
        "KRBN: as for US equities",
        "Allowance prices are licensed by the exchange",
        _NO_BROKER,
        "Not assessed for direct allowance trading",
        "API key for KRBN",
        "Free tier covers KRBN",
        "Specification tests; no allowance feed tested",
        "KRBN paper only; allowances research only",
    ),
    CategoryAssessment(
        MarketCategory.PREDICTION_MARKETS,
        "Event and prediction markets",
        (),
        "Not assigned",
        "Always open",
        "Not applicable",
        "Not loaded",
        (),
        "None",
        "None",
        "Not assessed",
        "None",
        "India: SEBI has warned against opinion-trading platforms",
        "Not applicable",
        "Not applicable",
        "Rejection is tested",
        "Unsupported",
    ),
)


def category_overview() -> list[dict[str, Any]]:
    """Assessment rows plus the number of instruments and their support states."""
    out: list[dict[str, Any]] = []
    items = all_instruments()
    for row in ASSESSMENTS:
        members = [i for i in items if i.category is row.category]
        states: dict[str, int] = {}
        for member in members:
            states[member.support.value] = states.get(member.support.value, 0) + 1
        data = asdict(row)
        data["category"] = row.category.value
        data["instrument_count"] = len(members)
        data["support_states"] = states
        out.append(data)
    return out
