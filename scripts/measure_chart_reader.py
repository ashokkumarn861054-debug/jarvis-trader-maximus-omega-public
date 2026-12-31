"""Measure how well chart pictures are read: unchanged charts, and the same charts with one changed candle.

Charts of made-up prices are drawn in the manner of common charting programs, read back, and compared with the prices
they were drawn from. Nothing is asked of any price source. It takes about two minutes.

    python scripts/measure_chart_reader.py
    python scripts/measure_chart_reader.py --charts 30 --json out.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from typing import Any

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.contracts.market import CandleSeries  # noqa: E402
from core.contracts.vocabulary import Timeframe  # noqa: E402
from services.vision.reading import ChartReader, read_chart  # noqa: E402
from tests.support.chartpicture import CLASSIC, DARK, LIGHT, Drawing, Style, draw  # noqa: E402
from tests.support.series import walk_series  # noqa: E402

SYMBOL = "RELIANCE.NS"
AVERAGES = ((10, (41, 98, 255)), (30, (255, 109, 0)), (60, (156, 39, 176)))
#: By how much the close of a changed candle is moved. A daily candle of these charts moves by about 1.6%.
FACTORS = (1.08, 1.05, 0.95, 0.92)


@dataclass(frozen=True)
class Kind:
    style: Style
    #: What happens to the picture on its way, such as compression by a chat app.
    way: Callable[[Drawing], Any] = lambda drawing: drawing.bgr


def _compressed(quality: int) -> Callable[[Drawing], Any]:
    return lambda d: cv2.imdecode(np.frombuffer(d.png("JPEG", quality=quality), np.uint8), cv2.IMREAD_COLOR)


def _scaled(factor: float) -> Callable[[Drawing], Any]:
    how = cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC
    return lambda d: cv2.resize(d.bgr, None, fx=factor, fy=factor, interpolation=how)


def _blurred(width: float, grain: float) -> Callable[[Drawing], Any]:
    noise = np.random.default_rng(1).normal(0, grain, (LIGHT.size[1], LIGHT.size[0], 3))
    return lambda d: np.clip(cv2.GaussianBlur(d.bgr, (0, 0), width) + noise, 0, 255).astype(np.uint8)


def _band(style: Style, **more: Any) -> Style:
    """A band in the color of the rising candles, as some programs draw it from the start."""
    return replace(style, band=(20, 2.0, style.up), **more)


KINDS = {
    "Only candles": Kind(LIGHT),
    "Three averages": Kind(replace(LIGHT, averages=AVERAGES)),
    "Dark, with volume, averages, and the last price": Kind(
        replace(DARK, averages=AVERAGES, volume=True, level_line=True)
    ),
    "Outlined candles, averages, volume": Kind(replace(CLASSIC, averages=AVERAGES, volume=True)),
    "Logarithmic scale": Kind(replace(LIGHT, logarithmic=True)),
    "Narrow candles, averages": Kind(replace(LIGHT, spacing=4.0, averages=AVERAGES)),
    "Compressed (JPEG 80), averages": Kind(replace(LIGHT, averages=AVERAGES), _compressed(80)),
    "Made smaller (60%), averages": Kind(replace(LIGHT, spacing=8.0, averages=AVERAGES), _scaled(0.6)),
    "Band in the color of the candles": Kind(_band(LIGHT)),
    "The same, dark, with averages and volume": Kind(_band(DARK, averages=AVERAGES, volume=True)),
    "The same, narrow candles": Kind(_band(LIGHT, spacing=4.0)),
    "The same, wide candles": Kind(_band(LIGHT, spacing=16.0)),
    "The same, compressed (JPEG 85)": Kind(_band(LIGHT), _compressed(85)),
    "The same, made larger (150%)": Kind(_band(LIGHT, spacing=8.0), _scaled(1.5)),
    "The same, candles that touch each other": Kind(_band(LIGHT, spacing=5.0)),
    "Uneven distances of 7 or 8 points, outlined": Kind(replace(CLASSIC, spacing=7.51)),
    "Blurred and grainy": Kind(replace(DARK, spacing=10.7), _blurred(1.0, 10.0)),
    "Lines two points thick, as on a phone": Kind(replace(CLASSIC, thin=2, spacing=15.0)),
}


def _judge(kind: Kind, real: CandleSeries, shown: CandleSeries, changed: dict[int, Any]) -> tuple[Any, float]:
    picture = kind.way(draw(shown, kind.style, changed=changed))
    begun = time.perf_counter()
    report = ChartReader(lambda symbol, frame, count: real.tail(count)).report(
        read_chart(picture), [SYMBOL], [Timeframe.D1]
    )
    return report, time.perf_counter() - begun


def measure(task: tuple[str, int]) -> tuple[str, Counter[str], list[float]]:
    """One series of prices in one kind of chart: once as it is, and twice with one changed candle."""
    name, seed = task
    kind = KINDS[name]
    real = replace(walk_series(500, seed=seed, start=1_300, volatility=0.016), symbol=SYMBOL)
    count = int(1_000 / kind.style.spacing)
    shown = real.slice(480 - count, 480)
    found, seconds = Counter[str](charts=1), []
    report, took = _judge(kind, real, shown, {})
    seconds.append(took)
    market = report["market"]
    found["found"] += market["state"] in ("agrees", "partly")
    found["called changed"] += market["state"] in ("changed", "differs")
    found.update({key: market.get(key, 0) for key in ("alike", "unclear", "different_count")})
    dice = np.random.default_rng(seed)
    for _ in range(2):
        place, bar = int(dice.integers(5, count - 5)), None
        bar = shown.candles[place]
        close = bar.close * float(dice.choice(FACTORS))
        values = (bar.open, max(bar.high, close), min(bar.low, close), close)
        report, took = _judge(kind, real, shown, {place: values})
        seconds.append(took)
        found["changes"] += 1
        found["changes named"] += bar.timestamp.isoformat() in (report["market"].get("different") or [])
        drawing = report["drawing"]
        found["changes not clear"] += bool(drawing) and drawing["marks"][_place(drawing, bar.timestamp)] == "unclear"
    return name, found, seconds


def _place(drawing: dict[str, Any], moment: datetime) -> int:
    times = [t if t is None else str(t)[:16] for t in drawing["times"]]
    wanted = moment.isoformat()[:16]
    return times.index(wanted) if wanted in times else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--charts", type=int, default=10, help="random series for each kind of chart")
    parser.add_argument("--json", type=Path, help="also write the result to this file")
    options = parser.parse_args()
    totals, seconds = {name: Counter[str]() for name in KINDS}, []
    with ProcessPoolExecutor() as pool:
        for name, found, took in pool.map(measure, product(KINDS, range(1, options.charts + 1))):
            totals[name].update(found)
            seconds += took
    rows = [{"kind": name, **{key: totals[name][key] for key in _KEYS}} for name in KINDS]
    print(f"{'':50}{'found':>8}{'alike':>7}{'unclear':>9}{'wrongly named':>15}{'changes named':>15}{'not clear':>11}")
    for row in rows:
        print(
            f"{row['kind']:50}{row['found']:>5}/{row['charts']:<2}{row['alike']:>7}{row['unclear']:>9}"
            f"{row['different_count']:>15}{row['changes named']:>12}/{row['changes']:<2}{row['changes not clear']:>11}"
        )
    typical = round(statistics.median(seconds), 2)
    print(f"A picture takes {typical} s, typically.")
    if options.json:
        result = {"checked_at": datetime.now(UTC).isoformat(), "seconds_for_a_picture": typical, "rows": rows}
        options.json.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return 0


_KEYS = (
    "charts", "found", "called changed", "alike", "unclear", "different_count", "changes", "changes named",
    "changes not clear",
)  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
