"""Draws the price bars as a plain chart for the member that reads pictures.

The picture comes from the same bars as the evidence. It adds a second way of looking, not a second source.
"""

from __future__ import annotations

import io

from PIL import Image, ImageDraw, ImageFont

from core.contracts.market import CandleSeries
from core.contracts.vocabulary import source_name
from services.agents.tools import has_range

_SIZE = (1120, 640)
_BARS = 120
_LEFT, _RIGHT, _TOP, _PRICES, _BOTTOM = 14, 1030, 40, 470, 610


def chart(series: CandleSeries, precision: int) -> bytes:
    """The newest bars as candles with volume below, as a PNG."""
    bars = series.tail(_BARS).candles
    image = Image.new("RGB", _SIZE, "#ffffff")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(15)
    low, high = min(b.low for b in bars), max(b.high for b in bars)
    span = (high - low) or max(abs(high), 1.0) * 0.01
    low, high = low - span * 0.04, high + span * 0.04
    step = (_RIGHT - _LEFT) / len(bars)

    def y(price: float) -> float:
        return _PRICES - (price - low) / (high - low) * (_PRICES - _TOP)

    until = f"{bars[-1].timestamp:%Y-%m-%d %H:%M} UTC"
    title = f"{series.symbol}  {series.timeframe.value} bars  {source_name(series.source)}  to {until}"
    draw.text((_LEFT, 12), title, fill="#111111", font=font)
    for n in range(6):
        price = low + (high - low) * n / 5
        draw.line((_LEFT, y(price), _RIGHT, y(price)), fill="#e2e6ec")
        draw.text((_RIGHT + 8, y(price) - 9), f"{price:,.{precision}f}", fill="#444444", font=font)
    most = max((b.volume for b in bars), default=0.0) if series.has_volume else 0.0
    if not has_range(series):
        # A source with one price for each day gives a line, because a candle would show a range that nobody reported.
        line = [(_LEFT + (n + 0.5) * step, y(b.close)) for n, b in enumerate(bars)]
        draw.line(line, fill="#1f5fbf", width=2)
        bars = ()
    for n, bar in enumerate(bars):
        middle, half = _LEFT + (n + 0.5) * step, max(1.0, step * 0.33)
        colour = "#0a7d4f" if bar.close >= bar.open else "#c0273a"
        draw.line((middle, y(bar.high), middle, y(bar.low)), fill=colour)
        top, bottom = sorted((y(bar.open), y(bar.close)))
        draw.rectangle((middle - half, top, middle + half, max(bottom, top + 1)), fill=colour)
        if most > 0:
            tall = bar.volume / most * (_BOTTOM - _PRICES - 26)
            draw.rectangle((middle - half, _BOTTOM - tall, middle + half, _BOTTOM), fill="#9fb0c6")
    draw.text((_LEFT, _BOTTOM + 6), "Volume" if most > 0 else "No volume from this source", fill="#444444", font=font)
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()
