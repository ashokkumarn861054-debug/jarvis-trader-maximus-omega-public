"""Currency conversion for profit, loss, exposure, and margin.

The rates come from the market-data layer through a small callable, so this module has no network code and
can be tested exactly. A missing rate raises :class:`MissingFxRateError`; it is never replaced by a guess.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from core.contracts.market import DataClass
from core.exceptions import MissingFxRateError


@dataclass(frozen=True)
class FxRate:
    """Units of ``quote`` per one unit of ``base``."""

    base: str
    quote: str
    rate: float
    as_of: datetime | None
    source: str
    data_class: DataClass


#: Returns the price of ``base`` in ``quote`` for a directly quoted pair, or ``None``.
PairLookup = Callable[[str, str], FxRate | None]

#: Minor units quoted on some exchanges, with their size in the major currency.
_MINOR_UNITS: dict[str, tuple[str, float]] = {"GBX": ("GBP", 0.01), "GBPENCE": ("GBP", 0.01), "ZAC": ("ZAR", 0.01)}

_PIVOTS = ("USD", "EUR")


class CurrencyConverter:
    """Converts amounts using direct, inverse, or one-pivot cross rates."""

    def __init__(self, lookup: PairLookup) -> None:
        self._lookup = lookup

    def rate(self, source: str, target: str) -> FxRate:
        """How many units of ``target`` one unit of ``source`` buys."""
        src, src_factor = _MINOR_UNITS.get(source.upper(), (source.upper(), 1.0))
        dst, dst_factor = _MINOR_UNITS.get(target.upper(), (target.upper(), 1.0))
        scale = src_factor / dst_factor
        if src == dst:
            return FxRate(source, target, scale, None, "identity", DataClass.LIVE)
        found = self._direct_or_inverse(src, dst)
        if found is None:
            for pivot in _PIVOTS:
                if pivot in (src, dst):
                    continue
                first = self._direct_or_inverse(src, pivot)
                second = self._direct_or_inverse(pivot, dst) if first else None
                if first and second:
                    found = FxRate(
                        src,
                        dst,
                        first.rate * second.rate,
                        _older(first.as_of, second.as_of),
                        f"{first.source} x {second.source} via {pivot}",
                        _weaker(first.data_class, second.data_class),
                    )
                    break
        if found is None:
            raise MissingFxRateError(f"No exchange rate from {source} to {target} is available from any data source.")
        return FxRate(source, target, found.rate * scale, found.as_of, found.source, found.data_class)

    def convert(self, amount: float, source: str, target: str) -> float:
        return amount * self.rate(source, target).rate

    def _direct_or_inverse(self, base: str, quote: str) -> FxRate | None:
        direct = self._lookup(base, quote)
        if direct is not None and _usable(direct.rate):
            return direct
        inverse = self._lookup(quote, base)
        if inverse is not None and _usable(inverse.rate):
            return FxRate(base, quote, 1.0 / inverse.rate, inverse.as_of, inverse.source, inverse.data_class)
        return None


def _usable(rate: float) -> bool:
    return math.isfinite(rate) and rate > 0.0


def _older(a: datetime | None, b: datetime | None) -> datetime | None:
    known = [x for x in (a, b) if x is not None]
    return min(known) if known else None


_STRENGTH = [
    DataClass.LIVE,
    DataClass.DELAYED,
    DataClass.END_OF_DAY,
    DataClass.HISTORICAL_FILE,
    DataClass.SIMULATED,
]


def _weaker(a: DataClass, b: DataClass) -> DataClass:
    """A derived rate is only as good as its weakest input."""
    return max(a, b, key=_STRENGTH.index)


def static_converter(rates: dict[tuple[str, str], float], source: str = "static") -> CurrencyConverter:
    """Converter over a fixed table. For tests and offline calculations."""

    def lookup(base: str, quote: str) -> FxRate | None:
        value = rates.get((base, quote))
        return None if value is None else FxRate(base, quote, value, None, source, DataClass.HISTORICAL_FILE)

    return CurrencyConverter(lookup)
