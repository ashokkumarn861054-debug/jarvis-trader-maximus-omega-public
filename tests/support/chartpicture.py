"""Draws candle charts with known prices, in the manner of common charting programs."""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from core.contracts.market import CandleSeries

Colour = tuple[int, int, int]


@dataclass(frozen=True)
class Style:
    paper: Colour = (255, 255, 255)
    ink: Colour = (90, 95, 105)
    grid: Colour = (232, 235, 240)
    up: Colour = (8, 153, 129)
    down: Colour = (242, 54, 69)
    #: Rising candles are drawn as outlines.
    hollow: bool = False
    volume: bool = False
    logarithmic: bool = False
    #: Averages drawn over the candles, as (length, colour).
    averages: tuple[tuple[int, Colour], ...] = ()
    #: A band around an average, as (length, standard deviations, colour), with a pale filling.
    band: tuple[int, float, Colour] | None = None
    level_line: bool = False
    title: str = ""
    spacing: float = 11.0
    size: tuple[int, int] = (1280, 720)
    #: How thick thin lines are. Phones and sharp screens draw them two or three pixels wide.
    thin: int = 1
    scale_numbers: bool = True
    #: Factor for the numbers beside the chart, to pretend another price.
    pretend: float = 1.0


LIGHT = Style()
DARK = Style(paper=(19, 23, 34), ink=(178, 181, 190), grid=(30, 34, 45))
CLASSIC = Style(paper=(0, 0, 0), ink=(230, 230, 230), grid=(40, 40, 40), up=(0, 200, 0), down=(220, 0, 0), hollow=True)


@dataclass
class Drawing:
    image: Image.Image
    #: Row of a price.
    row: object = field(repr=False)

    def png(self, form: str = "PNG", **options: int) -> bytes:
        out = io.BytesIO()
        self.image.save(out, form, **options)
        return out.getvalue()

    @property
    def bgr(self) -> np.ndarray:
        return np.asarray(self.image)[:, :, ::-1].copy()


def _nice_step(span: float) -> float:
    rough = span / 7
    power = 10 ** np.floor(np.log10(rough))
    return float(next(m * power for m in (1, 2, 5, 10) if m * power >= rough))


def draw(
    series: CandleSeries, style: Style = LIGHT, *, changed: dict[int, tuple[float, float, float, float]] | None = None
) -> Drawing:
    """The bars of a series, the newest at the right. ``changed`` gives other open, high, low, close to some places."""
    width, height = style.size
    left, right, top, bottom = 20, width - 90, 60, height - 50
    bars = [(c.open, c.high, c.low, c.close) for c in series.candles]
    for place, values in (changed or {}).items():
        bars[place] = values
    prices = np.array(bars)
    change = np.log if style.logarithmic else (lambda v: v)
    low, high = float(change(prices[:, 2].min())), float(change(prices[:, 1].max()))
    pad = (high - low) * 0.06

    def row(price: float) -> float:
        return float(bottom - (change(price) - low + pad) / (high - low + 2 * pad) * (bottom - top))

    image = Image.new("RGB", (width, height), style.paper)
    pen = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=13)
    first, last = float(prices[:, 2].min()), float(prices[:, 1].max())
    step = _nice_step(last - first)
    for k in range(int(np.ceil(first / step)), int(last / step) + 1):
        y = row(k * step)
        pen.line((left, y, right, y), fill=style.grid)
        if style.scale_numbers:
            pen.text((right + 14, y), f"{k * step * style.pretend:,.2f}", fill=style.ink, font=font, anchor="lm")
    if style.title:
        pen.text((left + 6, 16), style.title, fill=style.ink, font=ImageFont.load_default(size=22))

    n = len(bars)
    centre = [right - 24 - (n - 1 - i) * style.spacing for i in range(n)]
    half = max(1, round(style.spacing * 0.34))
    if style.band:
        length, wide, colour = style.band
        closes = prices[:, 3]
        parts = [closes[i - length + 1 : i + 1] for i in range(length - 1, n)]
        edges = [
            [(centre[i + length - 1], row(float(p.mean() + side * wide * p.std()))) for i, p in enumerate(parts)]
            for side in (1, -1)
        ]
        filling = tuple(round(0.1 * c + 0.9 * p) for c, p in zip(colour, style.paper, strict=True))
        pen.polygon([*edges[0], *edges[1][::-1]], fill=filling)
        for edge in edges:
            pen.line(edge, fill=colour, width=2)
    if style.volume:
        volumes = np.array([c.volume for c in series.candles])
        for i, volume in enumerate(volumes):
            colour = style.up if bars[i][3] >= bars[i][0] else style.down
            pale = tuple(round(0.35 * c + 0.65 * p) for c, p in zip(colour, style.paper, strict=True))
            tall = 6 + 80 * volume / volumes.max()
            pen.rectangle((round(centre[i]) - half, bottom - tall, round(centre[i]) + half, bottom), fill=pale)
    for i, (opened, highest, lowest, closed) in enumerate(bars):
        x, rising = round(centre[i]), closed >= opened
        colour = style.up if rising else style.down
        a, b = sorted((round(row(opened)), round(row(closed))))
        beside = (style.thin - 1) // 2, style.thin // 2
        ends = [(row(highest), a), (b, row(lowest))] if style.hollow and rising else [(row(highest), row(lowest))]
        for upper, lower in ends:
            pen.rectangle((x - beside[0], round(upper), x + beside[1], round(lower)), fill=colour)
        if style.hollow and rising:
            pen.rectangle((x - half, a, x + half, b), outline=colour, fill=style.paper, width=style.thin)
        else:
            pen.rectangle((x - half, a, x + half, b), fill=colour)
    for length, colour in style.averages:
        closes = prices[:, 3]
        points = [(centre[i], row(float(closes[i - length + 1 : i + 1].mean()))) for i in range(length - 1, n)]
        pen.line(points, fill=colour, width=2)
    if style.level_line:
        y = round(row(float(prices[-1, 3])))
        for x in range(left, right, 6):
            pen.line((x, y, x + 2, y), fill=style.down)
        pen.rectangle((right + 4, y - 10, width - 6, y + 10), fill=style.down)
        pen.text((right + 14, y), f"{prices[-1, 3] * style.pretend:,.2f}", fill="white", font=font, anchor="lm")
    return Drawing(image, row)
