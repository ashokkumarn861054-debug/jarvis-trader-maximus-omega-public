"""Advanced quantitative indicators: WMA, ADX, VWAP, Fibonacci levels, Order Blocks, anomaly & MTF confluence."""

from __future__ import annotations

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from core.contracts.schemas import OHLCVCandle
from core.exceptions import InsufficientDataError
from services.quantitative.indicators import candles_to_dataframe, compute_ema


class OrderBlock(BaseModel):
    direction: str
    low: float
    high: float
    candle_index: int


class AdvancedQuantSnapshot(BaseModel):
    wma_20: float | None = None
    adx_14: float | None = None
    vwap: float | None = None
    fibonacci_levels: dict[str, float] = Field(default_factory=dict)
    order_blocks: list[OrderBlock] = Field(default_factory=list)
    anomaly_indices: list[int] = Field(default_factory=list)
    anomaly_count: int = 0
    mtf_confluence_score: float = Field(default=0.0, ge=-1.0, le=1.0)


def compute_wma(series: pd.Series, period: int = 20) -> float | None:
    if len(series) < period:
        return None
    weights = np.arange(1, period + 1, dtype=float)
    vals = series.tail(period).to_numpy(dtype=float)
    return round(float(np.dot(vals, weights) / weights.sum()), 5)


def compute_adx(df: pd.DataFrame, period: int = 14) -> float | None:
    if len(df) < period * 2 + 1:
        return None
    high = df["high"]
    low = df["low"]
    close = df["close"]
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)

    tr = pd.concat(
        [(high - low), (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    plus_di = 100.0 * (
        plus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / atr.replace(0.0, np.nan)
    )
    minus_di = 100.0 * (
        minus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / atr.replace(0.0, np.nan)
    )
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    adx = dx.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    val = adx.iloc[-1]
    return round(float(val), 2) if pd.notna(val) else None


def compute_vwap(df: pd.DataFrame) -> float | None:
    vol_sum = float(df["volume"].sum())
    if vol_sum <= 0.0:
        return None
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    return round(float((typical * df["volume"]).sum() / vol_sum), 5)


def compute_fibonacci_levels(df: pd.DataFrame, lookback: int = 60, precision: int = 5) -> dict[str, float]:
    window = df.tail(min(len(df), lookback))
    hi = float(window["high"].max())
    lo = float(window["low"].min())
    diff = hi - lo
    if diff <= 1e-12:
        return {}
    return {
        "0.0": round(hi, precision),
        "0.236": round(hi - 0.236 * diff, precision),
        "0.382": round(hi - 0.382 * diff, precision),
        "0.500": round(hi - 0.500 * diff, precision),
        "0.618": round(hi - 0.618 * diff, precision),
        "0.786": round(hi - 0.786 * diff, precision),
        "1.000": round(lo, precision),
        "1.272_ext": round(hi + 0.272 * diff, precision),
        "1.618_ext": round(hi + 0.618 * diff, precision),
    }


def detect_order_blocks(df: pd.DataFrame, precision: int = 5) -> list[OrderBlock]:
    """Detect institutional order blocks: last opposing candle prior to a >1.8x range impulse."""
    if len(df) < 15:
        return []
    ranges = (df["high"] - df["low"]).to_numpy(dtype=float)
    avg_rng = float(np.mean(ranges))
    blocks: list[OrderBlock] = []
    for i in range(1, len(df) - 1):
        prev = df.iloc[i - 1]
        curr = df.iloc[i]
        body = abs(float(curr["close"] - curr["open"]))
        if body > 1.8 * avg_rng:
            if curr["close"] > curr["open"] and prev["close"] < prev["open"]:
                blocks.append(
                    OrderBlock(
                        direction="bullish",
                        low=round(float(prev["low"]), precision),
                        high=round(float(prev["high"]), precision),
                        candle_index=i - 1,
                    )
                )
            elif curr["close"] < curr["open"] and prev["close"] > prev["open"]:
                blocks.append(
                    OrderBlock(
                        direction="bearish",
                        low=round(float(prev["low"]), precision),
                        high=round(float(prev["high"]), precision),
                        candle_index=i - 1,
                    )
                )
    return blocks[-6:]


def detect_return_anomalies(df: pd.DataFrame, z_threshold: float = 3.0) -> list[int]:
    rets = df["close"].pct_change().dropna()
    if len(rets) < 10:
        return []
    std = float(rets.std(ddof=1))
    if std <= 1e-12:
        return []
    z = ((rets - float(rets.mean())) / std).abs()
    return [int(idx) for idx in z[z > z_threshold].index.tolist()]


def compute_advanced_quant(
    candles: list[OHLCVCandle],
    higher_tf_candles: list[OHLCVCandle] | None = None,
    precision: int = 5,
) -> AdvancedQuantSnapshot:
    df = candles_to_dataframe(candles)
    if len(df) < 20:
        raise InsufficientDataError("At least 20 candles required for advanced quantitative snapshot.")

    anomalies = detect_return_anomalies(df)
    mtf_score = 0.0
    ema20 = compute_ema(df["close"], 20).iloc[-1]
    ema50 = compute_ema(df["close"], 50).iloc[-1] if len(df) >= 50 else ema20
    ltf_bias = 1.0 if float(ema20) > float(ema50) else -1.0
    if higher_tf_candles and len(higher_tf_candles) >= 25:
        hdf = candles_to_dataframe(higher_tf_candles)
        he20 = compute_ema(hdf["close"], 20).iloc[-1]
        he50 = compute_ema(hdf["close"], 50).iloc[-1] if len(hdf) >= 50 else he20
        htf_bias = 1.0 if float(he20) > float(he50) else -1.0
        mtf_score = 1.0 if (ltf_bias > 0 and htf_bias > 0) else (-1.0 if (ltf_bias < 0 and htf_bias < 0) else 0.0)
    else:
        mtf_score = 0.5 * ltf_bias

    return AdvancedQuantSnapshot(
        wma_20=compute_wma(df["close"], 20),
        adx_14=compute_adx(df, 14),
        vwap=compute_vwap(df),
        fibonacci_levels=compute_fibonacci_levels(df, precision=precision),
        order_blocks=detect_order_blocks(df, precision=precision),
        anomaly_indices=anomalies,
        anomaly_count=len(anomalies),
        mtf_confluence_score=round(mtf_score, 3),
    )
