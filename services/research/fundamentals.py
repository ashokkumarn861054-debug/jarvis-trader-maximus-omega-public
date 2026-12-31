"""Currency fundamentals from figures you enter: interest rates, inflation, and growth compared between two countries.

There is no free official feed for these figures in this project, so nothing is filled in. Every number comes from the
caller, together with where it was read and for which date.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from core.exceptions import InvalidRequestError
from services.markets.instruments import Instrument


class CurrencyMacroSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    currency: str = Field(min_length=3, max_length=3)
    policy_rate_pct: float = Field(ge=-5.0, le=100.0)
    cpi_yoy_pct: float = Field(ge=-20.0, le=1000.0)
    gdp_yoy_pct: float = Field(ge=-50.0, le=50.0)
    source: str = Field(default="", max_length=200)
    as_of: date | None = None


def evaluate_fx_fundamentals(
    instrument: Instrument, base: CurrencyMacroSnapshot, quote: CurrencyMacroSnapshot, *, today: date | None = None
) -> dict[str, Any]:
    """Nominal and real rate differences, growth, and the yearly interest a long position earns or pays."""
    if instrument.base_currency is None or instrument.pip_size is None:
        raise InvalidRequestError(f"{instrument.symbol} is not a currency pair.")
    for given, wanted, name in (
        (base, instrument.base_currency, "first"),
        (quote, instrument.quote_currency, "second"),
    ):
        if given.currency.upper() != wanted:
            raise InvalidRequestError(
                f"The {name} set of figures is for {given.currency.upper()}, but {instrument.symbol} needs {wanted}."
            )
    nominal = base.policy_rate_pct - quote.policy_rate_pct
    # Exact Fisher relation. Subtracting inflation is close only while both numbers are small.
    real = [((1 + m.policy_rate_pct / 100) / (1 + m.cpi_yoy_pct / 100) - 1) * 100 for m in (base, quote)]
    growth = base.gdp_yoy_pct - quote.gdp_yoy_pct
    score = max(-1.0, min(1.0, (real[0] - real[1]) / 4.0 * 0.65 + growth / 4.0 * 0.35))
    warnings = []
    for figures in (base, quote):
        if not figures.source:
            warnings.append(f"No source was given for the {figures.currency.upper()} figures.")
        if figures.as_of is not None and today is not None and (today - figures.as_of).days > 120:
            warnings.append(f"The {figures.currency.upper()} figures are more than four months old.")
    return {
        "instrument": instrument.symbol,
        "base_currency": instrument.base_currency,
        "quote_currency": instrument.quote_currency,
        "rate_differential_bps": round(nominal * 100.0, 1),
        "real_rate_differential_bps": round((real[0] - real[1]) * 100.0, 1),
        "growth_differential_pct": round(growth, 2),
        # Covered interest parity: the pair's one-year forward sits this far from today's price.
        "one_year_forward_premium_pct": round(
            ((1 + quote.policy_rate_pct / 100) / (1 + base.policy_rate_pct / 100) - 1) * 100, 3
        ),
        "carry_bias": "bullish_base" if score >= 0.15 else "bearish_base" if score <= -0.15 else "neutral",
        "fundamental_score": round(score, 3),
        "provenance": "caller_supplied",
        "sources": {base.currency.upper(): base.source or None, quote.currency.upper(): quote.source or None},
        "warnings": warnings,
        "caveat": "The score is a fixed formula, not a tested forecast. High-interest currencies often fall sharply "
        "when investors become cautious.",
    }
