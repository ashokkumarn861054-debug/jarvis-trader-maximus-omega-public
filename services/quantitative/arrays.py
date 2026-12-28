"""Rolling and recursive helpers. Every output is aligned with its input and uses only past values."""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
from numpy.lib.stride_tricks import sliding_window_view
from scipy.signal import lfilter

from core.contracts.market import FloatArray
from core.exceptions import InvalidRequestError


def check_period(period: int, minimum: int = 1) -> int:
    if period < minimum:
        raise InvalidRequestError(f"The period must be at least {minimum}.")
    return period


def _first_valid(x: FloatArray) -> int:
    valid = np.flatnonzero(np.isfinite(x))
    return int(valid[0]) if len(valid) else len(x)


def windows(x: FloatArray, period: int) -> npt.NDArray[np.float64]:
    return sliding_window_view(x, period)


def _rolled(x: FloatArray, period: int, reduce) -> FloatArray:  # type: ignore[no-untyped-def]
    check_period(period)
    out = np.full(len(x), np.nan)
    if len(x) >= period:
        out[period - 1 :] = reduce(windows(x, period), axis=1)
    return out


def rolling_mean(x: FloatArray, period: int) -> FloatArray:
    return _rolled(x, period, np.mean)


def rolling_sum(x: FloatArray, period: int) -> FloatArray:
    return _rolled(x, period, np.sum)


def rolling_max(x: FloatArray, period: int) -> FloatArray:
    return _rolled(x, period, np.max)


def rolling_min(x: FloatArray, period: int) -> FloatArray:
    return _rolled(x, period, np.min)


def rolling_median(x: FloatArray, period: int) -> FloatArray:
    return _rolled(x, period, np.median)


def rolling_std(x: FloatArray, period: int, *, ddof: int = 1) -> FloatArray:
    check_period(period, 2)
    return _rolled(x, period, lambda w, axis: np.std(w, axis=axis, ddof=ddof))


def smooth(x: FloatArray, period: int, alpha: float) -> FloatArray:
    """Exponential smoothing seeded with the simple average of the first ``period`` valid values."""
    check_period(period)
    out = np.full(len(x), np.nan)
    start = _first_valid(x)
    first = start + period - 1
    if first >= len(x):
        return out
    seed = float(np.mean(x[start : first + 1]))
    out[first] = seed
    rest = x[first + 1 :]
    if len(rest):
        out[first + 1 :], _ = lfilter([alpha], [1.0, -(1.0 - alpha)], rest, zi=[(1.0 - alpha) * seed])
    return out


def lag(x: FloatArray, periods: int = 1) -> FloatArray:
    out = np.full(len(x), np.nan)
    if periods < len(x):
        out[periods:] = x[: len(x) - periods]
    return out


def log_returns(closes: FloatArray) -> FloatArray:
    """One value fewer than the input."""
    return np.diff(np.log(closes))


def crosses_above(a: FloatArray, b: FloatArray) -> npt.NDArray[np.bool_]:
    """True on the bar where ``a`` moves from at or below ``b`` to above it."""
    out = np.zeros(len(a), dtype=bool)
    out[1:] = (a[1:] > b[1:]) & (a[:-1] <= b[:-1])
    return out


def crosses_below(a: FloatArray, b: FloatArray) -> npt.NDArray[np.bool_]:
    out = np.zeros(len(a), dtype=bool)
    out[1:] = (a[1:] < b[1:]) & (a[:-1] >= b[:-1])
    return out


def last(x: FloatArray) -> float | None:
    """The newest value, or ``None`` when it is not available yet."""
    if len(x) == 0 or not np.isfinite(x[-1]):
        return None
    return float(x[-1])
