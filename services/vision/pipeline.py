"""Chart screenshots: checked, stored encrypted, and described. A picture is never treated as price data."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from core.contracts.schemas import ImageQualityReport, VisualChartElements
from core.exceptions import ImageValidationError
from core.security.crypto import (
    decrypt_aes_256_gcm,
    encrypt_aes_256_gcm,
    sha256_bytes,
)
from core.security.guards import detect_mime_from_magic, safe_join_path


class VisionPipeline:
    """Validates, stores (encrypted), preprocesses, and inspects trading chart screenshots."""

    def __init__(
        self,
        storage_dir: Path,
        encryption_key: bytes,
        max_bytes: int = 10 * 1024 * 1024,
        max_pixels: int = 40_000_000,
    ) -> None:
        self.max_pixels = max_pixels
        self.storage_dir = storage_dir
        self.encryption_key = encryption_key
        self.max_bytes = max_bytes
        self.storage_dir.mkdir(parents=True, exist_ok=True)

    def validate_and_decode(self, raw_bytes: bytes) -> tuple[np.ndarray, ImageQualityReport]:
        """Validate image bytes, decode safely, and compute quality metrics."""
        if len(raw_bytes) > self.max_bytes:
            raise ImageValidationError(f"Uploaded file exceeds maximum allowed size ({self.max_bytes} bytes).")

        mime_type = detect_mime_from_magic(raw_bytes)
        digest = sha256_bytes(raw_bytes)

        try:
            with Image.open(io.BytesIO(raw_bytes)) as probe:
                declared_width, declared_height = probe.size
                # A small file can declare a huge picture, so the size is checked before any pixel is decoded.
                if declared_width * declared_height > self.max_pixels:
                    raise ImageValidationError(
                        f"The picture is {declared_width}x{declared_height}, more than the limit of "
                        f"{self.max_pixels:,} pixels."
                    )
                probe.verify()

            with Image.open(io.BytesIO(raw_bytes)) as picture:
                rgb = np.array(ImageOps.exif_transpose(picture).convert("RGB"))

        except ImageValidationError:
            raise
        except Exception as exc:
            raise ImageValidationError("The picture is damaged and cannot be read.") from exc

        height, width = rgb.shape[:2]

        if width < 64 or height < 64:
            raise ImageValidationError(f"Image dimensions ({width}x{height}) are too small for chart analysis.")

        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

        blur_score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        brightness_mean = float(gray.mean())
        contrast_std = float(gray.std())
        aspect_ratio = round(width / max(height, 1), 3)

        is_low_res = width < 600 or height < 350
        is_cropped = aspect_ratio < 0.85 or aspect_ratio > 3.2

        warnings: list[str] = []

        if is_low_res:
            warnings.append(f"Low resolution ({width}x{height}); OCR and candle precision degraded.")

        if is_cropped:
            warnings.append(f"Unusual aspect ratio ({aspect_ratio}); chart axes or headers may be cropped.")

        if blur_score < 25.0:
            warnings.append(f"Image appears blurry (Laplacian variance={blur_score:.1f}).")

        if contrast_std < 18.0:
            warnings.append("Low contrast image; visual structure extraction may be unreliable.")

        quality = ImageQualityReport(
            width=width,
            height=height,
            aspect_ratio=aspect_ratio,
            file_size_bytes=len(raw_bytes),
            mime_type=mime_type,
            sha256=digest,
            blur_score=round(blur_score, 2),
            brightness_mean=round(brightness_mean, 2),
            contrast_std=round(contrast_std, 2),
            is_low_resolution=is_low_res,
            is_cropped_suspected=is_cropped,
            warnings=warnings,
        )

        return bgr, quality

    def normalize_and_enhance(self, bgr: np.ndarray) -> np.ndarray:
        """Normalize resolution and enhance contrast using CLAHE."""
        h, w = bgr.shape[:2]

        if w < 1000:
            scale = min(2.0, 1000.0 / max(w, 1))
            bgr = cv2.resize(
                bgr,
                (int(w * scale), int(h * scale)),
                interpolation=cv2.INTER_CUBIC,
            )

        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)

        clahe = cv2.createCLAHE(
            clipLimit=2.0,
            tileGridSize=(8, 8),
        )

        enhanced = cv2.merge((clahe.apply(l_ch), a_ch, b_ch))

        return cv2.cvtColor(enhanced, cv2.COLOR_LAB2BGR)

    def extract_visual_elements(self, bgr: np.ndarray) -> VisualChartElements:
        """Detect chart plot region, axes, candle color balance, and line annotations."""
        h, w = bgr.shape[:2]

        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        dark_theme = float(gray.mean()) < 110.0

        # Standard trading chart layout regions
        chart_x1, chart_y1 = int(w * 0.03), int(h * 0.08)
        chart_x2, chart_y2 = int(w * 0.88), int(h * 0.88)

        chart_roi = bgr[chart_y1:chart_y2, chart_x1:chart_x2]

        hsv = cv2.cvtColor(chart_roi, cv2.COLOR_BGR2HSV)

        # Green bullish candles and red bearish candles
        green_mask = cv2.inRange(
            hsv,
            np.array([35, 50, 40]),
            np.array([95, 255, 255]),
        )

        red_mask_1 = cv2.inRange(
            hsv,
            np.array([0, 60, 40]),
            np.array([12, 255, 255]),
        )

        red_mask_2 = cv2.inRange(
            hsv,
            np.array([165, 60, 40]),
            np.array([180, 255, 255]),
        )

        red_mask = cv2.bitwise_or(red_mask_1, red_mask_2)

        roi_pixels = max(chart_roi.shape[0] * chart_roi.shape[1], 1)

        green_ratio = float(np.count_nonzero(green_mask)) / roi_pixels
        red_ratio = float(np.count_nonzero(red_mask)) / roi_pixels

        # Estimate candle count using connected components
        candle_mask = cv2.bitwise_or(green_mask, red_mask)

        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(
            candle_mask,
            connectivity=8,
        )

        candle_blobs = 0

        for i in range(1, num_labels):
            bw = int(stats[i, cv2.CC_STAT_WIDTH])
            bh = int(stats[i, cv2.CC_STAT_HEIGHT])
            area = int(stats[i, cv2.CC_STAT_AREA])

            if area >= 12 and bw >= 2 and bh >= 4 and bw < chart_roi.shape[1] * 0.15:
                candle_blobs += 1

        # Detect horizontal support/resistance lines and trendlines
        roi_gray = cv2.cvtColor(chart_roi, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(roi_gray, 50, 150)

        lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180,
            threshold=60,
            minLineLength=max(40, int(chart_roi.shape[1] * 0.18)),
            maxLineGap=10,
        )

        horiz_lines = 0
        trend_lines = 0

        # Normalize OpenCV output shapes before processing.
        if lines is not None:
            line_segments = np.asarray(lines).reshape(-1, 4)

            for x1, y1, x2, y2 in line_segments:
                x1, y1, x2, y2 = map(int, (x1, y1, x2, y2))

                dx = abs(x2 - x1)
                dy = abs(y2 - y1)

                if dx > 0:
                    slope = dy / dx

                    if slope < 0.05:
                        horiz_lines += 1
                    elif 0.12 <= slope <= 2.5:
                        trend_lines += 1

        if candle_blobs >= 3 and (green_ratio + red_ratio) > 0.002:
            chart_type: str = "candlestick"
        elif horiz_lines + trend_lines >= 2:
            chart_type = "line_or_area"
        else:
            chart_type = "unknown"

        return VisualChartElements(
            chart_bbox=(chart_x1, chart_y1, chart_x2, chart_y2),
            price_axis_bbox=(chart_x2, chart_y1, w, chart_y2),
            time_axis_bbox=(chart_x1, chart_y2, chart_x2, h),
            green_candle_ratio=round(green_ratio, 5),
            red_candle_ratio=round(red_ratio, 5),
            estimated_candle_count=candle_blobs,
            detected_horizontal_lines=min(horiz_lines, 50),
            detected_trendlines=min(trend_lines, 50),
            chart_type_guess=chart_type,  # type: ignore[arg-type]
            dark_theme_detected=dark_theme,
        )

    def store_encrypted(
        self,
        raw_bytes: bytes,
        mime_type: str,
    ) -> tuple[str, str]:
        """Store uploaded screenshot encrypted at rest with AES-256-GCM."""
        screenshot_id = f"scr_{uuid.uuid4().hex[:16]}"

        ext = {
            "image/png": "png",
            "image/jpeg": "jpg",
            "image/webp": "webp",
        }.get(mime_type, "bin")

        filename = f"{screenshot_id}.{ext}.enc"
        dest = safe_join_path(self.storage_dir, filename)

        encrypted = encrypt_aes_256_gcm(
            raw_bytes,
            self.encryption_key,
            aad=screenshot_id.encode("utf-8"),
        )

        dest.write_bytes(encrypted)

        return screenshot_id, filename

    def load_decrypted(
        self,
        screenshot_id: str,
        filename: str,
    ) -> bytes:
        """Decrypt a stored screenshot using its authenticated AAD."""
        src = safe_join_path(self.storage_dir, filename)

        if not src.exists():
            raise ImageValidationError("Requested screenshot file does not exist.")

        return decrypt_aes_256_gcm(
            src.read_bytes(),
            self.encryption_key,
            aad=screenshot_id.encode("utf-8"),
        )
