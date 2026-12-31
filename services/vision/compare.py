"""Finds the candles of a picture in the bars of a real price source.

A chart of the same instrument and bar size shows the same ups and downs in the same order. So the picture is moved
along the real bars, and at one place the changes from candle to candle fit. That place gives the dates, the price of
every pixel, and the candles that were not like this at the source.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, replace

import numpy as np
import numpy.typing as npt

from core.contracts.market import CandleSeries, FloatArray
from services.vision.candles import FEWEST, PictureCandles

#: How far a fit has to lie above what chance gives, in standard deviations, and above the next best place. Six
#: deviations are one accident in a billion places, and a search looks at some thousands.
BEYOND_CHANCE, LEAD, LEAST = 6.0, 0.15, 0.55
#: Changes count as at most this many times the usual change.
MOST = 4.0
#: Newer candles than the source has finished may stand at the right edge of a picture.
AHEAD = 3
#: The usual candle of a true fit lies this close to its real bar, as a share of the chart's height and in rows. If the
#: changes are at least so alike and the candles still lie off, the picture is tilted or bent.
CLOSE, CLOSE_ROWS, SAME_MOVES = 0.02, 3.0, 0.9


@dataclass(frozen=True)
class Match:
    #: The real bar under the first place of the picture. The last places may lie after the newest real bar.
    start: int
    likeness: float
    compared: int
    #: price = (row - offset) / slope, on a logarithmic scale for the logarithm of the price.
    slope: float
    offset: float
    logarithmic: bool
    #: Per place: how many rows high, low, open, and close lie below the rows of the real bar.
    off: FloatArray
    #: So many rows the picture sinks from one candle to the next because it is tilted.
    drift: float = 0.0
    #: The candles move like the real bars and do not lie on them.
    bent: bool = False

    @property
    def distance(self) -> FloatArray:
        """The largest distance of a candle's ends from the real bar. The open is often only the other end of a gap."""
        ends = np.abs(self.off[:, [0, 1, 3]])
        return np.where(np.isfinite(ends).any(axis=1), np.nanmax(np.nan_to_num(ends, nan=-1.0), axis=1), np.nan)

    def price_at(self, row: float) -> float:
        value = (row - self.offset) / self.slope
        return float(np.exp(value)) if self.logarithmic else float(value)


def _changes(values: FloatArray) -> FloatArray:
    return np.diff(values, axis=0)


