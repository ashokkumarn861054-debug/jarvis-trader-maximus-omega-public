"""Draws what was read from a chart picture onto a copy of it, so that a person can see whether it was read rightly."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import cv2
import numpy as np

from core.exceptions import ImageValidationError
from services.vision.reading import ChartReading

_FRAME, _END, _LABEL, _SUPPORT, _RESISTANCE = (
    (248, 189, 56), (255, 120, 40), (11, 158, 245), (129, 185, 16), (94, 63, 244),
)  # fmt: skip


def _words(canvas: np.ndarray, text: str, x: int, y: int, colour: tuple[int, int, int], size: float) -> None:
    """Words on a dark strip, readable on any chart."""
    (width, height), below = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, size, 1)
    x, y = max(2, min(x, canvas.shape[1] - width - 6)), max(height + 4, min(y, canvas.shape[0] - below - 4))
    cv2.rectangle(canvas, (x - 3, y - height - 4), (x + width + 3, y + below + 1), (23, 15, 12), -1)
    cv2.putText(canvas, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, colour, 1, cv2.LINE_AA)


def render_annotated_chart(bgr: np.ndarray, reading: ChartReading, zones: Sequence[dict[str, Any]]) -> bytes:
    canvas = bgr.copy()
    size = max(0.42, min(0.9, bgr.shape[1] / 3_000))
    thick = 2 if bgr.shape[1] > 1_800 else 1
    candles = reading.candles
    if candles is None:
        _words(canvas, "No candles could be told apart in this picture.", 10, 24, _FRAME, size)
    else:
        left, upper, right, lower = candles.box
        for zone in zones:
            first, last = zone["rows"]
            colour = _SUPPORT if zone["kind"] == "support" else _RESISTANCE
            band = canvas[max(0, first) : max(0, last) + 1, left:right]
            band[:] = (band * 0.72 + np.array(colour) * 0.28).astype(np.uint8)
        for x, top, bottom in zip(candles.x, candles.top, candles.bottom, strict=True):
            if np.isfinite(top):
                for row in (int(top) - 2, int(bottom) + 2):
                    cv2.line(canvas, (round(float(x)) - 1, row), (round(float(x)) + 1, row), _END, thick)
        cv2.rectangle(canvas, (left - 3, upper - 6), (right + 3, lower + 6), _FRAME, thick)
        for place, _price in reading.scale.labels if reading.scale else ():
            cv2.circle(canvas, (min(right + 12, canvas.shape[1] - 4), round(place)), 3 * thick, _LABEL, -1)
        for zone in zones:
            colour = _SUPPORT if zone["kind"] == "support" else _RESISTANCE
            price = f" {zone['low']:,.2f} to {zone['high']:,.2f}" if zone["has_price"] else ""
            _words(canvas, f"{zone['kind'].capitalize()}{price}", left + 6, zone["rows"][0] - 4, colour, size)
        read = f"{int(candles.seen.sum())} of {len(candles.x)} candles read"
        numbers = f", {len(reading.scale.labels)} numbers on the scale" if reading.scale else ", no price scale"
        _words(canvas, read + numbers, left, upper - 14, _FRAME, size)
    made, png = cv2.imencode(".png", canvas)
    if not made:
        raise ImageValidationError("The drawing could not be made.")
    return png.tobytes()
