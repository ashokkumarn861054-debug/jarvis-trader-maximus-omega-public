"""Research-grade quantitative analytics: Monte Carlo simulation, Bootstrap CIs, and Portfolio Optimization."""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field
from scipy.optimize import minimize

from core.contracts.schemas import OHLCVCandle
from core.exceptions import InsufficientDataError


class MonteCarloReport(BaseModel):
    simulations: int
    initial_capital: float
    p05_final_equity: float
    p50_final_equity: float
    p95_final_equity: float
    var_95_pct: float
    cvar_95_pct: float
    prob_drawdown_gt_15pct: float
    bootstrap_expectancy_ci_95: tuple[float, float]
    seed: int


class PortfolioOptimizationReport(BaseModel):
    instruments: list[str]
    min_variance_weights: dict[str, float]
    inverse_volatility_weights: dict[str, float]
    expected_annual_volatility_min_var: float
    correlation_matrix: dict[str, dict[str, float]]
    assumptions: list[str] = Field(default_factory=list)


def run_monte_carlo_and_bootstrap(
    trade_returns_pct: list[float],
    initial_capital: float = 10000.0,
    simulations: int = 1000,
    seed: int = 42,
) -> MonteCarloReport:
    """Run deterministic seeded Monte Carlo resampling & non-parametric bootstrap 95% CI."""
    if len(trade_returns_pct) < 5:
        raise InsufficientDataError("At least 5 historical trade returns are required for Monte Carlo.")

    rng = np.random.default_rng(seed)
    arr = np.array(trade_returns_pct, dtype=float)
    n_trades = len(arr)

    # Vectorized Monte Carlo sampling (simulations x n_trades)
    sampled = rng.choice(arr, size=(simulations, n_trades), replace=True)
    growth = np.cumprod(1.0 + sampled, axis=1)
    equity_paths = initial_capital * growth
    final_equities = equity_paths[:, -1]

    # Peak-to-trough max drawdown per simulated path
    running_max = np.maximum.accumulate(
        np.concatenate([np.full((simulations, 1), initial_capital), equity_paths], axis=1), axis=1
    )[:, 1:]
    drawdowns = (running_max - equity_paths) / np.maximum(running_max, 1e-9)
    max_dds = np.max(drawdowns, axis=1)

    total_returns = (final_equities - initial_capital) / initial_capital
    var_95 = float(np.percentile(total_returns, 5))
    tail = total_returns[total_returns <= var_95]
    cvar_95 = float(np.mean(tail)) if len(tail) > 0 else var_95

    # Bootstrap 95% CI for mean per-trade return (expectancy)
    boot_means = np.mean(sampled, axis=1)
    ci_low, ci_high = np.percentile(boot_means, [2.5, 97.5])

    return MonteCarloReport(
        simulations=simulations,
        initial_capital=initial_capital,
        p05_final_equity=round(float(np.percentile(final_equities, 5)), 2),
        p50_final_equity=round(float(np.percentile(final_equities, 50)), 2),
        p95_final_equity=round(float(np.percentile(final_equities, 95)), 2),
        var_95_pct=round(var_95 * 100.0, 2),
        cvar_95_pct=round(cvar_95 * 100.0, 2),
        prob_drawdown_gt_15pct=round(float(np.mean(max_dds > 0.15)), 4),
        bootstrap_expectancy_ci_95=(round(float(ci_low * 100.0), 4), round(float(ci_high * 100.0), 4)),
        seed=seed,
    )


def optimize_forex_portfolio(
    series_by_instrument: dict[str, list[OHLCVCandle]],
) -> PortfolioOptimizationReport:
    """Compute long-only Minimum-Variance (SLSQP) and Inverse-Volatility weights."""
    symbols = sorted(series_by_instrument.keys())
    if len(symbols) < 2:
        raise InsufficientDataError("At least 2 instruments are required for portfolio optimization.")

    min_len = min(len(series_by_instrument[s]) for s in symbols)
    if min_len < 30:
        raise InsufficientDataError("Each instrument requires at least 30 candles.")

    returns_mat = np.column_stack(
        [np.diff(np.log([c.close for c in series_by_instrument[s][-min_len:]])) for s in symbols]
    )
    cov = np.cov(returns_mat, rowvar=False) * 252.0
    vols = np.sqrt(np.maximum(np.diag(cov), 1e-12))

    # Inverse-volatility weights
    inv_v = 1.0 / vols
    iv_w = inv_v / np.sum(inv_v)

    # Long-only minimum-variance optimization via SciPy SLSQP
    n = len(symbols)
    init_w = np.full(n, 1.0 / n)

    def port_var(w: np.ndarray) -> float:
        return float(w @ cov @ w)

    res = minimize(
        port_var,
        init_w,
        method="SLSQP",
        bounds=[(0.0, 1.0)] * n,
        constraints=[{"type": "eq", "fun": lambda w: float(np.sum(w) - 1.0)}],
    )
    mv_w = res.x if res.success else iv_w
    mv_w = np.maximum(mv_w, 0.0)
    mv_w = mv_w / np.sum(mv_w)
    ann_vol = float(np.sqrt(max(float(mv_w @ cov @ mv_w), 0.0)))

    corr = np.corrcoef(returns_mat, rowvar=False)
    corr_dict = {s1: {s2: round(float(corr[i, j]), 4) for j, s2 in enumerate(symbols)} for i, s1 in enumerate(symbols)}

    return PortfolioOptimizationReport(
        instruments=symbols,
        min_variance_weights={s: round(float(mv_w[i]), 4) for i, s in enumerate(symbols)},
        inverse_volatility_weights={s: round(float(iv_w[i]), 4) for i, s in enumerate(symbols)},
        expected_annual_volatility_min_var=round(ann_vol, 4),
        correlation_matrix=corr_dict,
        assumptions=[
            "Long-only simplex weights (sum=1, w_i >= 0); no leverage applied.",
            "Covariance estimated from historical/fixture log returns annualized by 252 periods.",
        ],
    )
