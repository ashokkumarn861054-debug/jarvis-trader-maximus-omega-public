"""Small helpers that many agents share."""

from __future__ import annotations

import math

import numpy as np

from core.contracts.market import CandleSeries, FloatArray


def log_returns(series: CandleSeries) -> FloatArray:
    return np.diff(np.log(series.closes))


def last(values: FloatArray, back: int = 0) -> float:
    """The newest value, or ``nan`` when it cannot be worked out yet."""
    return float(values[-1 - back]) if len(values) > back else math.nan


def move(series: CandleSeries, bars: int) -> float:
    """Change over the last ``bars`` bars as a fraction."""
    if len(series) <= bars:
        return math.nan
    return float(series.closes[-1] / series.closes[-1 - bars] - 1.0)


def move_since(series: CandleSeries, start: float) -> float:
    """Change from the last close at or before the moment ``start`` (epoch seconds) to the newest one, as a fraction."""
    at = int(np.searchsorted(series.epochs, start, side="right")) - 1
    return float(series.closes[-1] / series.closes[at] - 1.0) if at >= 0 else math.nan


def squash(value: float, scale: float = 1.0) -> float:
    """Any number as a stance between -1 and 1. ``nan`` becomes 0, which is no view."""
    return math.tanh(value / scale) if math.isfinite(value) else 0.0


def percent(value: float | None, digits: int = 1) -> str:
    """A fraction as a percentage. A small one keeps its first digit, because "0.0%" would say it is nothing."""
    if value is None or not math.isfinite(value):
        return "unknown"
    share = value * 100
    if 1e-9 < abs(share) <= 0.5 * 10.0**-digits:
        share = float(f"{share:.0e}")
        digits = -math.floor(math.log10(abs(share)))
    return f"{round(share, digits) + 0.0:.{digits}f}%"  # adding zero turns -0.0 into 0.0


def number(value: float | None, digits: int = 2) -> str:
    return "unknown" if value is None or not math.isfinite(value) else f"{round(value, digits) + 0.0:,.{digits}f}"


def has_range(series: CandleSeries) -> bool:
    """False when every bar is one price, as with a central bank's daily rate: it has no open, high, or low."""
    return bool(np.any(series.highs > series.lows))


def side_word(value: float, margin: float = 0.15) -> str:
    return "up" if value > margin else "down" if value < -margin else "neither way"


def aligned_returns(series: dict[str, CandleSeries], minimum: int = 40) -> tuple[list[str], np.ndarray]:
    """Log returns on the dates that all series share, one column for each instrument."""
    common = set.intersection(*(set(s.epochs.tolist()) for s in series.values()))
    stamps = sorted(common)
    if len(stamps) < minimum + 1:
        from core.exceptions import InsufficientDataError

        raise InsufficientDataError(
            f"These instruments share only {len(stamps)} trading days, and {minimum} are needed."
        )
    names = list(series)
    columns = []
    for name in names:
        where = {e: i for i, e in enumerate(series[name].epochs.tolist())}
        columns.append(np.log(series[name].closes[[where[e] for e in stamps]]))
    return names, np.diff(np.column_stack(columns), axis=0)


def counted(count: int, one: str, many: str | None = None) -> str:
    """A number with its word: "1 fill", "3 fills"."""
    return f"{count:,} {one if count == 1 else many or one + 's'}"
