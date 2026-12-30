"""Market regimes: rules that name the current conditions, and a hidden Markov model that finds them from data."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view
from scipy.special import logsumexp

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InsufficientDataError
from services.quantitative.arrays import log_returns, rolling_mean
from services.quantitative.indicators import adx, atr, efficiency_ratio, sma


class Regime(StrEnum):
    TRENDING = "trending"
    RANGING = "ranging"
    HIGH_VOLATILITY = "high_volatility"
    LOW_VOLATILITY = "low_volatility"
    RISK_ON = "risk_on"
    RISK_OFF = "risk_off"
    LIQUIDITY_STRESSED = "liquidity_stressed"
    UNCLASSIFIED = "unclassified"


@dataclass(frozen=True)
class RegimeReading:
    """The main regime, everything else that applies, and the numbers behind them."""

    primary: Regime
    active: tuple[Regime, ...]
    direction: int
    evidence: dict[str, float | None]
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "primary": self.primary.value,
            "active": [r.value for r in self.active],
            "direction": self.direction,
            "evidence": self.evidence,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class RegimeRules:
    """Thresholds. They are conventions, not fitted values, and can be changed by the caller."""

    trend_adx: float = 25.0
    range_adx: float = 20.0
    trend_efficiency: float = 0.35
    range_efficiency: float = 0.20
    high_volatility: float = 0.85
    low_volatility: float = 0.15
    stressed_spread_ratio: float = 3.0
    stressed_volume_ratio: float = 0.35


def classify_regime(
    series: CandleSeries,
    *,
    rules: RegimeRules | None = None,
    risk_assets: Mapping[str, FloatArray] | None = None,
    safe_assets: Mapping[str, FloatArray] | None = None,
    spread_ratio: float | None = None,
) -> RegimeReading:
    """Name the current conditions from closed bars.

    Risk-on and risk-off need the returns of other markets and are left out when those are not supplied. The same goes
    for spread stress, which needs a live spread compared with its usual size.
    """
    series.require(80, "Regime classification")
    limits = rules or RegimeRules()
    highs, lows, closes = series.highs, series.lows, series.closes
    strength = adx(highs, lows, closes)
    trend = float(strength.adx[-1])
    efficiency = float(efficiency_ratio(closes, 20)[-1])
    average = sma(closes, 50)
    direction = int(np.sign(closes[-1] - average[-1])) if np.isfinite(average[-1]) else 0
    ranges = atr(highs, lows, closes) / closes
    known = ranges[np.isfinite(ranges)][-250:]
    percentile = float(np.mean(known <= known[-1]))
    active: list[Regime] = []
    reasons: list[str] = []
    evidence: dict[str, float | None] = {
        "adx": round(trend, 2),
        "efficiency": round(efficiency, 3),
        "volatility_percentile": round(percentile, 3),
        "spread_ratio": spread_ratio,
    }

    volume_ratio = None
    if series.has_volume and np.any(series.volumes > 0):
        usual = float(np.median(series.volumes[-60:]))
        volume_ratio = float(np.mean(series.volumes[-5:])) / usual if usual > 0 else None
        evidence["volume_ratio"] = round(volume_ratio, 3) if volume_ratio is not None else None
    if spread_ratio is not None and spread_ratio >= limits.stressed_spread_ratio:
        active.append(Regime.LIQUIDITY_STRESSED)
        reasons.append(f"The spread is {spread_ratio:.1f} times its usual size.")
    elif volume_ratio is not None and volume_ratio <= limits.stressed_volume_ratio and percentile > 0.6:
        active.append(Regime.LIQUIDITY_STRESSED)
        reasons.append(f"Volume is {volume_ratio:.0%} of normal while ranges are wide.")

    if percentile >= limits.high_volatility:
        active.append(Regime.HIGH_VOLATILITY)
        reasons.append(f"Ranges are wider than {percentile:.0%} of recent bars.")
    elif percentile <= limits.low_volatility:
        active.append(Regime.LOW_VOLATILITY)
        reasons.append(f"Ranges are narrower than {1 - percentile:.0%} of recent bars.")

    if trend >= limits.trend_adx and efficiency >= limits.trend_efficiency:
        active.append(Regime.TRENDING)
        reasons.append(f"ADX is {trend:.0f} and {efficiency:.0%} of the movement went one way.")
    elif trend <= limits.range_adx and efficiency <= limits.range_efficiency:
        active.append(Regime.RANGING)
        reasons.append(f"ADX is only {trend:.0f} and price keeps returning on itself.")

    appetite = risk_appetite(risk_assets or {}, safe_assets or {})
    evidence["risk_appetite"] = appetite
    if appetite is not None and abs(appetite) >= 1.0:
        active.append(Regime.RISK_ON if appetite > 0 else Regime.RISK_OFF)
        reasons.append(
            "Risky markets are beating safe ones." if appetite > 0 else "Safe markets are beating risky ones."
        )
    order = (*_PRIORITY, Regime.RISK_OFF, Regime.RISK_ON)
    primary = next((r for r in order if r in active), Regime.UNCLASSIFIED)
    if primary is Regime.UNCLASSIFIED:
        reasons.append("No condition is clear enough to name.")
    return RegimeReading(primary, tuple(active), direction, evidence, tuple(reasons))


#: The order in which regimes name the market when several apply.
_PRIORITY = (Regime.LIQUIDITY_STRESSED, Regime.TRENDING, Regime.RANGING, Regime.HIGH_VOLATILITY, Regime.LOW_VOLATILITY)


def regime_history(series: CandleSeries, *, rules: RegimeRules | None = None) -> np.ndarray:
    """The main regime after every bar, using only the bars up to it. Same rules as :func:`classify_regime`.

    Risk appetite and spread stress need other data and are left out.
    """
    count = len(series)
    limits = rules or RegimeRules()
    labels = np.full(count, Regime.UNCLASSIFIED.value, dtype=object)
    if count < 80:
        return labels
    highs, lows, closes, volumes = series.highs, series.lows, series.closes, series.volumes
    trend = adx(highs, lows, closes).adx
    efficiency = efficiency_ratio(closes, 20)
    ranges = atr(highs, lows, closes) / closes
    padded = sliding_window_view(np.concatenate([np.full(249, np.nan), ranges]), 250)
    known = np.sum(np.isfinite(padded), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        percentile = np.sum(padded <= ranges[:, None], axis=1) / known
        stressed = np.zeros(count, dtype=bool)
        if series.has_volume:
            usual = np.array([np.median(volumes[max(0, i - 59) : i + 1]) for i in range(count)])
            ratio = rolling_mean(volumes, 5) / np.where(usual > 0, usual, np.nan)
            stressed = (ratio <= limits.stressed_volume_ratio) & (percentile > 0.6)
        applies = {
            Regime.LIQUIDITY_STRESSED: stressed,
            Regime.TRENDING: (trend >= limits.trend_adx) & (efficiency >= limits.trend_efficiency),
            Regime.RANGING: (trend <= limits.range_adx) & (efficiency <= limits.range_efficiency),
            Regime.HIGH_VOLATILITY: percentile >= limits.high_volatility,
            Regime.LOW_VOLATILITY: percentile <= limits.low_volatility,
        }
    for regime in reversed(_PRIORITY):
        labels[applies[regime]] = regime.value
    labels[:79] = Regime.UNCLASSIFIED.value
    return labels


def risk_appetite(
    risk_assets: Mapping[str, FloatArray], safe_assets: Mapping[str, FloatArray], window: int = 20
) -> float | None:
    """Recent return of risky markets minus safe ones, each measured in its own volatility."""

    def score(group: Mapping[str, FloatArray]) -> float | None:
        values = []
        for returns in group.values():
            if len(returns) < window * 2 or np.std(returns) <= 0:
                continue
            values.append(float(np.sum(returns[-window:])) / (float(np.std(returns, ddof=1)) * math.sqrt(window)))
        return float(np.mean(values)) if values else None

    risky, safe = score(risk_assets), score(safe_assets)
    if risky is None or safe is None:
        return None
    return round(risky - safe, 3)


# Hidden Markov model --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HiddenMarkovModel:
    """Gaussian states, ordered from the calmest to the most volatile."""

    means: FloatArray
    deviations: FloatArray
    transition: np.ndarray
    start: FloatArray
    log_likelihood: float
    iterations: int
    converged: bool
    observations: int

    @property
    def states(self) -> int:
        return len(self.means)

    @property
    def bic(self) -> float:
        """Lower is better. Penalizes extra states."""
        k = self.states
        free = k * k + 2 * k - 1
        return -2.0 * self.log_likelihood + free * math.log(self.observations)

    def _emission(self, x: FloatArray) -> np.ndarray:
        z = (x[:, None] - self.means[None, :]) / self.deviations[None, :]
        return np.asarray(-0.5 * z**2 - np.log(self.deviations)[None, :] - 0.5 * math.log(2.0 * math.pi))

    def filtered(self, x: FloatArray) -> np.ndarray:
        """Probability of each state at each bar, using only the bars up to it."""
        emission = self._emission(x)
        out = np.empty_like(emission)
        with np.errstate(divide="ignore"):
            log_transition, current = np.log(self.transition), np.log(self.start) + emission[0]
        out[0] = current - logsumexp(current)
        for i in range(1, len(x)):
            current = logsumexp(out[i - 1][:, None] + log_transition, axis=0) + emission[i]
            out[i] = current - logsumexp(current)
        return np.asarray(np.exp(out))

    def expected_duration(self) -> FloatArray:
        """Average number of bars a state lasts."""
        return np.asarray(1.0 / np.maximum(1e-12, 1.0 - np.diag(self.transition)), dtype=np.float64)


def fit_hmm(
    returns: FloatArray, states: int = 2, *, iterations: int = 200, tolerance: float = 1e-6
) -> HiddenMarkovModel:
    """Fit by expectation-maximisation, starting from groups of calm to volatile bars."""
    n = len(returns)
    if n < 60 * states:
        raise InsufficientDataError(f"A hidden Markov model with {states} states needs at least {60 * states} returns.")
    spread = float(np.std(returns))
    if spread <= 0:
        raise InsufficientDataError("The price did not move, so there are no regimes to find.")
    x = returns / spread
    local = np.array([np.std(x[max(0, i - 10) : i + 1]) if i else abs(x[0]) for i in range(n)])
    cuts = np.quantile(local, np.linspace(0, 1, states + 1)[1:-1])
    group = np.searchsorted(cuts, local)
    means = np.array([x[group == k].mean() if np.any(group == k) else 0.0 for k in range(states)])
    deviations = np.array([max(0.05, x[group == k].std()) if np.any(group == k) else 1.0 for k in range(states)])
    transition = np.full((states, states), 0.05 / max(1, states - 1))
    np.fill_diagonal(transition, 0.95)
    start = np.full(states, 1.0 / states)
    previous = likelihood = -math.inf
    converged, used = False, 0
    while used < iterations:
        used += 1
        z = (x[:, None] - means[None, :]) / deviations[None, :]
        emission = -0.5 * z**2 - np.log(deviations)[None, :] - 0.5 * math.log(2.0 * math.pi)
        # Scaled forward and backward passes.
        peak = emission.max(axis=1, keepdims=True)
        density = np.exp(emission - peak)
        forward, scale = np.empty_like(density), np.empty(n)
        forward[0] = start * density[0]
        scale[0] = forward[0].sum()
        forward[0] /= scale[0]
        for i in range(1, n):
            forward[i] = (forward[i - 1] @ transition) * density[i]
            scale[i] = forward[i].sum()
            forward[i] /= scale[i]
        backward = np.ones_like(density)
        for i in range(n - 2, -1, -1):
            backward[i] = transition @ (density[i + 1] * backward[i + 1]) / scale[i + 1]
        likelihood = float(np.sum(np.log(scale)) + peak.sum())
        belief = forward * backward
        belief /= belief.sum(axis=1, keepdims=True)
        joint = np.einsum("ti,ij,tj->ij", forward[:-1], transition, density[1:] * backward[1:] / scale[1:, None])
        start = belief[0]
        transition = joint / joint.sum(axis=1, keepdims=True)
        weight = belief.sum(axis=0)
        means = belief.T @ x / weight
        deviations = np.sqrt(np.maximum(1e-4, (belief * (x[:, None] - means[None, :]) ** 2).sum(axis=0) / weight))
        if abs(likelihood - previous) < tolerance * abs(likelihood):
            converged = True
            break
        previous = likelihood
    order = np.argsort(deviations)
    return HiddenMarkovModel(
        means[order] * spread,
        deviations[order] * spread,
        transition[np.ix_(order, order)],
        start[order],
        likelihood - n * math.log(spread),
        used,
        converged,
        n,
    )


def choose_hmm(returns: FloatArray, maximum: int = 3) -> HiddenMarkovModel:
    """The number of states with the best BIC."""
    models = [fit_hmm(returns, k) for k in range(2, maximum + 1) if len(returns) >= 60 * k]
    if not models:
        raise InsufficientDataError("A hidden Markov model needs at least 120 returns.")
    return min(models, key=lambda m: m.bic)


# Change points --------------------------------------------------------------------------------------------


def cusum_change(series: CandleSeries, *, slack: float = 0.5, false_alarms: float = 0.05) -> dict[str, Any]:
    """Page's test for a lasting shift in average return, using the first half as the reference.

    Each return is measured in the volatility known before it, so that a wild month alone is not a shift. The alarm
    level is the one that the same returns in random order reach in only ``false_alarms`` of cases. A fixed level
    would see a change in two of three series that have none.
    """
    returns = log_returns(series.closes)
    if len(returns) < 60:
        raise InsufficientDataError("Change detection needs at least 60 returns.")
    half = len(returns) // 2
    if float(returns[:half].std(ddof=1)) <= 0:
        raise InsufficientDataError("The price did not move in the reference period.")
    variance = np.empty(len(returns))
    variance[0] = float(np.mean(returns[:20] ** 2))
    for i in range(1, len(returns)):
        variance[i] = 0.94 * variance[i - 1] + 0.06 * float(returns[i - 1]) ** 2
    scaled = np.clip(returns / np.sqrt(np.maximum(variance, 1e-300)), -4.0, 4.0)

    def standard(table: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        known = table[:, :half]
        spread = np.maximum(known.std(axis=1, ddof=1, keepdims=True), 1e-12)
        return np.asarray((table[:, half:] - known.mean(axis=1, keepdims=True)) / spread, dtype=np.float64)

    shuffled = standard(np.random.default_rng(7).permuted(np.tile(scaled, (300, 1)), axis=1))
    high, low, top = np.zeros(300), np.zeros(300), np.zeros(300)
    for column in shuffled.T:
        high, low = np.maximum(0.0, high + column - slack), np.maximum(0.0, low - column - slack)
        top = np.maximum(top, np.maximum(high, low))
    threshold = float(np.quantile(top, 1 - false_alarms))
    up = down = 0.0
    alarm: tuple[int, int] | None = None
    for i, z in enumerate(standard(scaled[None, :])[0].tolist(), start=half):
        up, down = max(0.0, up + z - slack), max(0.0, down - z - slack)
        if alarm is None and max(up, down) > threshold:
            alarm = (i + 1, 1 if up > down else -1)
    return {
        "changed": alarm is not None,
        "index": alarm[0] if alarm else None,
        "direction": alarm[1] if alarm else 0,
        "score_up": up,
        "score_down": down,
        "threshold": threshold,
    }
