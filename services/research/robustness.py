"""Strategy robustness: parameter sensitivity, IS/OOS overfitting detection, and risk-of-ruin estimation."""

from __future__ import annotations

import math

from pydantic import BaseModel

from core.contracts.schemas import BacktestRequest, OHLCVCandle
from services.research.backtester import run_backtest


class RobustnessReport(BaseModel):
    instrument: str
    strategy: str
    in_sample_sharpe: float
    out_of_sample_sharpe: float
    overfitting_degradation_ratio: float
    overfitting_flag: bool
    analytical_risk_of_ruin_pct: float
    sensitivity_grid: list[dict[str, float]]


def estimate_risk_of_ruin(win_rate: float, avg_win_loss_ratio: float, risk_per_trade_pct: float = 0.01) -> float:
    """Conservative analytical Risk-of-Ruin estimate (percentage in [0, 100])."""
    p = max(0.0, min(1.0, win_rate))
    q = 1.0 - p
    b = max(0.01, avg_win_loss_ratio)
    edge = p * b - q
    if edge <= 0.0:
        return 100.0
    units = max(1.0, 0.25 / max(risk_per_trade_pct, 0.001))  # 25% drawdown ruin threshold
    ratio = max(0.0, min(1.0, (1.0 - edge / b) / (1.0 + edge / b)))
    return round(min(100.0, max(0.0, (ratio**units) * 100.0)), 4)


def evaluate_strategy_robustness(
    request: BacktestRequest,
    candles: list[OHLCVCandle],
) -> RobustnessReport:
    """Evaluate parameter sensitivity across spread/risk perturbations and detect IS/OOS overfitting."""
    base = run_backtest(request, candles)
    is_sharpe = base.in_sample.sharpe_ratio
    oos_sharpe = base.out_of_sample.sharpe_ratio

    if is_sharpe > 0.25:
        degradation = round(max(0.0, (is_sharpe - oos_sharpe) / abs(is_sharpe)), 3)
    else:
        degradation = 0.0
    overfitting = bool(is_sharpe > 0.5 and oos_sharpe < is_sharpe * 0.4)

    grid: list[dict[str, float]] = []
    for spread in (0.8, 1.2, 2.0):
        for risk_pct in (0.005, 0.01, 0.02):
            sub_req = request.model_copy(update={"spread_pips": spread, "risk_per_trade_pct": risk_pct})
            sub_res = run_backtest(sub_req, candles)
            grid.append(
                {
                    "spread_pips": spread,
                    "risk_per_trade_pct": risk_pct,
                    "oos_return_pct": sub_res.out_of_sample.return_pct,
                    "oos_max_dd_pct": sub_res.out_of_sample.max_drawdown_pct,
                    "oos_sharpe": sub_res.out_of_sample.sharpe_ratio,
                }
            )

    pf = base.out_of_sample.profit_factor
    ror = estimate_risk_of_ruin(
        win_rate=base.out_of_sample.win_rate,
        avg_win_loss_ratio=pf if math.isfinite(pf) and pf > 0 else 1.0,
        risk_per_trade_pct=request.risk_per_trade_pct,
    )

    return RobustnessReport(
        instrument=request.instrument.upper(),
        strategy=request.strategy,
        in_sample_sharpe=is_sharpe,
        out_of_sample_sharpe=oos_sharpe,
        overfitting_degradation_ratio=degradation,
        overfitting_flag=overfitting,
        analytical_risk_of_ruin_pct=ror,
        sensitivity_grid=grid,
    )
