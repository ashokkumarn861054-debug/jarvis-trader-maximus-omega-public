"""Validated Forex instrument metadata and extensible multi-market registry."""

from __future__ import annotations

from dataclasses import dataclass

from core.contracts.schemas import MarketClass


@dataclass(frozen=True)
class InstrumentSpec:
    symbol: str
    market: MarketClass
    base_currency: str
    quote_currency: str
    pip_size: float
    tick_size: float
    contract_size: float
    min_lot: float
    max_lot: float
    typical_spread_pips: float
    precision: int
    validated: bool = True
    sessions: tuple[str, ...] = ("Sydney", "Tokyo", "London", "New York")


FOREX_INSTRUMENTS: dict[str, InstrumentSpec] = {
    "EURUSD": InstrumentSpec("EURUSD", MarketClass.FOREX, "EUR", "USD", 0.0001, 0.00001, 100000.0, 0.01, 50.0, 1.0, 5),
    "GBPUSD": InstrumentSpec("GBPUSD", MarketClass.FOREX, "GBP", "USD", 0.0001, 0.00001, 100000.0, 0.01, 50.0, 1.3, 5),
    "USDJPY": InstrumentSpec("USDJPY", MarketClass.FOREX, "USD", "JPY", 0.01, 0.001, 100000.0, 0.01, 50.0, 1.1, 3),
    "AUDUSD": InstrumentSpec("AUDUSD", MarketClass.FOREX, "AUD", "USD", 0.0001, 0.00001, 100000.0, 0.01, 50.0, 1.2, 5),
    "USDCAD": InstrumentSpec("USDCAD", MarketClass.FOREX, "USD", "CAD", 0.0001, 0.00001, 100000.0, 0.01, 50.0, 1.4, 5),
    "USDCHF": InstrumentSpec("USDCHF", MarketClass.FOREX, "USD", "CHF", 0.0001, 0.00001, 100000.0, 0.01, 50.0, 1.3, 5),
    "EURGBP": InstrumentSpec("EURGBP", MarketClass.FOREX, "EUR", "GBP", 0.0001, 0.00001, 100000.0, 0.01, 50.0, 1.4, 5),
}

# Extensible registry entries for non-Forex markets (explicitly validated=False until live adapter tested)
PLANNED_INSTRUMENTS: dict[str, InstrumentSpec] = {
    "XAUUSD": InstrumentSpec(
        "XAUUSD", MarketClass.COMMODITIES, "XAU", "USD", 0.1, 0.01, 100.0, 0.01, 20.0, 2.5, 2, validated=False
    ),
    "BTCUSD": InstrumentSpec(
        "BTCUSD", MarketClass.CRYPTO, "BTC", "USD", 1.0, 0.01, 1.0, 0.001, 10.0, 15.0, 2, validated=False
    ),
    "AAPL": InstrumentSpec(
        "AAPL", MarketClass.STOCKS, "AAPL", "USD", 0.01, 0.01, 1.0, 1.0, 1000.0, 0.02, 2, validated=False
    ),
    "SPY": InstrumentSpec(
        "SPY", MarketClass.ETFS, "SPY", "USD", 0.01, 0.01, 1.0, 1.0, 1000.0, 0.02, 2, validated=False
    ),
    "US500": InstrumentSpec(
        "US500", MarketClass.INDICES, "US500", "USD", 0.25, 0.25, 1.0, 0.1, 100.0, 0.5, 2, validated=False
    ),
}


def get_instrument_spec(symbol: str) -> InstrumentSpec | None:
    key = symbol.upper().replace("/", "").replace("-", "")
    return FOREX_INSTRUMENTS.get(key) or PLANNED_INSTRUMENTS.get(key)


def list_validated_forex() -> list[InstrumentSpec]:
    return list(FOREX_INSTRUMENTS.values())


def list_all_instruments() -> list[InstrumentSpec]:
    return [*FOREX_INSTRUMENTS.values(), *PLANNED_INSTRUMENTS.values()]
