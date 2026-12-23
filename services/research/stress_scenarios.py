"""Portfolio Stress-Testing & Shock Scenario Engine (Flash Crash, Vol Spike, Spread Widening)."""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field

from core.contracts.schemas import OHLCVCandle
from core.exceptions import InsufficientDataError


class ScenarioImpact(BaseModel):
    scenario_name: str
    shock_description: str
    estimated_pnl_usd: float
    estimated_drawdown_pct: float
    survives_10pct_limit: bool


class PortfolioStressReport(BaseModel):
    instrument: str
    position_lots: float
    account_equity: float
    baseline_daily_vol_pct: float
    scenarios: list[ScenarioImpact] = Field(default_factory=list)
    worst_case_drawdown_pct: float
    disclaimer: str = (
        "Parametric shock scenarios estimate hypothetical loss under extreme tail moves; "
        "actual gap/slippage losses in live markets can exceed modeled assumptions."
    )


def run_portfolio_stress_scenarios(
    instrument: str,
    candles: list[OHLCVCandle],
    *,
    position_lots: float = 0.25,
    account_equity: float = 10000.0,
) -> PortfolioStressReport:
    """Evaluate open exposure against 4 deterministic historical-style tail stress scenarios."""
    if len(candles) < 30:
        raise InsufficientDataError("At least 30 candles are required for stress scenario calibration.")
    if position_lots <= 0.0 or account_equity <= 0.0:
        raise InsufficientDataError("position_lots and account_equity must be positive.")

    closes = np.array([c.close for c in candles], dtype=float)
    rets = np.diff(np.log(closes))
    bar_vol = float(np.std(rets, ddof=1))
    notional_usd = position_lots * 100_000.0

    specs: list[tuple[str, str, float]] = [
        ("flash_crash_3sigma", "Instantaneous 3-sigma adverse price shock", 3.0 * bar_vol),
        ("tail_event_5sigma", "Extreme 5-sigma macro surprise shock", 5.0 * bar_vol),
        ("volatility_spike_2_5x", "Sustained 2.5x volatility regime expansion", 2.5 * bar_vol * 1.5),
        ("liquidity_spread_gap", "4x spread widening + 15-pip liquidity gap", 0.0015 + bar_vol),
    ]

    impacts: list[ScenarioImpact] = []
    worst_dd = 0.0
    for name, desc, adverse_move in specs:
        loss = round(-notional_usd * adverse_move, 2)
        dd_pct = round(min(100.0, abs(loss) / account_equity * 100.0), 2)
        worst_dd = max(worst_dd, dd_pct)
        impacts.append(
            ScenarioImpact(
                scenario_name=name,
                shock_description=desc,
                estimated_pnl_usd=loss,
                estimated_drawdown_pct=dd_pct,
                survives_10pct_limit=dd_pct < 10.0,
            )
        )

    return PortfolioStressReport(
        instrument=instrument.upper(),
        position_lots=position_lots,
        account_equity=account_equity,
        baseline_daily_vol_pct=round(bar_vol * 100.0, 4),
        scenarios=impacts,
        worst_case_drawdown_pct=round(worst_dd, 2),
    )
