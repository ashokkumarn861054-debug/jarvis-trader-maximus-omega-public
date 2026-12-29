"""A fast back-test on whole arrays, for scanning many ideas.

It holds a constant share of the account, has no stops, and charges a fixed fraction for every change of position. Use
it to rank ideas, then confirm them with the event-driven engine. A unit test checks that both give the same account
curve in the case they can both represent.
"""

from __future__ import annotations

import numpy as np

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InvalidRequestError


def vectorized_returns(series: CandleSeries, wanted: FloatArray, *, cost_fraction: float = 0.0) -> FloatArray:
    """Per-bar account returns when ``wanted[i]`` (share of the account, -1 to 1) is set at the open after bar ``i``."""
    if len(wanted) != len(series):
        raise InvalidRequestError("There must be one position for every bar.")
    if cost_fraction < 0 or np.any(np.abs(wanted[np.isfinite(wanted)]) > 1.0 + 1e-12):
        raise InvalidRequestError("Positions must be between -1 and 1, and costs cannot be negative.")
    target = np.nan_to_num(np.asarray(wanted, dtype=np.float64))
    now = np.concatenate([[0.0], target[:-1]])
    before = np.concatenate([[0.0, 0.0], target[:-2]])
    opens, closes = series.opens, series.closes
    overnight = np.concatenate([[0.0], opens[1:] / closes[:-1] - 1.0])
    inside = closes / opens - 1.0
    kept = now == before
    held = now * (closes / np.concatenate([[opens[0]], closes[:-1]]) - 1.0)
    changed = (1.0 + before * overnight) * (1.0 + now * inside) - 1.0
    return np.asarray(np.where(kept, held, changed) - np.abs(now - before) * cost_fraction, dtype=np.float64)
