"""Chart pictures: poor quality is reported, odd input is handled, and stored files are encrypted."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from core.exceptions import ImageValidationError
from services.ocr import extractor
from services.ocr.extractor import ChartOCRExtractor, price_labels
from services.vision.pipeline import VisionPipeline

needs_text_reader = pytest.mark.skipif(extractor.text_reader() is None, reason="Tesseract is not installed")


def test_the_text_reader_is_found_where_its_windows_installer_puts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extractor.shutil, "which", lambda name: None)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "Program Files"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert extractor.text_reader() is None
    for folder in ("Local/Programs/Tesseract-OCR", "Program Files/Tesseract-OCR"):
        program = tmp_path / folder / "tesseract.exe"
        program.parent.mkdir(parents=True)
        program.touch()
        found = extractor.text_reader()
        assert found is not None and Path(found) == program


@pytest.mark.parametrize(
    ("problem", "status"),
    [
        (None, "read"),
        (subprocess.TimeoutExpired("tesseract", 20), "failed"),
        (subprocess.CalledProcessError(1, "tesseract"), "failed"),
        (PermissionError("not allowed"), "failed"),
    ],
    ids=["reads", "too slow", "stops", "not allowed"],
)
def test_the_text_reader_uses_one_thread_and_its_failures_are_reported(
    monkeypatch: pytest.MonkeyPatch, problem: Exception | None, status: str
) -> None:
    """With more threads it needed over 20 seconds on a busy computer, and the text was lost."""
    calls: list[dict[str, object]] = []

    def run(command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(options)
        assert command == ["/usr/bin/reader", "stdin", "stdout", "--psm", "6"]
        if problem is not None:
            raise problem
        return subprocess.CompletedProcess(command, 0, b"RELIANCE 1D\n", b"")

    monkeypatch.setattr(extractor, "text_reader", lambda: "/usr/bin/reader")
    monkeypatch.setattr(extractor.subprocess, "run", run)
    found = ChartOCRExtractor().extract(np.full((300, 500, 3), 255, dtype=np.uint8))
    assert found.status == status
    assert found.detected_instrument == ("RELIANCE.NS" if status == "read" else None)
    assert all(options["env"]["OMP_THREAD_LIMIT"] == "1" for options in calls)  # type: ignore[index]
    assert len(calls) == (3 if status == "read" else 1)


def pipeline(tmp_path: Path, **options: int) -> VisionPipeline:
    return VisionPipeline(tmp_path, b"k" * 32, **options)


def png(image: Image.Image, fmt: str = "PNG") -> bytes:
    out = io.BytesIO()
    image.save(out, fmt)
    return out.getvalue()


def candles(size: tuple[int, int] = (900, 500), background: str = "white", text: str = "") -> Image.Image:
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    if text:
        ink = "black" if background == "white" else "white"
        draw.text((20, 10), text, fill=ink, font=ImageFont.load_default(size=30))
    width, height = size
    for i in range(18):
        x = width * (i + 2) // 22
        colour = (0, 160, 80) if i % 3 else (200, 30, 30)
        draw.rectangle((x, height // 3 + (i * 7) % 60, x + width // 50, height * 2 // 3 + (i * 5) % 40), fill=colour)
    return image


def read(tmp_path: Path, image: Image.Image):  # type: ignore[no-untyped-def]
    view = pipeline(tmp_path)
    bgr, quality = view.validate_and_decode(png(image))
    return view.extract_visual_elements(view.normalize_and_enhance(bgr)), quality


def test_a_clear_candle_chart_is_recognised(tmp_path: Path) -> None:
    elements, quality = read(tmp_path, candles())
    assert elements.chart_type_guess == "candlestick" and elements.estimated_candle_count >= 10
    assert elements.dark_theme_detected is False
    assert not quality.is_low_resolution and not quality.is_cropped_suspected


def test_small_narrow_and_blurred_pictures_say_so(tmp_path: Path) -> None:
    _, small = read(tmp_path, candles((320, 200)))
    assert small.is_low_resolution and any("Low resolution" in w for w in small.warnings)
    _, narrow = read(tmp_path, candles((500, 900)))
    assert narrow.is_cropped_suspected and any("cropped" in w for w in narrow.warnings)
    _, blurred = read(tmp_path, candles().filter(ImageFilter.GaussianBlur(9)))
    assert any("blurry" in w for w in blurred.warnings)
    _, faint = read(tmp_path, Image.new("RGB", (900, 500), (40, 40, 40)))
    assert any("Low contrast" in w for w in faint.warnings)


def test_a_line_chart_and_an_empty_one_are_told_apart(tmp_path: Path) -> None:
    line = Image.new("RGB", (900, 500), "white")
    draw = ImageDraw.Draw(line)
    draw.line((40, 400, 860, 400), fill="black", width=3)
    draw.line((40, 380, 860, 120), fill="black", width=3)
    draw.line((40, 250, 860, 250), fill="black", width=3)
    assert read(tmp_path, line)[0].chart_type_guess == "line_or_area"
    assert read(tmp_path, Image.new("RGB", (900, 500), "white"))[0].chart_type_guess == "unknown"


def test_a_dark_theme_is_noticed_and_jpeg_and_webp_are_accepted(tmp_path: Path) -> None:
    dark = candles(background="black")
    assert read(tmp_path, dark)[0].dark_theme_detected is True
    view = pipeline(tmp_path)
    assert view.validate_and_decode(png(candles(), "JPEG"))[1].mime_type == "image/jpeg"
    assert view.validate_and_decode(png(candles(), "WEBP"))[1].mime_type == "image/webp"


def test_uploads_over_the_size_limit_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ImageValidationError, match="maximum allowed size"):
        pipeline(tmp_path, max_bytes=1_000).validate_and_decode(png(candles()))


def test_stored_pictures_are_encrypted_and_bound_to_their_id(tmp_path: Path) -> None:
    view = pipeline(tmp_path)
    raw = png(candles())
    screenshot_id, filename = view.store_encrypted(raw, "image/png")
    stored = (tmp_path / filename).read_bytes()
    assert raw not in stored and not stored.startswith(b"\x89PNG")
    assert view.load_decrypted(screenshot_id, filename) == raw
    with pytest.raises(Exception, match="."):
        view.load_decrypted("scr_someone_else", filename)
    (tmp_path / filename).unlink()
    with pytest.raises(ImageValidationError, match="does not exist"):
        view.load_decrypted(screenshot_id, filename)


def test_price_labels_keep_thousands_separators() -> None:
    assert price_labels("24,850.00\n1,00,000.50\n1040.5") == [1040.5, 24850.0, 100000.5]
    assert price_labels("v4.4.0 2026 12:30 volume 5K") == []


@needs_text_reader
def test_names_bar_size_and_price_labels_are_read_from_the_picture(tmp_path: Path) -> None:
    image = candles((1200, 600), text="NSE  RELIANCE  1H  TradingView")
    draw = ImageDraw.Draw(image)
    for i, label in enumerate(("1040.5", "1020.0", "1000.5")):
        draw.text((1100, 150 + i * 120), label, fill="black", font=ImageFont.load_default(size=28))
    found = ChartOCRExtractor().extract(np.asarray(image)[:, :, ::-1].copy())
    assert found.status == "read"
    assert found.detected_instrument == "RELIANCE.NS"
    assert found.detected_timeframe == "H1"
    assert found.detected_exchange_or_broker == "TradingView"
    assert {1040.5, 1020.0, 1000.5} <= set(found.extracted_price_ticks)


@needs_text_reader
def test_a_picture_without_names_gives_none(tmp_path: Path) -> None:
    found = ChartOCRExtractor().extract(np.asarray(candles())[:, :, ::-1].copy())
    assert found.detected_instrument is None and found.detected_timeframe is None
