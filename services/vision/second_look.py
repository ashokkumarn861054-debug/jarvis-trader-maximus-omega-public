"""A second look at a candle that seems to differ from the real bar.

Bands, averages, and labels lie over the candles of most charts. One in the colour of the candles makes a candle look
longer or moves its open or close, and one in another colour hides a part of it. So before a candle is called
different, the pixels are asked whether the real candle can lie there after all.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

from core.contracts.market import FloatArray
from services.vision.candles import PictureCandles

Rows = npt.NDArray[np.int64]


class SecondLook:
    """At most `limit` rows may be left that neither the real candle nor a line explains."""

    def __init__(self, candles: PictureCandles, limit: float) -> None:
        self._candles, self._limit = candles, limit
        self._filled, self._lines, self._over = candles.pixels.filled, candles.pixels.lines, candles.pixels.over
        #: The ends as they were read, for every place: high, low, open, close.
        self._read = np.stack([candles.top, candles.bottom, candles.first, candles.last], axis=1) - candles.pixels.upper

    def fits(self, place: int, off: FloatArray) -> bool:
        """Whether the real candle, whose ends lie `off` rows from those that were read, can have given these pixels."""
        read, limit = self._read[place], self._limit
        real = read - off
        rises, rose = read[3] < read[2], real[3] < real[2]
        if rises != rose and min(abs(read[3] - read[2]), abs(real[3] - real[2])) > limit:
            return False
        upper, lower = min(real[2:]), max(real[2:])
        longer = (read[0] < real[0], read[1] > real[1], *(not upper <= end <= lower for end in read[2:]))
        for end in np.flatnonzero(np.abs(off) > limit):
            columns = self._wick(place, real) if end < 2 else self._sides(place)
            rows = self._between(float(read[end]), float(real[end]))
            if longer[end]:
                # Only what is there on both sides of a body belongs to it.
                rest = min(int((self._filled[rows, c] & ~self._lines[rows, c]).sum()) for c in columns)
            else:
                rest = max(int((~self._filled[rows, c] & ~self._over[rows, c]).sum()) for c in columns)
            if rest > limit and not self._crossed(place, rows):
                return False
        return True

    def _wick(self, place: int, real: FloatArray) -> list[int]:
        """The column of the thin line, which can lie half a pixel to either side of the middle."""
        rows, x = self._between(real[0], real[1]), self._candles.x[place]
        return [
            max(
                self._inside([np.floor(x), np.ceil(x)]),
                key=lambda c: int((self._filled[rows, c] | self._over[rows, c]).sum()),
            )
        ]

    def _sides(self, place: int) -> list[int]:
        half = self._candles.pixels.width / 2
        return self._inside([round(self._candles.x[place] - half + 0.5), round(self._candles.x[place] + half - 0.5)])

    def _crossed(self, place: int, rows: Rows) -> bool:
        """Whether something in the colour of the candles stands beside these rows, where neither candle has its body.

        That is a line which could not be followed, for example in a compressed picture.
        """
        if not len(rows):
            return False
        room = round(1.5 * self._candles.spacing)  # A steep line is higher on one side of the candle than on the other.
        near = np.arange(max(0, rows[0] - room), min(len(self._filled), rows[-1] + room + 1))
        for side in (-1, 1):
            middle = self._candles.x[place] + side * self._candles.spacing / 2
            beside = near
            for candle in (place, place + side):
                if 0 <= candle < len(self._read) and np.isfinite(self._read[candle, 0]):
                    body = self._read[candle, 2:]
                    beside = beside[(beside < min(body) - 2) | (beside > max(body) + 2)]
            columns = self._inside([np.floor(middle), np.ceil(middle)])
            if any(int((self._filled[beside, c] & ~self._lines[beside, c]).sum()) >= 2 for c in columns):
                return True
        return False

    def _inside(self, columns: Sequence[float]) -> list[int]:
        return [int(min(max(column, 0), self._filled.shape[1] - 1)) for column in columns]

    def _between(self, one: float, other: float) -> Rows:
        first, last = sorted((one, other))
        return np.arange(max(0, int(np.ceil(first))), min(len(self._filled) - 1, int(np.floor(last))) + 1)
