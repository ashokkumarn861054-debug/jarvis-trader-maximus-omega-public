"""Risk of a whole portfolio: exposure, concentration, likely and extreme losses, stress, and time to exit.

Losses are positive numbers. Money is in the account's currency.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.markets.calendars import TradingCalendar
from services.quantitative.montecarlo import SCENARIOS
from services.quantitative.statistics import principal_components
from services.quantitative.tails import (
    cornish_fisher_var,
    expected_shortfall,
    fit_extremes,
    historical_var,
    normal_shortfall,
    normal_var,
)
from services.quantitative.volatility import ewma_variance


@dataclass(frozen=True)
class Holding:
    """One open position. ``value`` is negative for a short position."""

    symbol: str
    value: float
    market: str
    currency: str
    issuer: str
    sector: str | None = None
    quantity: float = 0.0


def _check(holdings: Sequence[Holding], equity: float) -> None:
    if not holdings:
        raise InsufficientDataError("There are no open positions.")
    if not (math.isfinite(equity) and equity > 0):
        raise InvalidRequestError("The account value must be positive.")


def exposure(holdings: Sequence[Holding], equity: float) -> dict[str, Any]:
    """Money at work in total and by market, currency, and sector, as shares of the account."""
    _check(holdings, equity)

    def shares(key: str) -> dict[str, float]:
        totals: dict[str, float] = defaultdict(float)
        for holding in holdings:
            totals[str(getattr(holding, key) or "unknown")] += abs(holding.value)
        return {k: round(v / equity, 4) for k, v in sorted(totals.items(), key=lambda i: -i[1])}

    long = sum(h.value for h in holdings if h.value > 0)
    short = -sum(h.value for h in holdings if h.value < 0)
    return {
        "positions": len(holdings),
        "long": round(long, 2),
        "short": round(short, 2),
        "gross_share": round((long + short) / equity, 4),
        "net_share": round((long - short) / equity, 4),
        "by_market": shares("market"),
        "by_currency": shares("currency"),
        "by_sector": shares("sector"),
    }


def concentration(holdings: Sequence[Holding], equity: float) -> dict[str, Any]:
    """How much depends on few names. The same company on two exchanges counts once."""
    _check(holdings, equity)
    totals: dict[str, float] = defaultdict(float)
    for holding in holdings:
        totals[holding.issuer] += abs(holding.value)
    gross = sum(totals.values())
    ordered = sorted(totals.items(), key=lambda i: -i[1])
    index = sum((v / gross) ** 2 for v in totals.values())
    return {
        "names": len(totals),
        "largest": {"name": ordered[0][0], "share_of_account": round(ordered[0][1] / equity, 4)},
        "largest_three_share_of_positions": round(sum(v for _, v in ordered[:3]) / gross, 4),
        "herfindahl_index": round(index, 4),
        "effective_names": round(1.0 / index, 2),
    }


def align_returns(returns: Mapping[str, FloatArray], names: Sequence[str], minimum: int = 60) -> np.ndarray:
    """The newest returns that all names share, one column each. The caller supplies series that end on the same day."""
    missing = [n for n in names if n not in returns]
    if missing:
        raise InsufficientDataError(f"No price history for {', '.join(missing)}.")
    count = min(len(returns[n]) for n in names)
    if count < minimum:
        raise InsufficientDataError(f"At least {minimum} shared days are needed; {count} are available.")
    return np.column_stack([returns[n][-count:] for n in names])


def portfolio_returns(holdings: Sequence[Holding], equity: float, returns: Mapping[str, FloatArray]) -> FloatArray:
    """What today's positions would have done on each past day, as a share of the account."""
    _check(holdings, equity)
    weights: dict[str, float] = defaultdict(float)
    for holding in holdings:
        weights[holding.symbol] += holding.value / equity
    names = list(weights)
    # Log returns are turned into simple ones, because positions add up in simple returns.
    simple = np.expm1(align_returns(returns, names))
    return np.asarray(simple @ np.array([weights[n] for n in names]), dtype=np.float64)


