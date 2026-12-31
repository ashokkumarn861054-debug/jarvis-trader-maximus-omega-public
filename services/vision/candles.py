"""The candles of a chart picture, measured in pixels.

Only what can be seen is read. A place where no candle could be told apart stays empty, and nothing here knows a
price: the scale beside the chart is read in ``services.vision.scale``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

from core.contracts.market import FloatArray

Mask = npt.NDArray[np.bool_]
Boxes = npt.NDArray[np.int64]
#: Fewer candles than this say nothing that could be compared.
FEWEST = 12
#: With at least this many pixels between two candles a line can be followed from one gap to the next.
GAP = 0.9
#: So many distances between the candles are looked at, for each way of finding them.
_MOST_RHYTHMS = 6


@dataclass(frozen=True)
class Pixels:
    """What is green or red in the rows of the chart, kept for a second look at a candle."""

    upper: int
    filled: Mask
    #: The part of it that belongs to lines, because they also run through the gaps between the candles.
    lines: Mask
    #: What has a strong colour that candles do not use, such as an average that hides a part of a candle.
    over: Mask
    #: The width of a candle's body.
    width: float


@dataclass(frozen=True)
class PictureCandles:
    """Evenly spaced places from left to right. Rows count from the top of the picture, so a small row is a high price.

    ``top`` and ``bottom`` are the ends of the wicks, ``first`` and ``last`` the open and the close. All four are NaN
    where no candle was seen.
    """

    x: FloatArray
    top: FloatArray
    bottom: FloatArray
    first: FloatArray
    last: FloatArray
    spacing: float
    #: Where the next chart in the same picture starts, or the right edge.
    ends_at: int
    other_charts: int
    #: Something else in green or red lies at the candle, such as the last price or a label, so its ends are not sure.
    doubtful: Mask
    #: The candles touch each other and such a thing lies a few places away, so it may hide at this candle too.
    beside: Mask
    pixels: Pixels = field(repr=False)
    #: How well the candles stand out, from 0 to 1. Little means grain, blur, or a wrong distance between them.
    clear: float

    @property
    def seen(self) -> Mask:
        return np.isfinite(self.top)

    @property
    def share_seen(self) -> float:
        return float(self.seen.mean()) if len(self.x) else 0.0

    @property
    def box(self) -> tuple[int, int, int, int]:
        """Left, upper, right, and lower edge of the candles."""
        half = self.spacing / 2
        return (
            round(float(self.x[0]) - half), int(np.nanmin(self.top)),
            round(float(self.x[-1]) + half), int(np.nanmax(self.bottom)),
        )  # fmt: skip


def _by_colour(bgr: npt.NDArray[np.uint8]) -> tuple[Mask, Mask, Mask]:
    """Which pixels are green, which are red, and which of both have a strong color.

    Volume bars are drawn half transparent, so their color is weaker than that of the candles.
    """
    hue = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)[..., 0]
    strength = bgr.max(axis=2).astype(np.int64) - bgr.min(axis=2)
    green = (hue >= 35) & (hue <= 95) & (strength >= 30)
    red = ((hue <= 8) | (hue >= 168)) & (strength >= 30)
    strong = np.zeros_like(green)
    for colour in (green, red):
        if colour.any():
            full = float(np.percentile(strength[colour], 92))
            strong |= colour & (strength >= 0.6 * full)
    return green, red, strong


def _other_colours(bgr: npt.NDArray[np.uint8]) -> Mask:
    hue = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)[..., 0]
    strong = bgr.max(axis=2).astype(np.int64) - bgr.min(axis=2) >= 60
    return np.asarray(strong & (((hue >= 9) & (hue <= 34)) | ((hue >= 96) & (hue <= 167))), dtype=bool)


def _without_long_lines(mask: Mask) -> Mask:
    """Without lines across the chart and without filled boxes, such as buttons and price labels."""
    length = max(40, mask.shape[1] // 25)
    long = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((1, length), np.uint8))
    left = mask.copy()
    _, labels, stats, _ = cv2.connectedComponentsWithStats(long, connectivity=8)
    full = []
    for i, (x, y, width, height, area) in enumerate(stats[1:], start=1):
        box = np.s_[y : y + height, x : x + width]
        if height <= 3:
            left[box] &= labels[box] != i
        elif area >= 0.9 * width * height:
            left[box] = False
        if area >= 0.6 * width * height:
            full.append((x, y, width, height))
    # The words on a filled box part it into an upper and a lower strip. They go with it, and so do its rounded edges.
    for x, y, width, height in full:
        for other_x, other_y, other_width, other_height in full:
            if 0 < other_y - y - height <= 48 and abs(other_x - x) <= 2 and abs(other_width - width) <= 4:
                left[max(0, y - 1) : other_y + other_height + 1, max(0, x - 3) : x + width + 3] = False
    return left


def _pieces(mask: Mask) -> Boxes:
    """Left, top, width, and height of every connected piece that is tall enough for a candle."""
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=4)
    boxes = stats[1:, :4].astype(np.int64)
    kept: Boxes = boxes[(boxes[:, 3] >= 4) & (boxes[:, 3] <= 0.9 * mask.shape[0])]
    return kept


def _apart(boxes: Boxes, axis: int, gap: float) -> list[Boxes]:
    """Split where nothing lies over a stretch of ``gap`` pixels."""
    order = boxes[np.argsort(boxes[:, axis])]
    ends = np.maximum.accumulate(order[:, axis] + order[:, axis + 2])
    cuts = np.flatnonzero(order[1:, axis] - ends[:-1] > gap) + 1
    return np.split(order, cuts)


def _candles_only(boxes: Boxes) -> Mask:
    """Which pieces do not stand on one common line. Bars that do are volume or an oscillator, not candles."""
    keep = np.ones(len(boxes), dtype=bool)
    for edge in (boxes[:, 1], boxes[:, 1] + boxes[:, 3]):
        counts = np.bincount(edge)
        near = np.convolve(counts, [1, 1, 1], "same")
        row = int(near.argmax())
        if near[row] >= max(8, 0.25 * len(boxes)):
            keep &= np.abs(edge - row) > 1
    return keep


@dataclass(frozen=True)
class _Rhythm:
    spacing: float
    start: float
    #: How regular the places are, from 0 to 1.
    score: float
    #: Places where something stands.
    filled: int = 0
    #: How much more alike the two halves of the places are than those of what lies between them, from 0 to 1.
    clear: float = 0.0


def _rhythms(centres: FloatArray, weights: FloatArray) -> list[_Rhythm]:
    """The even distances at which much of the weight lies, the most regular first."""
    length = float(np.ptp(centres)) if len(centres) else 0.0
    if len(centres) < FEWEST or length < 40:
        return []
    weights = np.minimum(weights, np.percentile(weights, 90)).astype(np.float64)
    rates = np.arange(max(1 / 90, 3 / length), 0.4, 1 / (8 * length))
    waves = np.exp(2j * np.pi * np.outer(rates, centres)) @ weights / weights.sum()
    score = np.abs(waves)
    around = np.pad(score, 1, constant_values=-1.0)
    peaks = np.flatnonzero((score >= around[:-2]) & (score > around[2:]) & (score >= 0.6 * score.max()))
    found = []
    # What is even at one distance is just as even at every whole part of it, so of like ones the long go first.
    order = np.lexsort((rates[peaks], -np.round(score[peaks], 1)))
    for best in peaks[order][:_MOST_RHYTHMS]:
        spacing = float(1 / rates[best])
        start = float(np.angle(waves[best]) / (2 * np.pi) * spacing)
        steps = np.round((centres - start) / spacing)
        near = np.abs(centres - start - steps * spacing) < 0.25 * spacing
        if near.sum() >= FEWEST and len(set(steps[near])) > 2:
            spacing, start = (float(v) for v in np.polyfit(steps[near], centres[near], 1, w=np.sqrt(weights[near])))
        steps = np.round((centres - start) / spacing)
        near = np.abs(centres - start - steps * spacing) < 0.25 * spacing
        found.append(_Rhythm(spacing, start, float(score[best]), len(set(steps[near]))))
    return found


def _evenness(view: Mask, spacing: float, start: float) -> float:
    """How far the left and the right half of what stands at each place are alike, from 0 to 1."""
    half = int(spacing / 2)
    first, last = (int(np.ceil((edge - start) / spacing)) for edge in (0, view.shape[1]))
    if half < 1 or last - first < FEWEST:
        return 0.0
    middles = np.round(2 * (start + np.arange(first, last) * spacing)).astype(np.int64)[:, None]
    aside = np.arange(half)
    wide = np.pad(view, ((0, 0), (half + 2, half + 2)))
    apart, whole = [], []
    for shift in (-1, 0, 1):  # In half pixels, because a candle is drawn on whole ones.
        left, right = (middles + shift - 1) // 2 - aside, (middles + shift + 2) // 2 + aside
        one, other = (wide[:, np.clip(side + half + 2, 0, wide.shape[1] - 1)] for side in (left, right))
        apart.append((one ^ other).sum(axis=(0, 2)))
        whole.append((one | other).sum(axis=(0, 2)))
    unlike, both = np.array(apart, dtype=np.float64), np.array(whole, dtype=np.float64)
    best = (unlike / np.maximum(both, 1)).argmin(axis=0), np.arange(unlike.shape[1])
    return 1.0 - float(unlike[best].sum() / max(1.0, both[best].sum()))


def _clearest(view: Mask, found: list[_Rhythm], left: int) -> _Rhythm | None:
    """The distance at which the places look most like candles.

    A candle has two like halves, and half a distance further the halves belong to two different candles. At a wrong
    distance the one is less so, or the other more.
    """

    def judged(rhythm: _Rhythm) -> _Rhythm:
        here, between = rhythm.start, rhythm.start + rhythm.spacing / 2
        even = [_evenness(view, rhythm.spacing, start - left) for start in (here, between)]
        # Two candles that touch are one piece with its middle between them.
        return replace(rhythm, start=here if even[0] >= even[1] else between, clear=abs(even[0] - even[1]))

    likely = sorted(map(judged, found), key=lambda r: -r.clear)
    # Pieces of two or three candles show only a part of the right distance.
    likely += [
        judged(_Rhythm(r.spacing * halves / 2, r.start + aside * r.spacing / 2, r.score, round(2 * r.filled / halves)))
        for r in likely[:3]
        for halves, places in ((3, 3), (4, 2), (6, 3))
        for aside in range(places)
    ]
    # In an enlarged picture the points themselves are even as well, at a very short distance.
    enough = 0.85 * max((r.clear for r in likely), default=0.0)
    return max((r for r in likely if r.clear >= enough), key=lambda r: (round(r.spacing, 1), r.clear), default=None)


def _wick_columns(mask: Mask, box: tuple[int, int, int, int]) -> tuple[FloatArray, FloatArray]:
    """Columns where thin upright lines stand, and how many rows they fill. Bodies may touch, wicks do not."""
    left, top, right, bottom = box
    part = np.pad(mask[top:bottom, left:right], ((0, 0), (1, 1))).astype(np.int8)
    steps = np.diff(part, axis=1)
    starts, ends = np.nonzero(steps == 1)[1], np.nonzero(steps == -1)[1]
    thin = ends - starts <= 3
    middles, rows = np.unique(starts[thin] + ends[thin] - 1, return_counts=True)
    enough = rows >= 3
    return left + middles[enough] / 2, rows[enough].astype(np.float64)


def _runs(rows: Mask, bridge: int, shortest: int = 2) -> list[tuple[int, int]]:
    """First and last row of every run, over gaps of at most ``bridge`` rows. The longest come first."""
    found = np.flatnonzero(rows)
    parts = np.split(found, np.flatnonzero(np.diff(found) > bridge + 1) + 1) if len(found) else []
    runs = [(int(part[0]), int(part[-1])) for part in parts if part[-1] - part[0] + 1 >= shortest]
    return sorted(runs, key=lambda r: r[0] - r[1])[:5]


def _path(places: list[list[tuple[int, int]]]) -> list[tuple[int, int] | None]:
    """One run for each place, so that the line through them jumps as little as possible.

    Words, arrows, and labels in a chart have the colors of candles, but they are not where the price was. A place
    with nothing near the others stays empty. A real gap in the price is one jump, and words are two.
    """
    longest = [runs[0] for runs in places if runs]
    middles = np.array([(a + b) / 2 for a, b in longest])
    unit = float(np.median(np.abs(np.diff(middles)))) + float(np.median([b - a + 1 for a, b in longest]))
    tallest = float(np.percentile([b - a + 1 for a, b in longest], 75))
    best: list[list[tuple[float, tuple[int, int] | None]]] = []
    for i, runs in enumerate(places):
        row: list[tuple[float, tuple[int, int] | None]] = []
        for top, bottom in runs:
            gain = 2.0 + min(1.0, (bottom - top + 1) / tallest)
            total, before = gain, None
            for back in range(1, min(i, 12) + 1):
                for j, (value, _) in enumerate(best[i - back]):
                    a, b = places[i - back][j]
                    jump = max(0, top - b, a - bottom) / unit
                    score = value + gain - jump - 0.4 * (back - 1)
                    if score > total:
                        total, before = score, (i - back, j)
            row.append((total, before))
        best.append(row)
    chosen: list[tuple[int, int] | None] = [None] * len(places)
    at = max(((i, j) for i, row in enumerate(best) for j in range(len(row))), key=lambda ij: best[ij[0]][ij[1]][0])
    step: tuple[int, int] | None = at
    while step is not None:
        chosen[step[0]] = places[step[0]][step[1]]
        step = best[step[0]][step[1]][1]
    return chosen


@dataclass(frozen=True)
class _Chart:
    bars: Boxes
    #: Pieces that are not candles, such as volume.
    rest: Boxes
    rhythm: _Rhythm

    @property
    def edges(self) -> tuple[int, int, int, int]:
        bars = self.bars
        return (
            int(bars[:, 0].min()), int(bars[:, 1].min()),
            int((bars[:, 0] + bars[:, 2]).max()), int((bars[:, 1] + bars[:, 3]).max()),
        )  # fmt: skip


def _charts(mask: Mask) -> list[_Chart]:
    """Every group of evenly spaced candles, the main one first."""
    height, width = mask.shape
    parts = [_pieces(mask)]
    for axis in (0, 1, 0):
        parts = [
            piece
            for part in parts
            if len(part)
            for piece in _apart(part, axis, 0.12 * height if axis else max(0.02 * width, 6 * np.median(part[:, 2])))
        ]
    charts = []
    for part in parts:
        keep = _candles_only(part) if len(part) >= FEWEST else np.ones(len(part), dtype=bool)
        if not keep.any():
            continue
        bars = part[keep]
        whole = _Chart(bars, part[~keep], _Rhythm(1.0, 0.0, 0.0))
        left, top, right, bottom = whole.edges
        # Candles that touch are one piece, whose middle is not where a candle stands. Their wicks still tell.
        usual = int(np.convolve(np.bincount(bars[:, 2]), [1, 1, 1], "same").argmax())
        single = bars[bars[:, 2] <= 1.35 * usual + 1]
        found = _rhythms(*_wick_columns(mask, whole.edges)) + _rhythms(
            single[:, 0] + (single[:, 2] - 1) / 2, single[:, 3].astype(np.float64)
        )
        every = max(1, (bottom - top) // 400)
        rhythm = _clearest(
            mask[top:bottom:every, left:right], [r for r in found if r.score >= 0.4 and r.spacing >= 3], left
        )
        if rhythm is not None:
            charts.append(_Chart(bars, part[~keep], rhythm))
    charts.sort(key=lambda c: -c.rhythm.filled)
    # Of charts of about the same size the one on the left comes first, as in reading.
    first = min(
        (c for c in charts if c.rhythm.filled >= 0.8 * charts[0].rhythm.filled), key=lambda c: c.edges[0], default=None
    )
    return [c for c in charts if c is first] + [c for c in charts if c is not first]


def read_candles(bgr: npt.NDArray[np.uint8]) -> PictureCandles | None:
    """The candles of the largest chart in the picture, or None if no evenly spaced green and red candles are there."""
    green, red, strong = _by_colour(bgr)
    strong = _without_long_lines(strong)
    charts = _charts(strong)
    if not charts:
        return None
    chart = charts[0]
    left_edge, upper, right_edge, lower = chart.edges
    spacing, start = chart.rhythm.spacing, chart.rhythm.start
    others = [c for c in charts[1:] if c.rhythm.score >= 0.5 and c.rhythm.filled >= max(20, 0.4 * chart.rhythm.filled)]
    ends_at = min((c.edges[0] for c in others if c.edges[0] >= right_edge), default=bgr.shape[1])
    steps = np.arange(
        np.ceil((left_edge - start) / spacing - 0.25), np.floor((right_edge - start) / spacing + 0.25) + 1
    )
    x = start + steps * spacing
    if len(x) < FEWEST:
        return None
    room = max(10, bgr.shape[0] // 12)  # The pale ends of the outermost wicks lie beyond the pieces.
    upper, lower = max(0, upper - room), min(bgr.shape[0], lower + room)
    view = strong.copy()
    for left, first_row, wide, high in chart.rest:
        view[first_row : first_row + high, left : left + wide] = False
    view = view[upper:lower]
    pale = (green | red)[upper:lower]
    view[_level_lines(view, x, spacing)] = False

    width = _body_width(view, x, spacing)
    if width < 0.25 * spacing:
        return None  # Nobody draws candles that far apart: the distance between them was not found.
    lines = _lines_between(view, x, spacing, width)
    whole_pale, view, pale = pale, view & ~lines, pale & ~lines
    bridge = max(3, round(0.6 * width))
    # Half a pixel is left out on each side, because the next candle may begin there.
    reach = max(1.0, spacing / 2 - 0.5)
    edges = [
        (max(0, int(np.ceil(centre - reach - 0.01))), min(bgr.shape[1], int(np.floor(centre + reach + 0.01)) + 1))
        for centre in x
    ]
    runs = [_runs(np.asarray(view[:, a:b].any(axis=1), dtype=bool), bridge) if b > a else [] for a, b in edges]
    if sum(bool(r) for r in runs) < FEWEST:
        return None
    floor = _floor(pale, edges)
    top, bottom, first, last = (np.full(len(x), np.nan) for _ in range(4))
    path = _path(runs)
    for i, run in enumerate(path):
        if run is None:
            continue
        left, right = edges[i]
        slot = view[:, left:right]
        high, low = _wicks(pale[:, left:right], run, width, floor)
        rows = slot[run[0] : run[1] + 1]
        cells = np.where(rows, np.arange(rows.shape[1]), -1).max(axis=1)
        begins = np.where(rows, np.arange(rows.shape[1]), rows.shape[1]).min(axis=1)
        wide = np.flatnonzero(cells - begins + 1 >= max(2.0, 0.6 * width))
        body = (run[0] + int(wide[0]), run[0] + int(wide[-1])) if len(wide) else ((run[0] + run[1]) // 2,) * 2
        area = np.s_[upper + run[0] : upper + run[1] + 1, left:right]
        rising = int((green[area] & slot[run[0] : run[1] + 1]).sum()) >= int(
            (red[area] & slot[run[0] : run[1] + 1]).sum()
        )
        top[i], bottom[i] = upper + high, upper + low
        first[i], last[i] = (upper + body[1], upper + body[0]) if rising else (upper + body[0], upper + body[1])
    inside = _without_stragglers(np.isfinite(top))
    if inside.stop - inside.start < FEWEST:
        return None
    doubtful = _beside_lines(view, edges, path, spacing, 0)
    # Where candles touch each other, a line in their colour cannot be followed from gap to gap.
    beside = _beside_lines(view, edges, path, spacing, 4) if spacing - width < GAP else np.zeros(len(x), dtype=bool)
    ends = np.stack([top, bottom, first, last]) - upper
    doubtful |= (np.abs(ends[:, :, None] - _level_lines(pale, x, spacing)) <= 3).any(axis=(0, 2))
    return PictureCandles(
        x[inside], top[inside], bottom[inside], first[inside], last[inside], spacing, ends_at, len(others),
        doubtful[inside], beside[inside], Pixels(upper, whole_pale, lines, _other_colours(bgr[upper:lower]), width),
        chart.rhythm.clear,
    )  # fmt: skip


def _beside_lines(
    view: Mask, edges: list[tuple[int, int]], path: list[tuple[int, int] | None], spacing: float, around: int
) -> Mask:
    """The candles near which something that is no candle stands, at the same place or `around` places away."""
    others = []
    for (a, b), chosen in zip(edges, path, strict=True):
        found = _runs(np.asarray(view[:, a:b].any(axis=1), dtype=bool), 1, 1) if b > a else []
        others.append([r for r in found if chosen is None or r[1] < chosen[0] - 1 or r[0] > chosen[1] + 1])
    out = np.zeros(len(path), dtype=bool)
    for i, run in enumerate(path):
        for j in range(max(0, i - around), min(len(path), i + around + 1)):
            room = 3 + abs(i - j) * 1.5 * spacing
            out[i] |= run is not None and any(p - room <= run[1] and q + room >= run[0] for p, q in others[j])
    return out


def _level_lines(view: Mask, x: FloatArray, spacing: float) -> npt.NDArray[np.int64]:
    """Rows of lines across the chart. They also fill the space between the candles, and the candles do not."""
    between = np.round(x[:-1] + spacing / 2).astype(np.int64)
    between = between[(between >= 0) & (between < view.shape[1])]
    filled = view[:, between].mean(axis=1)
    if len(filled) < 9:
        return np.zeros(0, dtype=np.int64)
    around = np.maximum(np.roll(filled, 4), np.roll(filled, -4))
    return np.flatnonzero((filled >= 0.15) & (filled > 2 * around))


def _body_width(view: Mask, x: FloatArray, spacing: float) -> float:
    """The most common width of what stands at the places of the candles. Thin ends and lines are left out."""
    half = int(spacing / 2 + 0.5)
    columns = np.round(x).astype(np.int64)[:, None] + np.arange(-half, half + 1)
    inside = (columns >= 0) & (columns < view.shape[1])
    filled = view[:, np.clip(columns, 0, view.shape[1] - 1)] & inside
    ends = filled.argmax(axis=2) + filled[:, :, ::-1].argmax(axis=2)
    counts = np.bincount((filled.shape[2] - ends)[filled.any(axis=2)], minlength=4)
    least = 3 if counts[3:].sum() >= len(x) else 1
    return min(float(least + int(counts[least:].argmax())), spacing)


def _lines_between(view: Mask, x: FloatArray, spacing: float, width: float) -> Mask:
    """The pixels of lines in the color of the candles, such as a band around the price.

    Such a line also fills the gaps between the candles, where nothing else is. From one gap to the next it is almost
    straight and turns only at the middle of the candle, so its place behind or before the candle is known.
    """
    out = np.zeros_like(view)
    if spacing - width < GAP or len(x) < 3:
        return out  # The candles touch each other, so there are no gaps to look into.
    # Here and below a thousandth of a pixel more must not lead to the next column or row.
    middle = np.clip(np.round(x[:-1] + spacing / 2, 1), 0, view.shape[1] - 1)
    either = np.stack([np.floor(middle), np.ceil(middle)]).astype(np.int64)
    gaps = np.where(view[:, either[0]].sum(axis=0) <= view[:, either[1]].sum(axis=0), either[0], either[1])
    runs = [[r for r in _runs(view[:, gap], 0, 1) if r[1] - r[0] < 4 * spacing] for gap in gaps]
    aside = int((spacing - width) / 2 - 0.5)  # So far a gap reaches to both sides of its middle.
    slopes = [[_slope(view, int(gap), run, aside) for run in found] for gap, found in zip(gaps, runs, strict=True)]
    for i in range(1, len(gaps)):
        columns = np.arange(gaps[i - 1], gaps[i] + 1)
        for run, slope in zip(runs[i - 1], slopes[i - 1], strict=True):
            if not runs[i]:
                continue
            place = min(range(len(runs[i])), key=lambda j: abs(sum(runs[i][j]) - sum(run)))
            other, turned = runs[i][place], slopes[i][place]
            here, there = (run[0] + run[1]) / 2, (other[0] + other[1]) / 2
            # A line that fills only a few rows of a gap is not steep, so it cannot be far away at the next one.
            if abs(there - here) > 1.3 * (max(run[1] - run[0], other[1] - other[0]) + 1) * spacing + 3:
                continue
            guesses = [] if slope is None else [here + slope * (x[i] - columns[0])]
            guesses += [] if turned is None else [there - turned * (columns[-1] - x[i])]
            turn = float(np.mean(guesses)) if guesses else (here + there) / 2
            rows = np.interp(columns, [columns[0], x[i], columns[-1]], [here, turn, there])
            half = np.interp(columns, [columns[0], columns[-1]], [run[1] - run[0], other[1] - other[0]]) / 2
            upper, lower = np.floor(np.round(rows - half, 2)), np.ceil(np.round(rows + half, 2))
            for column, top, bottom in zip(columns, upper, lower, strict=True):
                out[max(0, int(top) - 1) : int(bottom) + 2, column] = True
    return out


def _slope(view: Mask, gap: int, run: tuple[int, int], aside: int) -> float | None:
    """How many rows a line falls from one column to the next where it crosses a gap, if the gap is wide enough."""
    for step in range(min(aside, gap, view.shape[1] - 1 - gap), 0, -1):
        middles = []
        for column in (gap - step, gap + step):
            near = min(_runs(view[:, column], 0, 1), key=lambda r: abs(sum(r) - sum(run)), default=None)
            if near is not None and abs(sum(near) - sum(run)) / 2 <= (run[1] - run[0] + 1) * step + 2:
                middles.append((near[0] + near[1]) / 2)
        if len(middles) == 2:
            return (middles[1] - middles[0]) / (2 * step)
    return None


def _floor(pale: Mask, edges: list[tuple[int, int]]) -> int:
    """The row on which the pale volume bars stand, or one below the picture if there are none."""
    ends = np.zeros(len(pale) + 1, dtype=np.int64)
    for a, b in edges:
        filled = np.append(pale[:, a:b].any(axis=1), False)
        ends[1:] += filled[:-1] & ~filled[1:]
    row = int(ends.argmax())
    return row - 1 if ends[row] >= 0.3 * len(edges) else len(pale)


def _wicks(pale: Mask, run: tuple[int, int], width: float, floor: int) -> tuple[int, int]:
    """Follow thin, pale rows above and below. A thin line loses color when a picture is scaled."""
    thin = pale.sum(axis=1)
    inner = pale[:, pale.shape[1] // 4 : max(pale.shape[1] // 4 + 1, -(-3 * pale.shape[1] // 4))]
    middle = np.asarray(inner.any(axis=1), dtype=bool)
    narrow = middle & (thin <= max(3.0, 0.65 * width))
    ends = []
    for start, step in ((run[0], -1), (run[1], 1)):
        end = start
        # Compression smears the edge of the body over a row or two before the thin line begins.
        for first in range(start + step, start + 4 * step, step):
            row = first
            while 0 <= row < len(narrow) and narrow[row]:
                row += step
            if row != first:
                end = row - step
                break
            if not (0 <= first < len(middle) and middle[first]):
                break
        ends.append(end)
    high, low = ends
    return high, low if low < floor - 1 else run[1]


def _without_stragglers(seen: Mask) -> slice:
    """The places from the first to the last candle, without one or two that stand apart, such as a price label."""
    found = np.flatnonzero(seen)
    groups = np.split(found, np.flatnonzero(np.diff(found) > 3) + 1)
    while len(groups) > 1 and len(groups[0]) <= 2:
        groups.pop(0)
    while len(groups) > 1 and len(groups[-1]) <= 2:
        groups.pop()
    return slice(int(groups[0][0]), int(groups[-1][-1]) + 1)


# Lines over the candles ------------------------------------------------------------------------------------

#: A line has to run over this share of the chart. An average of 50 bars starts 50 bars late.
LINE_SHARE = 0.4
#: Ranges of the colour wheel (0 to 180) that candles do not use.
_LINE_COLOURS = {"orange": (9, 24), "yellow": (25, 34), "blue": (96, 130), "purple": (131, 150), "pink": (151, 167)}


@dataclass(frozen=True)
class PictureLine:
    """A line that runs along with the price, such as a moving average."""

    colour: str
    #: The row at each place of the candles, NaN where the line was not seen.
    rows: FloatArray


def read_lines(bgr: npt.NDArray[np.uint8], candles: PictureCandles) -> list[PictureLine]:
    """Colored lines that follow the chart over most of its width. Level lines and words are left out."""
    _, upper, _, lower = candles.box
    margin = max(8, (lower - upper) // 3)
    first, last = max(0, upper - margin), min(bgr.shape[0], lower + margin)
    part = bgr[first:last]
    hue = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)[..., 0]
    strength = part.max(axis=2).astype(np.int64) - part.min(axis=2)
    columns = np.clip(np.round(candles.x), 1, bgr.shape[1] - 2).astype(np.int64)
    left, right = int(columns[0]), int(columns[-1]) + 1
    found = []
    for colour, (low, high) in _LINE_COLOURS.items():
        mask: Mask = np.asarray((hue >= low) & (hue <= high) & (strength >= 60), dtype=bool)
        mask[mask[:, left:right].mean(axis=1) >= 0.5] = False
        near = mask | np.roll(mask, 1, axis=1) | np.roll(mask, -1, axis=1)
        places = [_runs(np.asarray(near[:, x], dtype=bool), 1, 1) for x in columns]
        if sum(bool(runs) for runs in places) < LINE_SHARE * len(columns):
            continue
        rows = np.array([np.nan if run is None else first + (run[0] + run[1]) / 2 for run in _path(places)])
        seen = rows[np.isfinite(rows)]
        beside = max(4, 0.15 * (lower - upper))  # What runs further away belongs to another panel, such as the RSI.
        inside = (seen >= upper - beside) & (seen <= lower + beside)
        if len(seen) >= LINE_SHARE * len(rows) and inside.mean() >= 0.5:
            found.append(PictureLine(colour, rows))
    return found


def as_dict(found: PictureCandles) -> dict[str, Any]:
    left, upper, right, lower = found.box
    return {
        "candles": int(found.seen.sum()),
        "places": len(found.x),
        "share_read": round(found.share_seen, 3),
        "spacing_px": round(found.spacing, 2),
        "area": [left, upper, right, lower],
        "other_charts": found.other_charts,
    }
