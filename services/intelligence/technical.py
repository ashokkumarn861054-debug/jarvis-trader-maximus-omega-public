"""A technical picture of one instrument: indicator lines for a chart, and what they say now.

Everything here is calculated from completed bars. Nothing is a forecast.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray, finite_or_none
from core.exceptions import ApexError
from services.markets.instruments import Instrument
from services.quantitative import indicators as ta
from services.quantitative import structure, volatility, volume
from services.quantitative.regimes import classify_regime

#: Lines a chart can draw over prices, and lines that need their own panel.
OVERLAYS = (
    "ema20", "ema50", "ema200", "hma20", "bollinger_upper", "bollinger_middle", "bollinger_lower", "supertrend", "vwap",
    "ichimoku_conversion", "ichimoku_base", "ichimoku_span_a", "ichimoku_span_b",
)  # fmt: skip
PANELS = (
    "rsi", "macd", "macd_signal", "macd_histogram", "stochastic_k", "stochastic_d", "atr", "adx", "cci", "mfi", "obv",
)  # fmt: skip


def _line(values: FloatArray, digits: int) -> list[float | None]:
    return [None if not np.isfinite(v) else round(float(v), digits) for v in values]


def _attempt(action: Callable[[], Any], problems: dict[str, str], name: str) -> Any:
    try:
        return action()
    except ApexError as exc:
        problems[name] = exc.message
        return None


def chart_lines(series: CandleSeries, instrument: Instrument) -> dict[str, list[float | None]]:
    """One value per bar for each line. ``None`` marks bars where the indicator has too little history."""
    high, low, close = series.highs, series.lows, series.closes
    digits = max(instrument.precision, 4)
    bands, trend, directional = ta.bollinger(close), ta.supertrend(high, low, close), ta.adx(high, low, close)
    momentum, swing, cloud = ta.macd(close), ta.stochastic(high, low, close), ta.ichimoku(high, low)
    lines = {
        "ema20": _line(ta.ema(close, 20), digits),
        "ema50": _line(ta.ema(close, 50), digits),
        "ema200": _line(ta.ema(close, 200), digits),
        "hma20": _line(ta.hma(close, 20), digits),
        "bollinger_upper": _line(bands.upper, digits),
        "bollinger_middle": _line(bands.middle, digits),
        "bollinger_lower": _line(bands.lower, digits),
        "supertrend": _line(trend.line, digits),
        "rsi": _line(ta.rsi(close), 2),
        "macd": _line(momentum.line, digits + 1),
        "macd_signal": _line(momentum.signal, digits + 1),
        "macd_histogram": _line(momentum.histogram, digits + 1),
        "atr": _line(ta.atr(high, low, close), digits),
        "adx": _line(directional.adx, 2),
        "stochastic_k": _line(swing.k, 2),
        "stochastic_d": _line(swing.d, 2),
        "cci": _line(ta.cci(high, low, close), 2),
        "ichimoku_conversion": _line(cloud.conversion, digits),
        "ichimoku_base": _line(cloud.base, digits),
        "ichimoku_span_a": _line(cloud.span_a, digits),
        "ichimoku_span_b": _line(cloud.span_b, digits),
    }
    if series.has_volume:
        lines["mfi"] = _line(ta.mfi(high, low, close, series.volumes), 2)
        lines["obv"] = _line(ta.obv(close, series.volumes), 2)
    if series.has_volume and series.timeframe.is_intraday:
        lines["vwap"] = _line(volume.session_vwap(series, instrument.calendar).vwap, digits)
    return lines


def technical_snapshot(series: CandleSeries, instrument: Instrument) -> dict[str, Any]:
    """Latest readings, levels, patterns, and the current regime."""
    series.require(60, "A technical summary")
    problems: dict[str, str] = {}
    high, low, close = series.highs, series.lows, series.closes
    price = float(close[-1])
    bands, trend, directional = ta.bollinger(close), ta.supertrend(high, low, close), ta.adx(high, low, close)
    momentum, unit = ta.macd(close), ta.atr(high, low, close)
    readings = {
        "price": price,
        "ema20": finite_or_none(ta.ema(close, 20)[-1]),
        "ema50": finite_or_none(ta.ema(close, 50)[-1]),
        "ema200": finite_or_none(ta.ema(close, 200)[-1]),
        "rsi": finite_or_none(ta.rsi(close)[-1]),
        "macd_histogram": finite_or_none(momentum.histogram[-1]),
        "atr": finite_or_none(unit[-1]),
        "atr_pct": finite_or_none(unit[-1] / price * 100.0),
        "adx": finite_or_none(directional.adx[-1]),
        "plus_di": finite_or_none(directional.plus[-1]),
        "minus_di": finite_or_none(directional.minus[-1]),
        "bollinger_position": finite_or_none((price - bands.lower[-1]) / max(bands.upper[-1] - bands.lower[-1], 1e-12)),
        "supertrend_direction": int(trend.direction[-1]),
        "annual_volatility_pct": finite_or_none(
            volatility.yang_zhang(series.tail(60)) * volatility.annualisation(series, instrument.calendar) * 100.0
        ),
    }
    found = _attempt(lambda: structure.market_structure(series), problems, "market_structure")
    levels = _attempt(lambda: structure.price_levels(series), problems, "levels") or []
    support, resistance = structure.nearest_levels(levels)
    regime = _attempt(lambda: classify_regime(series), problems, "regime")
    breakout = _attempt(lambda: structure.detect_breakout(series), problems, "breakout")
    candles = _attempt(lambda: structure.candle_patterns(series), problems, "candle_patterns") or []
    shapes = _attempt(lambda: structure.chart_patterns(series), problems, "chart_patterns") or []
    return {
        "readings": readings,
        "structure": found.as_dict() if found is not None else None,
        "levels": [level.as_dict() for level in levels[:12]],
        "nearest_support": support.as_dict() if support else None,
        "nearest_resistance": resistance.as_dict() if resistance else None,
        "regime": regime.as_dict() if regime is not None else None,
        "breakout": asdict(breakout) if breakout is not None else None,
        "candle_patterns": [
            {
                "name": p.name,
                "direction": p.direction,
                "description": p.description,
                "time": series.candles[p.index].timestamp.isoformat(),
            }
            for p in candles
        ],
        "chart_patterns": [p.as_dict() for p in shapes[:5]],
        "problems": problems,
        "evidence": "calculated",
        "data": series.provenance(),
    }