def value_at_risk(
    holdings: Sequence[Holding],
    equity: float,
    returns: Mapping[str, FloatArray],
    *,
    confidence: float = 0.95,
    days: int = 1,
) -> dict[str, Any]:
    """One loss estimate by several methods. Where they disagree widely, the largest is the safer guide."""
    if not 1 <= days <= 20:
        raise InvalidRequestError("The horizon must be 1 to 20 days.")
    daily = portfolio_returns(holdings, equity, returns)
    scale = math.sqrt(days)
    recent = math.sqrt(float(ewma_variance(daily)[-1]))
    methods = {
        "historical": historical_var(daily, confidence),
        "normal": normal_var(daily, confidence),
        "recent_volatility": normal_var(daily, confidence, volatility=recent),
        "skew_adjusted": cornish_fisher_var(daily, confidence),
    }
    tail: dict[str, Any] | None = None
    if len(daily) >= 250:
        fit = fit_extremes(daily)
        tail = {"var_99": round(fit.var(0.99) * equity, 2), "shape": round(fit.shape, 4)}
    return {
        "confidence": confidence,
        "days": days,
        "observations": len(daily),
        "value_at_risk": {k: round(max(0.0, v) * scale * equity, 2) for k, v in methods.items()},
        "expected_shortfall": {
            "historical": round(max(0.0, expected_shortfall(daily, confidence)) * scale * equity, 2),
            "normal": round(max(0.0, normal_shortfall(daily, confidence)) * scale * equity, 2),
        },
        "share_of_account": round(max(0.0, max(methods.values())) * scale, 5),
        "extreme_value_estimate": tail,
        "assumptions": [
            "Today's positions are held through the past days in the sample.",
            *(["Losses over several days grow with the square root of time."] if days > 1 else []),
        ],
    }


def correlation_risk(holdings: Sequence[Holding], returns: Mapping[str, FloatArray]) -> dict[str, Any]:
    """Whether several positions are really one bet."""
    names = sorted({h.symbol for h in holdings})
    if len(names) < 2:
        raise InsufficientDataError("Correlation needs at least two different positions.")
    matrix = align_returns(returns, names)
    table = np.corrcoef(matrix, rowvar=False)
    pairs = [
        {"first": names[i], "second": names[j], "correlation": round(float(table[i, j]), 3)}
        for i in range(len(names))
        for j in range(i + 1, len(names))
    ]
    pairs.sort(key=lambda p: -abs(float(str(p["correlation"]))))
    parts = principal_components(matrix, names)
    worst = matrix.mean(axis=1) <= np.quantile(matrix.mean(axis=1), 0.10)
    stressed = np.corrcoef(matrix[worst], rowvar=False) if int(np.sum(worst)) >= 20 else None
    upper = np.triu_indices(len(names), 1)
    return {
        "average_correlation": round(float(np.mean(table[upper])), 3),
        "average_correlation_on_bad_days": round(float(np.mean(stressed[upper])), 3) if stressed is not None else None,
        "share_of_movement_from_one_factor": round(float(parts["explained"][0]), 3),
        "highest_pairs": pairs[:5],
        "observations": len(matrix),
    }


def stress(
    holdings: Sequence[Holding], equity: float, *, loss_limit: float = 0.10, extra: Mapping[str, float] | None = None
) -> dict[str, Any]:
    """Profit or loss if whole markets moved at once. ``extra`` adds one scenario with your own moves by market."""
    _check(holdings, equity)
    scenarios = [(s.name, s.description, s.shocks) for s in SCENARIOS]
    if extra:
        if any(not math.isfinite(v) or v <= -1.0 for v in extra.values()):
            raise InvalidRequestError("A shock must be a number above -100%.")
        scenarios.append(("your_scenario", "The moves you entered.", dict(extra)))
    rows = []
    for name, description, shocks in scenarios:
        result = sum(h.value * shocks.get(h.market, 0.0) for h in holdings)
        rows.append(
            {
                "scenario": name,
                "description": description,
                "profit": round(result, 2),
                "share_of_account": round(result / equity, 4),
                "within_limit": result / equity > -loss_limit,
            }
        )
    worst = min(rows, key=lambda r: float(str(r["profit"])))
    return {
        "scenarios": rows,
        "worst": worst["scenario"],
        "worst_loss_share": round(max(0.0, -float(str(worst["share_of_account"]))), 4),
        "note": "Round-number moves for comparison, not a forecast. Real crises also bring gaps and missing buyers.",
    }


