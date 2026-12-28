"""Forex view of the unified instrument registry.

Kept so that existing imports continue to work. New code should use :mod:`services.markets.instruments`.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.contracts.schemas import MarketClass
from services.markets.instruments import Instrument, all_instruments, find_instrument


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


#: The seven pairs the first releases supported. ``validated`` has always meant "specification checked".
_ORIGINAL_PAIRS = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURGBP")


def _to_spec(item: Instrument, validated: bool) -> InstrumentSpec:
    return InstrumentSpec(
        symbol=item.symbol,
        market=item.market,
        base_currency=item.base_currency or item.symbol,
        quote_currency=item.quote_currency,
        pip_size=item.pip,
        tick_size=item.tick_size,
        contract_size=item.contract_size,
        min_lot=item.min_quantity,
        max_lot=item.max_quantity,
        typical_spread_pips=round(item.typical_spread / item.pip, 4),
        precision=item.precision,
        validated=validated,
        sessions=("Sydney", "Tokyo", "London", "New York") if item.market is MarketClass.FOREX else (),
    )


FOREX_INSTRUMENTS: dict[str, InstrumentSpec] = {
    item.symbol: _to_spec(item, True)
    for item in all_instruments()
    if item.market is MarketClass.FOREX and item.symbol in _ORIGINAL_PAIRS
}


def get_instrument_spec(symbol: str) -> InstrumentSpec | None:
    item = find_instrument(symbol)
    return None if item is None else _to_spec(item, item.market is MarketClass.FOREX)


def list_validated_forex() -> list[InstrumentSpec]:
    return [_to_spec(item, True) for item in all_instruments() if item.market is MarketClass.FOREX]


def list_all_instruments() -> list[InstrumentSpec]:
    return [_to_spec(item, item.market is MarketClass.FOREX) for item in all_instruments()]
