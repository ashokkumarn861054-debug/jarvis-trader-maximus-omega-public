"""Deterministic FX Fundamental Analysis: rate differentials, carry, inflation & growth spreads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from core.exceptions import InsufficientDataError


class CurrencyMacroSnapshot(BaseModel):
    currency: str = Field(min_length=3, max_length=3)
    policy_rate_pct: float
    cpi_yoy_pct: float
    gdp_yoy_pct: float
    provenance: Literal["caller_supplied", "demo_fixture"] = "caller_supplied"


class FundamentalAnalysisReport(BaseModel):
    instrument: str
    base_currency: str
    quote_currency: str
    rate_differential_bps: float
    real_rate_differential_bps: float
    growth_differential_pct: float
    carry_bias: Literal["bullish_base", "bearish_base", "neutral"]
    fundamental_score: float = Field(ge=-1.0, le=1.0)
    provenance: str
    caveat: str = (
        "Macro differentials reflect supplied or fixture inputs, not live central-bank feeds; "
        "fundamental bias does not guarantee price direction."
    )


def evaluate_fx_fundamentals(
    instrument: str,
    base_macro: CurrencyMacroSnapshot,
    quote_macro: CurrencyMacroSnapshot,
) -> FundamentalAnalysisReport:
    """Compute deterministic nominal/real interest-rate carry and growth differentials."""
    sym = instrument.upper().replace("/", "")
    if len(sym) != 6:
        raise InsufficientDataError(f"FX fundamental evaluation requires a 6-character pair, got '{sym}'.")

    nom_diff_bps = round((base_macro.policy_rate_pct - quote_macro.policy_rate_pct) * 100.0, 1)
    base_real = base_macro.policy_rate_pct - base_macro.cpi_yoy_pct
    quote_real = quote_macro.policy_rate_pct - quote_macro.cpi_yoy_pct
    real_diff_bps = round((base_real - quote_real) * 100.0, 1)
    gdp_diff = round(base_macro.gdp_yoy_pct - quote_macro.gdp_yoy_pct, 2)

    # Normalized composite score in [-1, 1]
    raw_score = (real_diff_bps / 400.0) * 0.65 + (gdp_diff / 4.0) * 0.35
    score = round(max(-1.0, min(1.0, raw_score)), 3)

    if score >= 0.15:
        bias: Literal["bullish_base", "bearish_base", "neutral"] = "bullish_base"
    elif score <= -0.15:
        bias = "bearish_base"
    else:
        bias = "neutral"

    prov = (
        "caller_supplied"
        if base_macro.provenance == "caller_supplied" and quote_macro.provenance == "caller_supplied"
        else "mixed_or_demo_fixture"
    )
    return FundamentalAnalysisReport(
        instrument=sym,
        base_currency=base_macro.currency.upper(),
        quote_currency=quote_macro.currency.upper(),
        rate_differential_bps=nom_diff_bps,
        real_rate_differential_bps=real_diff_bps,
        growth_differential_pct=gdp_diff,
        carry_bias=bias,
        fundamental_score=score,
        provenance=prov,
    )
