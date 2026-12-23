"""Evidence-backed visual chart annotator using OpenCV."""

from __future__ import annotations

import cv2
import numpy as np

from core.contracts.schemas import VisualChartElements


def render_annotated_chart(bgr: np.ndarray, elements: VisualChartElements) -> bytes:
    """Draw detected chart region, price/time axes, and visual telemetry onto a PNG copy."""
    canvas = bgr.copy()
    cx1, cy1, cx2, cy2 = elements.chart_bbox
    cv2.rectangle(canvas, (cx1, cy1), (cx2, cy2), (56, 189, 248), 2)
    cv2.putText(
        canvas,
        f"CHART ROI ({elements.chart_type_guess}, ~{elements.estimated_candle_count} candles)",
        (cx1 + 8, max(22, cy1 + 20)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (56, 189, 248),
        1,
        cv2.LINE_AA,
    )

    if elements.price_axis_bbox:
        px1, py1, px2, py2 = elements.price_axis_bbox
        cv2.rectangle(canvas, (px1, py1), (px2 - 1, py2), (245, 158, 11), 1)
        cv2.putText(
            canvas,
            "OCR AXIS",
            (px1 + 4, max(20, py1 + 18)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (245, 158, 11),
            1,
            cv2.LINE_AA,
        )

    if elements.time_axis_bbox:
        tx1, ty1, tx2, ty2 = elements.time_axis_bbox
        cv2.rectangle(canvas, (tx1, ty1), (tx2, ty2 - 1), (148, 163, 184), 1)

    badge = (
        f"JARVIS VISION | H-Lines:{elements.detected_horizontal_lines} "
        f"Trendlines:{elements.detected_trendlines} | VISUAL ESTIMATE ONLY"
    )
    cv2.rectangle(canvas, (0, 0), (canvas.shape[1], 26), (15, 23, 42), -1)
    cv2.putText(
        canvas,
        badge,
        (10, 18),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (226, 232, 240),
        1,
        cv2.LINE_AA,
    )

    ok, encoded = cv2.imencode(".png", canvas)
    if not ok:
        raise RuntimeError("Failed to encode annotated PNG image.")
    return encoded.tobytes()
