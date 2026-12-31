"""The price scale beside a chart: which price stands at which row of the picture.

The numbers of a scale lie on one straight line, or on one after taking the logarithm. Other numbers in the picture,
such as the scale of an oscillator or a list of prices, do not, and are left out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import combinations

import numpy as np
import numpy.typing as npt

from services.ocr.extractor import Word

_NUMBER = re.compile(r"^[^\d.,\-−]{0,2}(\d{1,3}(?:,\d{2,3})+|\d+)(\.\d+)?([KM])?[^\dA-Za-z]{0,2}$")
_TIMES = {None: 1.0, "K": 1e3, "M": 1e6}


@dataclass(frozen=True)
class PriceScale:
    #: row = slope * price + offset, or of the logarithm of the price.
    slope: float
    offset: float
    logarithmic: bool
    #: The numbers it rests on, as (row, price).
    labels: tuple[tuple[float, float], ...]
    #: How far the numbers lie from the line, in pixels.
    error: float
    #: The numbers were moved onto the grid lines they belong to, so the scale is right to the row.
    on_grid: bool = False

    def price_at(self, row: float) -> float:
        value = (row - self.offset) / self.slope
        return float(np.exp(value)) if self.logarithmic else float(value)

    def divided_by(self, factor: float) -> PriceScale:
        """The same scale with every price divided by a factor, for numbers whose decimal point was not read."""
        moved = tuple((row, price / factor) for row, price in self.labels)
        if self.logarithmic:
            return replace(self, offset=self.offset + float(np.log(factor)) * self.slope, labels=moved)
        return replace(self, slope=self.slope * factor, labels=moved)

    def per_pixel(self, row: float) -> float:
        """The price between a row and the next. No reading of the picture can be finer than this."""
        return abs(self.price_at(row) - self.price_at(row + 1))

    @property
    def confidence(self) -> float:
        """From 0 to 1: more numbers on the line, and closer to it, are better."""
        return round(min(1.0, len(self.labels) / 5) * max(0.0, 1 - self.error / 4), 2)


def on_grid_lines(scale: PriceScale, bgr: npt.NDArray[np.uint8], left: int, right: int) -> PriceScale:
    """The scale moved by the distance between its numbers and the grid lines beside them, if the chart has such lines.

    A number is written around its grid line, and by how many rows it is off depends on the program and the font.
    """
    gray = bgr[:, max(0, left) : right].astype(np.int16).sum(axis=2)
    away = []
    for row, _ in scale.labels:
        near = [r for r in range(round(row) - 5, round(row) + 6) if 2 <= r < len(gray) - 2]
        # Over most of the width a grid line is a little lighter or darker than the paper above and below it.
        lines = []
        for r in near:
            above, below = gray[r] - gray[r - 2], gray[r] - gray[r + 2]
            lines.append(max(float(((sign * above > 6) & (sign * below > 6)).mean()) for sign in (1, -1)))
        if lines and max(lines) >= 0.4:
            away.append(near[int(np.argmax(lines))] - row)
    if len(away) < max(2, len(scale.labels) / 2) or float(np.ptp(away)) > 2.0:
        return scale
    by = float(np.median(away))
    labels = tuple((row + by, price) for row, price in scale.labels)
    return replace(scale, offset=scale.offset + by, labels=labels, on_grid=True)


def number_in(text: str) -> float | None:
    """The price a word stands for: 1,220.70 or 62,000 or 93.5K."""
    found = _NUMBER.match(text)
    if found is None:
        return None
    value = float(found.group(1).replace(",", "") + (found.group(2) or "")) * _TIMES[found.group(3)]
    return value if value > 0 else None


def read_scale(
    words: Iterable[Word], upper: int, lower: int, *, leftwards: bool = False, least_sure: float = 0.2
) -> PriceScale | None:
    """The scale beside a chart, or None if no three numbers agree on one.

    The numbers of a scale stand below each other. Of several such columns the nearest one belongs to the chart: the
    first from the left, or from the right if the words come from the left side of the chart.
    """
    margin = 0.35 * (lower - upper)
    numbers = [
        (word, value)
        for word in words
        if (value := number_in(word.text)) is not None
        and word.confidence > least_sure
        and upper - margin <= word.middle <= lower + margin
    ]
    columns: list[list[tuple[Word, float]]] = []
    ends = float("-inf")
    for word, value in sorted(numbers, key=lambda n: n[0].left):
        if word.left >= ends:
            columns.append([])
        columns[-1].append((word, value))
        ends = max(ends, word.left + word.width)
    for column in reversed(columns) if leftwards else columns:
        found = _scale_of(sorted({(word.middle, value) for word, value in column})[:60])
        if found is not None:
            return found
    return None


def _scale_of(points: list[tuple[float, float]]) -> PriceScale | None:
    """The straight or logarithmic scale that most of these numbers agree on."""
    if len(points) < 3:
        return None
    rows, prices = (np.array(column) for column in zip(*points, strict=True))
    best: tuple[int, float, PriceScale] | None = None
    for logarithmic in (False, True):
        values = np.log(prices) if logarithmic else prices
        for i, j in combinations(range(len(points)), 2):
            if rows[j] - rows[i] < 12 or values[j] >= values[i]:
                continue
            slope = (rows[j] - rows[i]) / (values[j] - values[i])
            near = np.abs(rows - (slope * (values - values[i]) + rows[i])) <= 2.0
            if near.sum() < 3 or not _is_a_scale(rows[near], prices[near], logarithmic):
                continue
            slope, offset = np.polyfit(values[near], rows[near], 1)
            error = float(np.abs(rows[near] - slope * values[near] - offset).mean())
            count = int(near.sum())
            # A short piece of a logarithmic scale is almost straight, so it has to be clearly better.
            if best is None or count > best[0] or (count == best[0] and error < best[1] - (0.3 if logarithmic else 0)):
                labels = tuple((float(r), float(p)) for r, p in zip(rows[near], prices[near], strict=True))
                best = (count, error, PriceScale(float(slope), float(offset), logarithmic, labels, error))
    return best[2] if best is not None else None


def _is_a_scale(rows: np.ndarray, prices: np.ndarray, logarithmic: bool) -> bool:
    """Four numbers on one line are no accident. Three are only believed if they stand at even steps."""
    if len({round(float(r)) for r in rows}) < 3:
        return False
    if len(rows) >= 4:
        return True
    steps = np.abs(np.diff(rows))
    even = max(steps) / min(steps)
    return bool(abs(even - round(even)) < 0.08 and (logarithmic or prices.min() > 0))