def exit_time(
    holdings: Sequence[Holding], daily_volume: Mapping[str, float], *, participation: float = 0.10
) -> dict[str, Any]:
    """Days needed to sell everything while being only a small part of the market's volume."""
    if not 0 < participation <= 1:
        raise InvalidRequestError("The share of volume must be between 0% and 100%.")
    rows, unknown = [], []
    for holding in holdings:
        volume = daily_volume.get(holding.symbol)
        if not volume or volume <= 0:
            unknown.append(holding.symbol)
            continue
        rows.append({"symbol": holding.symbol, "days": round(abs(holding.quantity) / (volume * participation), 3)})
    slowest = max((float(str(r["days"])) for r in rows), default=None)
    return {"participation": participation, "positions": rows, "slowest_days": slowest, "volume_unknown": unknown}


# One position ---------------------------------------------------------------------------------------------


def position_stress(
    series: CandleSeries, calendar: TradingCalendar, position_value: float, equity: float, *, loss_limit: float = 0.10
) -> dict[str, Any]:
    """Losses of a single position in sudden moves, measured in days, whatever the size of the bars.

    ``position_value`` is negative for a short position.
    """
    series.require(40, "A stress test")
    if not (math.isfinite(position_value) and position_value != 0 and math.isfinite(equity) and equity > 0):
        raise InvalidRequestError("Give a position value other than zero and a positive account value.")
    returns = np.diff(np.log(series.closes))
    bars_per_day = calendar.periods_per_year(series.timeframe) / calendar.periods_per_year("D1")
    daily = float(np.std(returns, ddof=1)) * math.sqrt(bars_per_day)
    side = 1.0 if position_value > 0 else -1.0
    worst_bar = float(-np.min(side * np.expm1(returns)))
    span = max(1, round(5 * bars_per_day))
    weekly = side * np.expm1(np.convolve(returns, np.ones(span), mode="valid")) if len(returns) >= span else None
    moves = [
        ("three_sigma_day", "A day three times as large as usual", 3.0 * daily),
        ("five_sigma_day", "A day five times as large as usual", 5.0 * daily),
        (
            "volatility_doubles_for_a_week",
            "Five days in a row against you at twice the usual size",
            2.0 * daily * math.sqrt(5),
        ),
        ("worst_bar_in_history", "The worst single bar in the data used", worst_bar),
    ]
    if weekly is not None:
        moves.append(("worst_week_in_history", "The worst five trading days in the data used", float(-np.min(weekly))))
    rows = []
    for name, description, move in moves:
        loss = abs(position_value) * min(max(move, 0.0), 1.0 if side > 0 else math.inf)
        rows.append(
            {
                "scenario_name": name,
                "shock_description": description,
                "adverse_move_pct": round(100.0 * move, 3),
                "estimated_loss": round(loss, 2),
                "estimated_drawdown_pct": round(100.0 * loss / equity, 3),
                "within_limit": loss / equity < loss_limit,
            }
        )
    return {
        "instrument": series.symbol,
        "position_value": round(position_value, 2),
        "account_equity": equity,
        "daily_volatility_pct": round(100.0 * daily, 4),
        "scenarios": rows,
        "worst_case_drawdown_pct": max(float(str(r["estimated_drawdown_pct"])) for r in rows),
        "data": series.provenance(),
        "note": "A gap or a market without buyers can cost more than any of these.",
    }
