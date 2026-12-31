"""Charts drawn from known prices are read back, and the reading is compared with what was drawn."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from core.contracts.market import CandleSeries
from core.contracts.vocabulary import Timeframe
from core.exceptions import ProviderUnavailableError
from scripts.measure_chart_reader import measure
from services.ocr import extractor
from services.ocr.extractor import ChartOCRExtractor, Word
from services.vision.annotator import render_annotated_chart
from services.vision.candles import read_candles
from services.vision.compare import find_match
from services.vision.reading import CLEAR, USUAL, ChartReader, ChartReading, interpretation, read_chart
from services.vision.scale import PriceScale, number_in, read_scale
from tests.support.chartpicture import CLASSIC, DARK, LIGHT, Style, draw
from tests.support.series import from_closes, walk_series

needs_text_reader = pytest.mark.skipif(extractor.text_reader() is None, reason="Tesseract is not installed")
REAL = replace(walk_series(500, seed=11, start=1_300, volatility=0.016), symbol="RELIANCE.NS")
SHOWN = REAL.slice(300, 400)


def source(*known: CandleSeries) -> Callable[[str, Timeframe, int], CandleSeries]:
    """Real prices that hold just these series."""

    def bars(symbol: str, frame: Timeframe, count: int) -> CandleSeries:
        for series in known:
            if (series.symbol, series.timeframe) == (symbol, frame):
                return series.tail(count)
        raise ProviderUnavailableError(f"No source has {frame.value} bars of {symbol}.")

    return bars


def compare(bgr: np.ndarray, *known: CandleSeries, symbols: tuple[str, ...] = ("RELIANCE.NS",)) -> dict:  # type: ignore[type-arg]
    return ChartReader(source(*(known or (REAL,)))).report(read_chart(bgr), symbols, USUAL)


def shrunk(bgr: np.ndarray, factor: float) -> np.ndarray:
    return cv2.resize(bgr, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC)


def compressed(raw: bytes) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)


def grainy(bgr: np.ndarray, strength: float) -> np.ndarray:
    grain = np.random.default_rng(4).normal(0, strength, bgr.shape)
    return np.clip(bgr + grain, 0, 255).astype(np.uint8)


def turned(bgr: np.ndarray, degrees: float) -> np.ndarray:
    height, width = bgr.shape[:2]
    turn = cv2.getRotationMatrix2D((width / 2, height / 2), degrees, 1)
    return cv2.warpAffine(bgr, turn, (width, height), flags=cv2.INTER_CUBIC, borderValue=[int(v) for v in bgr[0, 0]])


PICTURES = {
    "light": lambda: draw(SHOWN, LIGHT).bgr,
    "dark with volume, level line, and averages": lambda: (
        draw(
            SHOWN, replace(DARK, volume=True, level_line=True, averages=((20, (41, 98, 255)), (50, (255, 109, 0))))
        ).bgr
    ),
    "outlined": lambda: draw(SHOWN, CLASSIC).bgr,
    "logarithmic": lambda: draw(SHOWN, replace(LIGHT, logarithmic=True)).bgr,
    "narrow": lambda: draw(REAL.slice(200, 400), replace(LIGHT, spacing=5.0)).bgr,
    "wide": lambda: draw(REAL.slice(360, 400), replace(LIGHT, spacing=28.0)).bgr,
    "compressed": lambda: compressed(draw(SHOWN, LIGHT).png("JPEG", quality=85)),
    "smaller": lambda: shrunk(draw(SHOWN, LIGHT).bgr, 0.7),
    "larger": lambda: shrunk(draw(SHOWN, LIGHT).bgr, 1.5),
    "without numbers": lambda: draw(SHOWN, replace(LIGHT, scale_numbers=False)).bgr,
    "few": lambda: draw(REAL.slice(376, 400), LIGHT).bgr,
    "outlined with thick lines": lambda: draw(SHOWN, replace(CLASSIC, thin=2, spacing=22.0, size=(2560, 1440))).bgr,
}


@pytest.mark.parametrize("picture", PICTURES)
def test_a_chart_is_found_in_the_real_prices_at_its_own_dates(picture: str) -> None:
    report = compare(PICTURES[picture]())
    market, shows = report["market"], report["shows"]
    assert market["state"] == "agrees" and market["different"] == [], market
    assert (market["instrument"], market["timeframe"]) == ("RELIANCE.NS", "D1")
    assert market["last_bar"] == REAL.candles[399].timestamp.isoformat()
    assert datetime.fromisoformat(market["first_bar"]) == REAL.candles[400 - shows["places"]].timestamp
    assert market["alike"] >= 0.9 * market["compared"] and shows["share_read"] >= 0.95
    assert market["since"]["bars"] == 100
    assert market["since"]["close"] == REAL.candles[-1].close
    assert report["question"] is None


@needs_text_reader
@pytest.mark.parametrize("picture", ["light", "logarithmic", "dark with volume, level line, and averages"])
def test_the_numbers_beside_the_chart_give_its_prices(picture: str) -> None:
    report = compare(PICTURES[picture]())
    shows = report["shows"]
    assert shows["scale"]["numbers"] >= 3 and shows["scale"]["logarithmic"] == (picture == "logarithmic")
    assert shows["last_close"] == pytest.approx(SHOWN.candles[-1].close, abs=shows["give_or_take"])
    assert report["market"]["scale_ratio"] == pytest.approx(1.0, abs=0.005)


def test_an_average_is_named_only_after_the_real_closes_confirm_it() -> None:
    bgr = PICTURES["dark with volume, level line, and averages"]()
    lines = {line["colour"]: line["is"] for line in compare(bgr)["shows"]["lines"]}
    assert lines == {"blue": "SMA 20", "orange": "SMA 50"}
    alone = ChartReader(None).report(read_chart(bgr), [], [])
    assert {line["is"] for line in alone["shows"]["lines"]} == {None}


WAYS: dict[str, tuple[float, Callable[[np.ndarray], np.ndarray]]] = {
    "as drawn": (1.0, lambda bgr: bgr),
    "grainy": (1.0, lambda bgr: grainy(bgr, 10)),
    "blurred": (1.0, lambda bgr: cv2.GaussianBlur(bgr, (0, 0), 1.2)),
    "every point four times": (2.0, lambda bgr: bgr.repeat(2, axis=0).repeat(2, axis=1)),
    "strongly compressed": (1.0, lambda bgr: cv2.imdecode(cv2.imencode(".jpg", bgr, [1, 60])[1], cv2.IMREAD_COLOR)),
}


@pytest.mark.parametrize("way", WAYS)
def test_the_distance_between_the_candles_is_measured_right(way: str) -> None:
    factor, change = WAYS[way]
    for style, spacing in ((CLASSIC, 7.5), (LIGHT, 5.27), (DARK, 7.43), (CLASSIC, 5.68), (LIGHT, 17.9)):
        shown = REAL.slice(200, 200 + min(140, int(1_000 / spacing)))
        candles = read_candles(change(draw(shown, replace(style, spacing=spacing)).bgr))
        assert candles is not None
        assert candles.spacing == pytest.approx(spacing * factor, rel=0.01), spacing
        assert candles.clear > CLEAR


def test_a_picture_that_grain_hides_is_not_called_different() -> None:
    drawing = draw(SHOWN, replace(DARK, spacing=10.7))
    bgr = grainy(drawing.bgr, 32)
    market = compare(bgr)["market"]
    assert market["state"] == "not_compared" and "Grain" in market["statement"]
    scale = read_chart(bgr).scale
    assert scale is None or scale.price_at(drawing.row(1_600.0)) == pytest.approx(1_600, abs=8), "seen in the grain"


def test_a_zone_below_zero_has_no_place_on_a_logarithmic_scale() -> None:
    """Numbers that were read wrongly can give a scale on which the lowest zone would reach below zero."""
    scale = PriceScale(slope=-60.0, offset=425.0, logarithmic=True, labels=((58.5, 235.0), (317.0, 5.0)), error=0.5)
    reading = ChartReading(read_candles(draw(REAL.slice(60, 160), LIGHT).bgr), scale)
    report = ChartReader(None).report(reading, [], [])
    json.dumps(report, allow_nan=False)
    assert all(zone["low"] > 0 for zone in report["zones"])


def test_a_tilted_picture_is_found_and_its_single_candles_are_not_judged() -> None:
    market = compare(turned(draw(SHOWN, LIGHT).bgr, 1.0))["market"]
    assert (market["state"], market["different"], market["instrument"]) == ("agrees", [], "RELIANCE.NS")
    assert "tilted by about 1.0 degrees" in " ".join(market["notes"])
    assert "tilted" not in " ".join(compare(turned(draw(SHOWN, LIGHT).bgr, 0.2))["market"]["notes"])


def test_a_bent_picture_is_not_compared() -> None:
    """The moves are the real ones, but on the right they are drawn twice as large as on the left."""
    seen = read_candles(draw(SHOWN, LIGHT).bgr)
    assert seen is not None
    middle, larger = float(np.nanmean(seen.last)), np.linspace(0.6, 1.4, len(seen.x))
    parts = {name: middle + (getattr(seen, name) - middle) * larger for name in ("top", "bottom", "first", "last")}
    pulled = replace(seen, **parts)
    match = find_match(pulled, REAL)
    assert match is not None and match.bent and match.likeness >= 0.9
    reading = ChartReading(pulled, covered=np.zeros(len(seen.x), dtype=bool))
    market = ChartReader(source(REAL)).report(reading, ["RELIANCE.NS"], USUAL)["market"]
    assert market["state"] == "not_compared" and "tilted or bent" in market["statement"]


def test_changed_candles_are_named_and_the_others_still_fit() -> None:
    changed = {}
    for place, factor in ((40, 1.09), (60, 0.92), (99, 1.12)):
        bar = SHOWN.candles[place]
        close = bar.close * factor
        changed[place] = (bar.open, max(bar.high, close), min(bar.low, close), close)
    market = compare(draw(SHOWN, LIGHT, changed=changed).bgr)["market"]
    assert market["state"] == "partly" and "except 3 that differ" in market["statement"]
    assert market["different"] == [SHOWN.candles[place].timestamp.isoformat() for place in changed]


def test_a_last_candle_that_was_not_finished_yet_is_not_called_different() -> None:
    shown = REAL.slice(247, 347)
    bar = shown.candles[-1]  # It opened at 1,634 and closed at 1,562.
    halfway, outside = (bar.open + bar.close) / 2, bar.low * 0.96
    begun = (bar.open, bar.open + (bar.high - bar.open) / 2, halfway, halfway)

    def seen(changed: dict[int, tuple[float, float, float, float]]) -> dict:  # type: ignore[type-arg]
        return compare(draw(shown, LIGHT, changed=changed).bgr)["market"]

    market = seen({99: begun})
    assert (market["state"], market["different"], market["unclear"]) == ("agrees", [], 1)
    assert any("before this candle was finished" in note for note in market["notes"])
    # No candle ever had more than its whole range, another open, or a finished one after it.
    wrong_open = (bar.open * 0.98, bar.open * 0.98, halfway, halfway)
    before = shown.candles[60]
    small = (before.open, before.open, before.open * 0.999, before.open * 0.999)
    for place, values in ((99, (bar.open, bar.high, outside, outside)), (99, wrong_open), (60, small)):
        market = seen({place: values})
        assert market["different"] == [shown.candles[place].timestamp.isoformat()], (place, values)
        assert not any("before this candle was finished" in note for note in market["notes"])


def test_a_candle_that_words_a_line_or_compression_hide_is_unclear_and_not_called_different() -> None:
    clean = draw(SHOWN, LIGHT).bgr
    candles = read_candles(clean)
    assert candles is not None
    place = int(np.argmax(candles.bottom - candles.top))
    x, top, bottom = round(float(candles.x[place])), int(candles.top[place]), int(candles.bottom[place])
    end = bottom - max(6, (bottom - max(int(candles.first[place]), int(candles.last[place]))))
    blurred, crossed = clean.copy(), clean.copy()
    blurred[end : bottom + 2, x - 1 : x + 2] = 255  # The lower end of the wick is gone.
    middle = (top + bottom) // 2
    crossed[middle - 1 : bottom + 40, x - 4 : x + 5] = (60, 200, 60)  # Something else stands there.
    for bgr, state, unclear, different in ((blurred, "agrees", (0, 1), 0), (crossed, "partly", (0,), 1)):
        market = compare(bgr)["market"]
        assert market["state"] == state and market["unclear"] in unclear and market["different_count"] == different


GREEN, RED = (8, 153, 129), (200, 30, 30)
BANDS = {
    "filled": replace(LIGHT, band=(20, 2.0, GREEN)),
    "outlined": replace(CLASSIC, band=(20, 2.0, RED)),
    "narrow": replace(LIGHT, band=(20, 2.0, GREEN), spacing=4.0),
    "wide, with averages": replace(LIGHT, band=(20, 2.0, GREEN), spacing=16.0, averages=((10, (41, 98, 255)),)),
}


@pytest.mark.parametrize("name", BANDS)
def test_a_band_in_the_colour_of_the_candles_hides_no_change_and_makes_none(name: str) -> None:
    style = BANDS[name]
    shown = REAL.slice(480 - int(1_000 / style.spacing), 480)
    market = compare(draw(shown, style).bgr)["market"]
    assert (market["state"], market["different"], market["compared"]) == ("agrees", [], len(shown))
    assert market["alike"] >= 0.85 * len(shown), "the others are not clear"
    for place, factor in ((len(shown) // 2, 1.08), (len(shown) - 9, 0.93)):
        bar = shown.candles[place]
        close = bar.close * factor
        changed = {place: (bar.open, max(bar.high, close), min(bar.low, close), close)}
        market = compare(draw(shown, style, changed=changed).bgr)["market"]
        assert (market["state"], market["different"]) == ("partly", [bar.timestamp.isoformat()])


def test_a_steep_line_over_one_side_of_a_candle_does_not_make_it_different() -> None:
    clean = draw(SHOWN, LIGHT).bgr
    candles = read_candles(clean)
    assert candles is not None
    place = int(np.argmax(np.abs(candles.first - candles.last)))
    x, top, bottom = round(float(candles.x[place])), int(candles.top[place]), int(candles.bottom[place])
    crossed = clean.copy()
    crossed[top - 20 : bottom + 20, x : x + 5] = (0, 165, 245)  # Orange, over the wick and the right half of the body.
    market = compare(crossed)["market"]
    assert (market["state"], market["different_count"]) == ("agrees", 0)


@needs_text_reader
@pytest.mark.parametrize("logarithmic", [False, True])
def test_a_decimal_point_that_was_not_read_is_no_other_price(logarithmic: bool) -> None:
    """In a small picture "700.00" can be read as 70000."""
    reading = read_chart(draw(SHOWN, replace(LIGHT, logarithmic=logarithmic)).bgr)
    assert reading.scale is not None and reading.candles is not None
    row = float(reading.candles.top[50])
    lost = replace(reading, scale=reading.scale.divided_by(0.01))
    assert lost.scale is not None
    assert lost.scale.price_at(row) == pytest.approx(100 * reading.scale.price_at(row))
    report = ChartReader(source(REAL)).report(lost, ("RELIANCE.NS",), USUAL)
    assert (report["market"]["state"], report["market"]["scale_ratio"]) == ("agrees", pytest.approx(1.0, abs=0.01))
    assert any("decimal points" in note for note in report["market"]["notes"])
    assert report["shows"]["scale"]["high"] == pytest.approx(max(c.high for c in SHOWN.candles), rel=0.01)


@needs_text_reader
def test_numbers_that_fit_only_one_end_of_the_chart_are_not_called_another_price() -> None:
    """A price in another currency has the same ratio everywhere. A number that was read wrongly has not."""
    reading = read_chart(draw(SHOWN, LIGHT).bgr)
    assert reading.scale is not None and reading.candles is not None
    middle = (reading.candles.box[1] + reading.candles.box[3]) / 2
    bent = replace(reading.scale, slope=reading.scale.slope / 2, offset=(middle + reading.scale.offset) / 2)
    market = ChartReader(source(REAL)).report(replace(reading, scale=bent), ("RELIANCE.NS",), USUAL)["market"]
    assert (market["state"], market["scale_ratio"]) == ("agrees", None)
    assert any("numbers beside the chart" in note for note in market["notes"])


@needs_text_reader
def test_numbers_that_do_not_belong_to_the_real_prices_are_reported() -> None:
    market = compare(draw(SHOWN, replace(LIGHT, pretend=2.0)).bgr)["market"]
    assert market["state"] == "changed"
    assert market["scale_ratio"] == pytest.approx(2.0, abs=0.01)
    assert any("times the real prices" in note for note in market["notes"])


def test_a_picture_of_something_else_is_never_found() -> None:
    """Sixty other price histories, some with the same daily swings, and no accidental match."""
    candles = read_candles(draw(SHOWN, LIGHT).bgr)
    few = read_candles(draw(REAL.slice(380, 400), LIGHT).bgr)
    assert candles is not None and few is not None
    for seed in range(20, 80):
        other = walk_series(1_000, seed=seed, volatility=0.016)
        assert find_match(candles, other) is None and find_match(few, other) is None
    report = compare(draw(SHOWN, LIGHT).bgr, replace(walk_series(500, seed=99), symbol="RELIANCE.NS"))
    assert report["market"]["state"] == "differs"
    assert "likeness" not in report["market"] and report["question"].startswith("Is the instrument right?")
    assert {"hourly", "H1"}.isdisjoint(report["market"]["statement"].split())


def test_a_chart_turned_round_is_not_taken_for_a_loose_fit() -> None:
    """Its moves are a little like those of another time, but its candles lie far off."""
    bgr = draw(REAL.slice(238, 276), replace(DARK, spacing=18.59)).bgr[::-1, ::-1].copy()
    assert compare(bgr)["market"]["state"] == "differs"


def test_the_bar_size_is_found_when_the_picture_does_not_say_it() -> None:
    hours = replace(walk_series(500, seed=5, timeframe="1h", start=1_300), symbol="RELIANCE.NS")
    market = compare(draw(hours.slice(350, 450), LIGHT).bgr, REAL, hours)["market"]
    assert (market["state"], market["timeframe"]) == ("agrees", "H1")
    assert [t["timeframe"] for t in market["tried"]] == ["D1", "H1"]


def test_the_left_of_two_charts_is_read_with_its_own_scale() -> None:
    other = walk_series(500, seed=8, start=60_000).slice(300, 400)
    both = np.hstack([draw(SHOWN, LIGHT).bgr, draw(other, LIGHT).bgr])
    report = compare(both)
    assert report["shows"]["other_charts"] == 1
    assert report["market"]["state"] == "agrees"
    if extractor.text_reader() is not None:
        assert report["market"]["scale_ratio"] == pytest.approx(1.0, abs=0.01)


def test_a_price_label_a_level_line_and_volume_bars_are_not_candles() -> None:
    style = replace(DARK, volume=True, level_line=True)
    found = read_candles(draw(SHOWN, style).bgr)
    assert found is not None and len(found.x) == 100 and found.seen.all() and found.other_charts == 0
    plain = read_candles(draw(SHOWN, replace(style, volume=False, level_line=False)).bgr)
    assert plain is not None
    assert np.abs(found.bottom - plain.bottom).max() <= 3 and np.abs(found.top - plain.top).max() <= 3


def test_a_picture_without_candles_is_not_given_any() -> None:
    line = Image.new("RGB", (1_000, 600), "white")
    points = [(x, 300 + 80 * np.sin(x / 60)) for x in range(20, 980, 4)]
    ImageDraw.Draw(line).line(points, fill=(20, 90, 220), width=2)
    noise = np.random.default_rng(1).integers(0, 255, (400, 600, 3), dtype=np.uint8)
    for bgr in (np.asarray(line)[:, :, ::-1].copy(), noise, np.full((300, 500, 3), 255, np.uint8)):
        report = compare(bgr)
        assert report["shows"] is None and report["drawing"] is None and not report["meaning"]
        assert report["market"]["state"] == "not_compared" and "sharper" in report["question"]


def test_without_a_name_or_without_prices_it_says_what_is_missing() -> None:
    reading = read_chart(draw(SHOWN, LIGHT).bgr)
    nameless = ChartReader(source(REAL)).report(reading, [], USUAL)
    assert nameless["market"]["state"] == "not_compared" and "Which instrument" in nameless["question"]
    failing = ChartReader(source()).report(reading, ["RELIANCE.NS"], USUAL)
    assert failing["market"]["state"] == "not_compared"
    assert "No source has D1 bars of RELIANCE.NS." in failing["market"]["statement"]
    assert ChartReader(None).report(reading, ["RELIANCE.NS"], USUAL)["market"]["state"] == "not_compared"


def test_the_three_kinds_of_statement_stay_apart() -> None:
    """The interpretation comes from the picture, and again from the real bars. Neither gives a buy or sell view."""
    report = compare(draw(SHOWN, LIGHT).bgr)
    assert report["meaning"] and report["market"]["meaning"]
    for hypothesis in (*report["meaning"], *report["market"]["meaning"]):
        assert set(hypothesis) == {"about", "statement", "why", "confidence"}
        assert hypothesis["confidence"] in ("likely", "weak")
        assert not re.search(r"\b(buy|sell|will (rise|fall))\b", f"{hypothesis['statement']} {hypothesis['why']}", re.I)


def test_the_picture_alone_shows_the_same_trend_as_the_real_bars() -> None:
    trends = set()
    for seed in range(200, 206):
        real = replace(walk_series(400, seed=seed, start=1_300, volatility=0.016), symbol="RELIANCE.NS")
        report = compare(draw(real.slice(250, 350), LIGHT).bgr, real)
        shown, checked = (
            next(m["statement"] for m in part if m["about"] == "trend")
            for part in (report["meaning"], report["market"]["meaning"])
        )
        assert shown == checked
        trends.add(shown)
    assert {"The chart shows an uptrend.", "The chart shows a downtrend."} <= trends


def test_the_first_close_against_a_trend_is_a_possible_turn_and_no_new_trend() -> None:
    """A long rise with two red candles at its end is no downtrend, though a close fell below the last low."""
    rise = [100 + i + 4 * np.sin(i / 3) for i in range(90)]
    found = interpretation(from_closes([*rise, 176, 160]), share_read=1.0, has_prices=True)
    trend = next(m for m in found if m["about"] == "trend")
    assert trend["statement"] == "An uptrend may have turned into a downtrend."
    assert trend["confidence"] == "weak" and "A second one would confirm" in trend["why"]


def test_what_is_drawn_over_the_picture_has_a_place_for_every_candle() -> None:
    report = compare(draw(SHOWN, LIGHT).bgr)
    drawing, zones = report["drawing"], report["zones"]
    count = report["shows"]["places"]
    assert {len(drawing[part]) for part in ("top", "bottom", "marks", "times", "closes")} == {count}
    assert set(drawing["marks"]) <= {"alike", "unclear", "different", "read", "missed"}
    assert drawing["times"][-1] == SHOWN.candles[-1].timestamp.isoformat()
    assert drawing["closes"][-1] == SHOWN.candles[-1].close
    left, top, right, bottom = report["shows"]["area"]
    assert drawing["first_x"] + (count - 1) * drawing["spacing"] == pytest.approx(right - drawing["spacing"] / 2, abs=8)
    assert all(top - 60 <= row <= bottom + 60 for zone in zones for row in zone["rows"])
    assert all(zone["low"] < zone["high"] for zone in zones) and left >= 0


def test_the_drawing_on_a_copy_leaves_the_size_as_it_was() -> None:
    bgr = draw(SHOWN, DARK).bgr
    reading = read_chart(bgr)
    zones = ChartReader(None).report(reading, [], [])["zones"]
    for made in (render_annotated_chart(bgr, reading, zones), render_annotated_chart(bgr * 0, read_chart(bgr * 0), [])):
        drawn = Image.open(io.BytesIO(made))
        assert drawn.size == (bgr.shape[1], bgr.shape[0])
        assert not np.array_equal(np.asarray(drawn), bgr[:, :, ::-1])


# Numbers and names ------------------------------------------------------------------------------------------------


def words(*rows: tuple[str, float], left: float = 900, confidence: float = 0.95) -> list[Word]:
    return [Word(text, left, row - 6, 60, 12, confidence) for text, row in rows]


def test_a_scale_needs_numbers_on_one_line_and_takes_the_nearest_column() -> None:
    near = words(("1,400.00", 100), ("1,300.00", 200), ("1,250.70", 249.5), ("1,200.00", 300), ("70", 420))
    far = words(("66,000.00", 90), ("64,000.00", 190), ("62,000.00", 290), ("60,000.00", 390), left=1_700)
    scale = read_scale([*far, *near], 80, 400)
    assert scale is not None and scale.price_at(150) == pytest.approx(1_350, abs=1) and len(scale.labels) == 4
    other = read_scale([*far, *near], 80, 400, leftwards=True)
    assert other is not None and other.price_at(190) == pytest.approx(64_000, abs=20)
    assert read_scale(near[:2], 80, 400) is None
    assert read_scale(words(("70", 100), ("1,300.00", 200), ("30", 260), ("12", 390)), 80, 400) is None
    assert read_scale(words(("1", 100), ("2", 90), ("3", 80), ("4", 70), confidence=0.1), 60, 110) is None


def test_a_logarithmic_scale_is_told_from_a_straight_one() -> None:
    prices = (100, 200, 400, 800, 1_600)
    scale = read_scale(words(*((f"{p:,}.00", 500 - 90 * np.log2(p / 100)) for p in prices)), 100, 520)
    assert scale is not None and scale.logarithmic
    assert scale.price_at(455) == pytest.approx(100 * 2**0.5, rel=0.01)
    assert scale.per_pixel(140) > scale.per_pixel(500)


@pytest.mark.parametrize(
    ("text", "value"),
    [("1,220.70", 1220.7), ("1,00,000.50", 100000.5), ("93.5K", 93500), ("₹62,000", 62000), ("0.0452", 0.0452),
     ("Dec", None), ("12:30", None), ("-4", None), ("0", None), ("1,2,3", None), ("30%", 30)],
)  # fmt: skip
def test_a_number_beside_a_chart(text: str, value: float | None) -> None:
    assert number_in(text) == (None if value is None else pytest.approx(value))


@pytest.mark.parametrize(
    ("text", "size"),
    [
        ("RELIANCE.NS 30 Dec 2026 O1,223.00 H1,231.90 L1,201.00", None),
        ("RELIANCE.NS Day Candles", "D1"),
        ("NIFTY 50, 1D, NSE", "D1"),
        ("BTCUSDT 1h", "H1"),
        ("BTCUSDT H1", "H1"),
        ("M15 TCS.NS", "M15"),
        ("Have a nice day", None),
    ],
)
def test_the_high_of_a_candle_is_not_an_hourly_chart(
    monkeypatch: pytest.MonkeyPatch, text: str, size: str | None
) -> None:
    monkeypatch.setattr(extractor, "text_reader", lambda: "/usr/bin/reader")
    monkeypatch.setattr(extractor, "_read", lambda program, picture, *how: text)
    assert ChartOCRExtractor().extract(np.full((300, 500, 3), 255, np.uint8)).detected_timeframe == size


@needs_text_reader
@pytest.mark.parametrize("count", [97, 24])
def test_the_title_is_read_whole_wherever_the_candles_begin(count: int) -> None:
    bgr = draw(REAL.slice(400 - count, 400), replace(LIGHT, title="RELIANCE.NS 1D")).bgr
    assert read_chart(bgr).names == ("RELIANCE.NS",)


def test_the_name_nearest_to_the_chart_comes_first(monkeypatch: pytest.MonkeyPatch) -> None:
    bgr = draw(SHOWN, LIGHT).bgr
    candles = read_candles(bgr)
    assert candles is not None
    top = candles.box[1]
    found = [Word("BTCUSDT", 40, top - 90, 80, 12, 0.95), Word("TCS.NS", 40, top - 30, 60, 12, 0.93),
             Word("Lt", 60, top + 40, 12, 12, 0.55), Word("NIFTYSO", 60, top + 60, 80, 12, 0.92)]  # fmt: skip
    monkeypatch.setattr("services.vision.reading.words_in", lambda *_: found)
    assert read_chart(bgr).names == ("NIFTY50", "TCS.NS", "BTCUSDT")


def test_without_the_text_reader_a_chosen_instrument_is_still_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extractor, "text_reader", lambda: None)
    report = compare(draw(SHOWN, Style(title="RELIANCE.NS")).bgr)
    assert report["shows"]["scale"] is None and report["market"]["scale_ratio"] is None
    assert report["market"]["state"] == "agrees"
    assert report["shows"]["last_close"] == pytest.approx(SHOWN.candles[-1].close, rel=0.005)


def test_the_measurement_counts_what_it_says() -> None:
    name, found, seconds = measure(("Only candles", 3))
    assert (name, len(seconds)) == ("Only candles", 3), "one chart as it is, and two with a changed candle"
    assert (found["found"], found["alike"], found["different_count"]) == (1, 90, 0)
    assert (found["changes"], found["changes named"]) == (2, 2)
