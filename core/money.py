"""Money rounding, and numbers as text.

Paper-account amounts are stored as floats rounded to the currency's minor unit. Rounding goes through
:class:`decimal.Decimal` so that repeated additions reconcile to the cent.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from decimal import ROUND_HALF_EVEN, Decimal

_ZERO_DECIMAL_CURRENCIES = frozenset({"JPY", "KRW", "VND", "CLP", "ISK"})


def minor_unit_exponent(currency: str) -> int:
    return 0 if currency.upper() in _ZERO_DECIMAL_CURRENCIES else 2


def round_money(amount: float, currency: str = "USD") -> float:
    """Round to the currency's minor unit with banker's rounding. Rejects NaN and infinity."""
    if not math.isfinite(amount):
        raise ValueError("Money amounts must be finite.")
    quantum = Decimal(1).scaleb(-minor_unit_exponent(currency))
    return float(Decimal(repr(float(amount))).quantize(quantum, rounding=ROUND_HALF_EVEN))


def sum_money(amounts: Iterable[float], currency: str = "USD") -> float:
    """Exact sum of already-rounded amounts."""
    total = sum((Decimal(repr(round_money(a, currency))) for a in amounts), Decimal(0))
    return float(total)


def money_equal(a: float, b: float, currency: str = "USD") -> bool:
    return round_money(a, currency) == round_money(b, currency)


def plain(value: float) -> str:
    """A price or quantity as people write it: every digit that counts, without an exponent or trailing zeros.

    ``:g`` keeps six digits only. It would print 123456.75 as 123457, 0.00001 as 1e-05, and 5333937 as 5.33394e+06.
    """
    text = format(Decimal(f"{value + 0.0:.12g}"), ",f")
    return text.rstrip("0").rstrip(".") if "." in text else text