def _likeness(picture: FloatArray, windows: FloatArray) -> tuple[FloatArray, npt.NDArray[np.int64]]:
    """The correlation of the picture's changes with those of every window, and how many bars it rests on.

    Changes far beyond the usual one count as four times the usual one. So a candle that was read wrongly, or changed
    in the picture, does not hide that all the others fit.
    """
    valid = np.isfinite(picture)[None] & np.isfinite(windows)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # A window without any bar has no usual change.
        most = MOST * np.nanmedian(np.abs(windows), axis=(1, 2), keepdims=True)
        picture = np.clip(picture, *(sign * MOST * np.nanmedian(np.abs(picture)) for sign in (-1, 1)))
    windows = np.clip(windows, -most, most)
    count = valid.sum(axis=(1, 2))
    a = np.where(valid, picture[None], 0.0)
    b = np.where(valid, windows, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        a = np.where(valid, a - (a.sum(axis=(1, 2)) / count)[:, None, None], 0.0)
        b = np.where(valid, b - (b.sum(axis=(1, 2)) / count)[:, None, None], 0.0)
        r = (a * b).sum(axis=(1, 2)) / np.sqrt((a**2).sum(axis=(1, 2)) * (b**2).sum(axis=(1, 2)))
    return np.nan_to_num(r, nan=-1.0), valid.all(axis=2).sum(axis=1)


def find_match(seen: PictureCandles, series: CandleSeries) -> Match | None:
    """The place where the picture fits the real bars, or None if it fits nowhere or at several places."""
    rows = np.column_stack([seen.top, seen.bottom, seen.first, seen.last])
    real = np.column_stack([series.highs, series.lows, series.opens, series.closes])
    n = len(rows)
    if n < FEWEST or len(real) < FEWEST:
        return None
    gap = np.full((AHEAD, 4), np.nan)
    before = max(0, n - len(real))
    padded = np.vstack([np.full((before, 4), np.nan), real, gap])
    found: list[tuple[float, Match]] = []
    height = float(np.nanmax(rows) - np.nanmin(rows))
    for logarithmic in (False, True):
        values = np.log(padded) if logarithmic else padded
        windows = np.lib.stride_tricks.sliding_window_view(_changes(values), n - 1, axis=0).transpose(0, 2, 1)
        likeness, compared = _likeness(-_changes(rows), windows)
        likeness = np.where(compared >= FEWEST - 1, likeness, -1.0)
        place = int(likeness.argmax())
        elsewhere = np.delete(likeness, np.arange(max(0, place - 2), min(len(likeness), place + 3)))
        second = float(elsewhere.max()) if len(elsewhere) else -1.0
        here, count = float(likeness[place]), int(compared[place]) + 1
        if here - second < LEAD or here < _needed(count):
            continue
        slope, offset, drift, off = _fit(rows, values[place : place + n])
        match = Match(place - before, here, count, slope, offset, logarithmic, off, drift)
        bent = float(np.nanmedian(match.distance)) > max(CLOSE_ROWS, CLOSE * height)
        if slope < 0 and (not bent or here >= SAME_MOVES):
            # Over a small range both scales run alike, and the one on which the candles lie better is right.
            wrong = float(np.nanmedian(np.abs(off))) + (0.05 if logarithmic else 0.0)
            found.append((wrong, replace(match, bent=bent)))
    return min(found, key=lambda f: f[0])[1] if found else None


def _needed(candles: int) -> float:
    """The likeness that chance does not reach. Few candles have to fit almost perfectly.

    A candle has four values that move together. Tried on random prices, they count as about one and a half.
    """
    return max(LEAST, float(np.tanh(BEYOND_CHANCE / np.sqrt(max(1.0, 1.5 * candles - 3)))))


def _fit(rows: FloatArray, prices: FloatArray) -> tuple[float, float, float, FloatArray]:
    """The line from price to row through most candles, and what lies off it. Changed candles do not bend it.

    In a tilted picture the row also depends on the place, so many rows for each. That is looked for only where the
    line alone leaves the candles off.
    """
    valid = np.isfinite(rows) & np.isfinite(prices)
    places = np.broadcast_to((np.arange(len(rows)) - (len(rows) - 1) / 2)[:, None], rows.shape)
    y, p, x = rows[valid], prices[valid], places[valid]
    # A first line from the slopes between far prices. Up to a quarter of the candles may be wrong for it.
    order = np.argsort(p)
    low, high = order[: len(order) // 2], order[-(len(order) // 2) :]
    apart = p[high] > p[low]
    slope = float(np.median((y[high] - y[low])[apart] / (p[high] - p[low])[apart])) if apart.any() else 0.0
    line = np.array([slope, float(np.median(y - slope * p)), 0.0])
    known = np.column_stack([p, np.ones_like(p), x])

    def closer(line: FloatArray, terms: int) -> tuple[FloatArray, float]:
        for _ in range(6):
            off = np.abs(y - known @ line)
            use = off <= max(1.5, 3 * float(np.median(off)))
            line = np.append(np.linalg.lstsq(known[use, :terms], y[use], rcond=None)[0], np.zeros(3 - terms))
        return line, float(np.median(np.abs(y - known @ line)))

    line, usual = closer(line, 2)
    if usual > 1.0:
        tilted, left = closer(line, 3)
        if left < 0.5 * usual:
            line = tilted
    slope, offset, drift = (float(v) for v in line)
    return slope, offset, drift, rows - slope * prices - offset - drift * places
