"""Deterministic quantitative analysis engine (NumPy/Pandas, zero lookahead bias)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core.contracts.schemas import IndicatorSnapshot, OHLCVCandle
from core.exceptions import InsufficientDataError


def candles_to_dataframe(candles: list[OHLCVCandle]) -> pd.DataFrame:
    """Validate and convert OHLCV candles into a chronologically sorted DataFrame."""
    if not candles:
        raise InsufficientDataError("At least 1 candle is required for quantitative analysis.")
    rows = [
        {
            "timestamp": c.timestamp,
            "open": float(c.open),
            "high": float(c.high),
            "low": float(c.low),
            "close": float(c.close),
            "volume": float(c.volume),
        }
        for c in candles
    ]
    df = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        if df[col].isna().any() or not np.isfinite(df[col].to_numpy()).all():
            raise InsufficientDataError(f"Candle series contains NaN or non-finite values in '{col}'.")
    if (df["high"] < df["low"]).any():
        raise InsufficientDataError("Invalid candle detected: high < low.")
    if (df["close"] <= 0).any() or (df["open"] <= 0).any():
        raise InsufficientDataError("Invalid candle detected: non-positive price.")
    return df


def compute_ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=period).mean()


def compute_sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period, min_periods=period).mean()


def compute_rsi_wilder(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gains = delta.clip(lower=0.0)
    losses = (-delta).clip(lower=0.0)
    avg_gain = gains.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = losses.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.where(avg_loss != 0.0, 100.0).where(~((avg_gain == 0.0) & (avg_loss == 0.0)), 50.0)


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _detect_candle_pattern(df: pd.DataFrame) -> str:
    if len(df) < 2:
        return "neutral"
    curr = df.iloc[-1]
    prev = df.iloc[-2]
    body = abs(float(curr["close"] - curr["open"]))
    rng = max(float(curr["high"] - curr["low"]), 1e-12)
    upper_wick = float(curr["high"] - max(curr["open"], curr["close"]))
    lower_wick = float(min(curr["open"], curr["close"]) - curr["low"])

    if body / rng < 0.1:
        return "doji"
    if (
        prev["close"] < prev["open"]
        and curr["close"] > curr["open"]
        and curr["open"] <= prev["close"]
        and curr["close"] >= prev["open"]
    ):
        return "bullish_engulfing"
    if (
        prev["close"] > prev["open"]
        and curr["close"] < curr["open"]
        and curr["open"] >= prev["close"]
        and curr["close"] <= prev["open"]
    ):
        return "bearish_engulfing"
    if lower_wick >= 2.0 * body and upper_wick <= body * 0.5:
        return "hammer"
    if upper_wick >= 2.0 * body and lower_wick <= body * 0.5:
        return "shooting_star"
    return "bullish_bar" if curr["close"] > curr["open"] else "bearish_bar"


def _estimate_support_resistance(df: pd.DataFrame, lookback: int = 60) -> tuple[list[float], list[float]]:
    window = df.tail(min(len(df), lookback))
    last_close = float(window["close"].iloc[-1])
    highs = window["high"].to_numpy()
    lows = window["low"].to_numpy()
    supports: list[float] = []
    resistances: list[float] = []
    for i in range(2, len(window) - 2):
        if lows[i] == min(lows[i - 2 : i + 3]) and lows[i] < last_close:
            supports.append(round(float(lows[i]), 5))
        if highs[i] == max(highs[i - 2 : i + 3]) and highs[i] > last_close:
            resistances.append(round(float(highs[i]), 5))
    supports = sorted(set(supports), reverse=True)[:3]
    resistances = sorted(set(resistances))[:3]
    return supports, resistances


def _safe_last(series: pd.Series, precision: int = 5) -> float | None:
    if series.empty:
        return None
    val = series.iloc[-1]
    if pd.isna(val) or not math.isfinite(float(val)):
        return None
    return round(float(val), precision)


def compute_indicators(candles: list[OHLCVCandle], precision: int = 5) -> IndicatorSnapshot:
    """Compute full deterministic technical indicator snapshot with explicit warm-up checks."""
    df = candles_to_dataframe(candles)
    n = len(df)
    warnings: list[str] = []
    if n < 20:
        warnings.append(f"Insufficient warm-up candles ({n} < 20) for 20-period indicators.")
    if n < 50:
        warnings.append(f"Insufficient warm-up candles ({n} < 50) for EMA50/SMA50.")
    if n < 200:
        warnings.append(f"Insufficient warm-up candles ({n} < 200) for EMA200.")

    close = df["close"]
    ema_20 = compute_ema(close, 20)
    ema_50 = compute_ema(close, 50)
    ema_200 = compute_ema(close, 200)
    sma_20 = compute_sma(close, 20)
    sma_50 = compute_sma(close, 50)
    rsi_14 = compute_rsi_wilder(close, 14)

    ema_12 = compute_ema(close, 12)
    ema_26 = compute_ema(close, 26)
    macd_line = ema_12 - ema_26
    macd_signal = macd_line.ewm(span=9, adjust=False, min_periods=9).mean()
    macd_hist = macd_line - macd_signal

    atr_14 = compute_atr(df, 14)

    bb_mid = sma_20
    bb_std = close.rolling(window=20, min_periods=20).std(ddof=0)
    bb_upper = bb_mid + 2.0 * bb_std
    bb_lower = bb_mid - 2.0 * bb_std

    low_14 = df["low"].rolling(window=14, min_periods=14).min()
    high_14 = df["high"].rolling(window=14, min_periods=14).max()
    stoch_k = 100.0 * (close - low_14) / (high_14 - low_14).replace(0.0, np.nan)
    stoch_d = stoch_k.rolling(window=3, min_periods=3).mean()

    vol_sma_20 = compute_sma(df["volume"], 20)
    vol_ratio: float | None = None
    last_vol_sma = _safe_last(vol_sma_20, 2)
    if last_vol_sma and last_vol_sma > 0:
        vol_ratio = round(float(df["volume"].iloc[-1]) / last_vol_sma, 3)

    momentum_10: float | None = None
    if n >= 11:
        momentum_10 = round(float(close.iloc[-1] - close.iloc[-11]), precision)

    returns = close.pct_change().dropna()
    ann_vol: float | None = None
    if len(returns) >= 14:
        ann_vol = round(float(returns.tail(20).std(ddof=1) * math.sqrt(252)), 4)

    # Trend strength score in [-1, 1] from EMA alignment & slope
    trend_score: float | None = None
    e20_val = _safe_last(ema_20, precision)
    e50_val = _safe_last(ema_50, precision)
    atr_val = _safe_last(atr_14, precision)
    if e20_val is not None and e50_val is not None and atr_val and atr_val > 0:
        raw_strength = (e20_val - e50_val) / (3.0 * atr_val)
        trend_score = round(max(-1.0, min(1.0, raw_strength)), 3)

    ma_cross: str = "none"
    if n >= 51 and not pd.isna(ema_20.iloc[-2]) and not pd.isna(ema_50.iloc[-2]):
        prev_diff = float(ema_20.iloc[-2] - ema_50.iloc[-2])
        curr_diff = float(ema_20.iloc[-1] - ema_50.iloc[-1])
        if prev_diff <= 0 and curr_diff > 0:
            ma_cross = "bullish"
        elif prev_diff >= 0 and curr_diff < 0:
            ma_cross = "bearish"

    supports, resistances = _estimate_support_resistance(df)

    return IndicatorSnapshot(
        candle_count=n,
        last_close=round(float(close.iloc[-1]), precision),
        ema_20=e20_val,
        ema_50=e50_val,
        ema_200=_safe_last(ema_200, precision),
        sma_20=_safe_last(sma_20, precision),
        sma_50=_safe_last(sma_50, precision),
        rsi_14=_safe_last(rsi_14, 2),
        macd_line=_safe_last(macd_line, precision),
        macd_signal=_safe_last(macd_signal, precision),
        macd_histogram=_safe_last(macd_hist, precision),
        atr_14=atr_val,
        bb_upper=_safe_last(bb_upper, precision),
        bb_middle=_safe_last(bb_mid, precision),
        bb_lower=_safe_last(bb_lower, precision),
        stoch_k=_safe_last(stoch_k, 2),
        stoch_d=_safe_last(stoch_d, 2),
        volume_sma_20=last_vol_sma,
        volume_ratio=vol_ratio,
        momentum_10=momentum_10,
        annualized_volatility=ann_vol,
        trend_strength_score=trend_score,
        ma_crossover=ma_cross,  # type: ignore[arg-type]
        support_levels=supports,
        resistance_levels=resistances,
        last_candle_pattern=_detect_candle_pattern(df),
        warnings=warnings,
    )


def compute_risk_reward(entry: float, stop_loss: float, take_profit: float) -> float:
    """Compute deterministic risk/reward ratio."""
    risk = abs(entry - stop_loss)
    if risk <= 1e-12:
        raise ValueError("Stop-loss cannot equal entry price.")
    reward = abs(take_profit - entry)
    return round(reward / risk, 3)
