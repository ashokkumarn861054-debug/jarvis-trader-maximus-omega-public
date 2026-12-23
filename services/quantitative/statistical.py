"""Statistical feature engineering, volatility modeling, Hurst exponent, regime & Bayesian posterior."""

from __future__ import annotations

import math
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field
from scipy import stats

from core.contracts.schemas import OHLCVCandle
from core.exceptions import InsufficientDataError
from services.quantitative.indicators import candles_to_dataframe

RegimeLabel = Literal[
    "trending_low_vol",
    "trending_high_vol",
    "mean_reverting_low_vol",
    "mean_reverting_high_vol",
    "random_walk_uncertain",
]


class StatisticalFeatureSnapshot(BaseModel):
    candle_count: int
    log_return_mean: float
    log_return_std: float
    zscore_20: float
    skewness: float
    excess_kurtosis: float
    garman_klass_vol_ann: float
    ewma_vol_ann: float
    autocorr_lag1: float
    hurst_exponent: float = Field(ge=0.0, le=1.0)
    bayesian_bull_posterior: float = Field(ge=0.0, le=1.0)
    bayesian_ci_95: tuple[float, float]
    regime: RegimeLabel
    volatility_state: Literal["low", "normal", "high"]
    calibration_warning: str = (
        "Bayesian posterior reflects uncalibrated empirical bar-direction Beta-Binomial update, "
        "not a guaranteed future win probability."
    )


def _compute_hurst_rs(series: np.ndarray) -> float:
    """Rescaled-range (R/S) Hurst exponent estimator clamped to [0.0, 1.0]."""
    n = len(series)
    if n < 24:
        return 0.5
    lags = [lag for lag in (8, 12, 16, 24, 32, 48) if lag < n // 2]
    if len(lags) < 2:
        return 0.5
    rs_vals: list[float] = []
    valid_lags: list[float] = []
    for lag in lags:
        chunks = n // lag
        chunk_rs: list[float] = []
        for k in range(chunks):
            sub = series[k * lag : (k + 1) * lag]
            std = float(np.std(sub, ddof=1))
            if std <= 1e-12:
                continue
            dev = np.cumsum(sub - np.mean(sub))
            r = float(np.max(dev) - np.min(dev))
            if r > 0:
                chunk_rs.append(r / std)
        if chunk_rs:
            rs_vals.append(float(np.mean(chunk_rs)))
            valid_lags.append(float(lag))
    if len(valid_lags) < 2:
        return 0.5
    slope = float(np.polyfit(np.log(valid_lags), np.log(rs_vals), 1)[0])
    if not math.isfinite(slope):
        return 0.5
    return round(max(0.0, min(1.0, slope)), 4)


def compute_statistical_features(candles: list[OHLCVCandle]) -> StatisticalFeatureSnapshot:
    """Compute Layer 4 (statistical/volatility/Bayesian) & Layer 5 (regime) features."""
    df = candles_to_dataframe(candles)
    if len(df) < 30:
        raise InsufficientDataError("At least 30 candles are required for statistical feature modeling.")

    close = df["close"].to_numpy(dtype=float)
    open_p = df["open"].to_numpy(dtype=float)
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)

    log_ret = np.diff(np.log(close))
    ret_mean = float(np.mean(log_ret))
    ret_std = float(np.std(log_ret, ddof=1))

    # 20-bar price z-score
    w20 = close[-20:]
    w20_std = float(np.std(w20, ddof=1))
    zscore_20 = float((close[-1] - np.mean(w20)) / w20_std) if w20_std > 1e-12 else 0.0

    skew_val = float(stats.skew(log_ret)) if ret_std > 1e-12 else 0.0
    kurt_val = float(stats.kurtosis(log_ret)) if ret_std > 1e-12 else 0.0

    # Garman-Klass OHLC volatility estimator (annualized assuming 252 trading periods)
    hl_log = np.log(np.maximum(high, 1e-12) / np.maximum(low, 1e-12))
    co_log = np.log(np.maximum(close, 1e-12) / np.maximum(open_p, 1e-12))
    gk_var = np.maximum(0.0, 0.5 * (hl_log**2) - (2.0 * math.log(2.0) - 1.0) * (co_log**2))
    gk_vol = float(np.sqrt(np.mean(gk_var[-20:]) * 252.0))

    # RiskMetrics EWMA volatility (lambda = 0.94)
    lam = 0.94
    ewma_var = float(log_ret[0] ** 2)
    for r in log_ret[1:]:
        ewma_var = lam * ewma_var + (1.0 - lam) * float(r * r)
    ewma_vol = float(math.sqrt(max(ewma_var, 0.0) * 252.0))

    # Lag-1 autocorrelation
    if len(log_ret) >= 3 and np.std(log_ret[:-1]) > 1e-12 and np.std(log_ret[1:]) > 1e-12:
        ac1 = float(np.corrcoef(log_ret[:-1], log_ret[1:])[0, 1])
    else:
        ac1 = 0.0

    hurst = _compute_hurst_rs(log_ret)

    # Bayesian Beta-Binomial update on recent 30 bar directions (uninformative Beta(2,2) prior)
    recent_ret = log_ret[-30:]
    up_bars = int(np.sum(recent_ret > 0))
    dn_bars = int(len(recent_ret) - up_bars)
    alpha_post = 2.0 + up_bars
    beta_post = 2.0 + dn_bars
    post_mean = float(alpha_post / (alpha_post + beta_post))
    ci_low, ci_high = stats.beta.ppf([0.025, 0.975], alpha_post, beta_post)

    # Volatility state relative to full-sample GK median
    full_gk = float(np.sqrt(np.mean(gk_var) * 252.0))
    if full_gk > 1e-12 and gk_vol > full_gk * 1.25:
        vol_state: Literal["low", "normal", "high"] = "high"
    elif full_gk > 1e-12 and gk_vol < full_gk * 0.80:
        vol_state = "low"
    else:
        vol_state = "normal"

    # Regime classification
    if hurst >= 0.55:
        regime: RegimeLabel = "trending_high_vol" if vol_state == "high" else "trending_low_vol"
    elif hurst <= 0.45:
        regime = "mean_reverting_high_vol" if vol_state == "high" else "mean_reverting_low_vol"
    else:
        regime = "random_walk_uncertain"

    return StatisticalFeatureSnapshot(
        candle_count=len(df),
        log_return_mean=round(ret_mean, 7),
        log_return_std=round(ret_std, 7),
        zscore_20=round(zscore_20, 3),
        skewness=round(skew_val if math.isfinite(skew_val) else 0.0, 3),
        excess_kurtosis=round(kurt_val if math.isfinite(kurt_val) else 0.0, 3),
        garman_klass_vol_ann=round(gk_vol, 4),
        ewma_vol_ann=round(ewma_vol, 4),
        autocorr_lag1=round(ac1 if math.isfinite(ac1) else 0.0, 4),
        hurst_exponent=hurst,
        bayesian_bull_posterior=round(post_mean, 4),
        bayesian_ci_95=(round(float(ci_low), 4), round(float(ci_high), 4)),
        regime=regime,
        volatility_state=vol_state,
    )
