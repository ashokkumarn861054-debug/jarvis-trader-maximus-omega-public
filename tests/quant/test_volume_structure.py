"""Volume profiles, delta, price structure, and patterns, each on a series built to contain them."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from core.contracts.market import OrderBookSnapshot, TradePrint, series_from_arrays
from core.exceptions import InsufficientDataError
from services.markets.calendars import get_calendar
from services.quantitative import structure, volume
from tests.support.series import from_closes, walk_series

NOW = datetime(2026, 6, 10, tzinfo=UTC)


def bars(rows, *, volumes=None, timeframe="1d", start=None):
    o, h, low, c = (np.array(column, dtype=float) for column in zip(*rows, strict=True))
    return series_from_arrays("TEST", timeframe, o, h, low, c, volumes, start=start)


def path(*points: tuple[int, float]) -> np.ndarray:
    """Straight lines between (bar, price) points."""
    index, price = zip(*points, strict=True)
    return np.interp(np.arange(index[-1] + 1), index, price)


# VWAP -----------------------------------------------------------------------------------------------------


def test_session_vwap_restarts_each_day_and_matches_a_direct_sum():
    series = walk_series(72, seed=4, timeframe="1h")
    result = volume.session_vwap(series, get_calendar("24X7"))
    price, traded = volume.typical_price(series), series.volumes
    for i in range(len(series)):
        first = i - i % 24
        weight = traded[first : i + 1]
        mean = np.average(price[first : i + 1], weights=weight)
        spread = np.sqrt(np.average((price[first : i + 1] - mean) ** 2, weights=weight))
        assert result.vwap[i] == pytest.approx(mean)
        assert result.upper[i] == pytest.approx(mean + 2 * spread, abs=1e-5)


def test_session_vwap_in_mumbai_restarts_at_the_local_open():
    # 60 five-minute bars from 14:00 IST on one day would cross the close, so use two short days instead.
    day_one = [datetime(2026, 6, 10, 3, 45, tzinfo=UTC) + timedelta(minutes=15 * i) for i in range(25)]
    day_two = [stamp + timedelta(days=1) for stamp in day_one]
    base = walk_series(50, seed=9, timeframe="15m")
    candles = tuple(
        c.model_copy(update={"timestamp": stamp}) for c, stamp in zip(base.candles, day_one + day_two, strict=True)
    )
    series = replace(base, candles=candles)
    result = volume.session_vwap(series, get_calendar("XNSE"))
    assert result.vwap[25] == pytest.approx(volume.typical_price(series)[25])
    assert result.vwap[24] != pytest.approx(volume.typical_price(series)[24])


def test_anchored_vwap_starts_at_the_anchor():
    series = walk_series(50)
    result = volume.anchored_vwap(series, 20)
    assert np.isnan(result.vwap[19]) and result.vwap[20] == pytest.approx(volume.typical_price(series)[20])
    with pytest.raises(InsufficientDataError):
        volume.anchored_vwap(series, 50)


def test_vwap_is_refused_without_volume_or_intraday_bars():
    with pytest.raises(InsufficientDataError, match="volume"):
        volume.session_vwap(from_closes(np.linspace(1, 2, 40), timeframe="1h"), get_calendar("24X7"))
    with pytest.raises(InsufficientDataError, match="intraday"):
        volume.session_vwap(walk_series(40), get_calendar("24X7"))


# Profiles -------------------------------------------------------------------------------------------------


def test_volume_profile_keeps_all_volume_and_finds_the_busiest_price():
    quiet = [(100 + i, 101 + i, 100 + i, 101 + i) for i in range(10)]
    busy = [(104.0, 105.0, 104.0, 105.0)] * 5
    series = bars(quiet + busy, volumes=[10.0] * 10 + [100.0] * 5)
    profile = volume.volume_profile(series, bins=10)
    assert profile.weights.sum() == pytest.approx(600.0)
    assert 104.0 <= profile.point_of_control <= 105.0
    assert profile.weights[4] == pytest.approx(510.0)
    assert profile.value_area_low <= profile.point_of_control <= profile.value_area_high
    assert profile.value_area_share >= 0.70


def test_volume_profile_places_a_bar_without_range_in_one_level():
    rows = [(10 + i, 10 + i, 10 + i, 10 + i) for i in range(12)]
    profile = volume.volume_profile(bars(rows, volumes=[1.0] * 12), bins=11)
    assert profile.weights.sum() == pytest.approx(12.0) and profile.weights[-1] == pytest.approx(2.0)


def test_market_profile_counts_time_not_volume():
    rows = [(100, 101, 100, 101)] * 9 + [(100, 105, 100, 105)]
    profile = volume.market_profile(bars(rows), bins=5)
    assert profile.weights.tolist() == [10, 10, 1, 1, 1]
    with pytest.raises(InsufficientDataError):
        volume.market_profile(bars([(5, 5, 5, 5)] * 12))


def test_initial_balance_reports_extensions():
    closes = np.concatenate([np.full(4, 100.0), np.linspace(100.5, 110, 20)])
    series = from_closes(closes, timeframe="15m", start=datetime(2026, 6, 10, tzinfo=UTC), spread=0.0)
    result = volume.initial_balance(series, get_calendar("24X7"))
    assert result["complete"] and result["extended_above"] and not result["extended_below"]
    assert result["high"] == 100.0
    with pytest.raises(InsufficientDataError):
        volume.initial_balance(walk_series(30), get_calendar("24X7"))


# Delta and order flow -------------------------------------------------------------------------------------


def test_delta_says_whether_it_was_measured():
    series = bars([(10, 12, 10, 12), (12, 12, 10, 10), (10, 12, 10, 11)] * 4, volumes=[100.0] * 12)
    estimate = volume.cumulative_delta(series)
    assert not estimate.measured and "proxy" in estimate.method
    assert estimate.delta[:3].tolist() == [100.0, -100.0, 0.0]
    measured = volume.cumulative_delta(replace(series, taker_buy_volume=(70.0,) * 12))
    assert measured.measured and measured.delta[0] == pytest.approx(40.0)
    assert measured.cumulative[-1] == pytest.approx(480.0)


def test_trade_delta_by_hand():
    trades = [TradePrint("1", 100.0, 3.0, NOW, True), TradePrint("2", 102.0, 1.0, NOW, False)]
    result = volume.trade_delta(trades)
    assert (result["delta"], result["imbalance"], result["vwap"]) == (2.0, 0.5, 100.5)
    with pytest.raises(InsufficientDataError):
        volume.trade_delta([])


def book(bid, bid_size, ask, ask_size):
    return OrderBookSnapshot("TEST", ((bid, bid_size),), ((ask, ask_size),), "test", NOW)


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (book(100, 15, 101, 10), 5.0),  # more waiting buyers
        (book(100, 10, 101, 14), -4.0),  # more waiting sellers
        (book(100.5, 7, 101, 10), 7.0),  # a better bid arrives
        (book(99.5, 7, 101, 10), -10.0),  # the best bid disappears
        (book(100, 10, 100.5, 6), -6.0),  # a better offer arrives
        (book(100, 10, 101.5, 6), 10.0),  # the best offer is taken
    ],
)
def test_order_flow_imbalance_rules(after, expected):
    assert volume.order_flow_imbalance([book(100, 10, 101, 10), after]).tolist() == [expected]


def test_price_flow_divergence_needs_a_new_extreme():
    price = np.linspace(100, 120, 40)
    fading = np.concatenate([np.linspace(0, 50, 25), np.linspace(49, 20, 15)])
    found = volume.price_flow_divergence(price, fading)
    assert found is not None and found.kind == "bearish"
    assert volume.price_flow_divergence(price, np.linspace(0, 50, 40)) is None
    assert volume.price_flow_divergence(price[::-1], -fading).kind == "bullish"


# Swings and trend structure -------------------------------------------------------------------------------


ZIGZAG = path((0, 100), (10, 110), (20, 104), (30, 118), (40, 111), (50, 126), (60, 119), (66, 124))


def test_swings_are_confirmed_later_than_they_happen():
    series = from_closes(ZIGZAG, spread=0.0)
    swings = structure.find_swings(series.highs, series.lows)
    # A bar opens at the last close, so the bar after a turn shares its extreme and the first one counts.
    assert [(s.index, s.is_high) for s in swings] == [
        (10, True), (20, False), (30, True), (40, False), (50, True), (60, False)
    ]  # fmt: skip
    assert all(s.confirmed_at == s.index + 3 for s in swings)


def test_uptrend_labels_and_change_of_character():
    rising = structure.market_structure(from_closes(ZIGZAG, spread=0.0))
    assert rising.trend == 1 and {label for _, label, _ in rising.labels} == {"HH", "HL"}
    falling = np.concatenate([ZIGZAG, np.linspace(123, 100, 20)])
    turned = structure.market_structure(from_closes(falling, spread=0.0))
    assert turned.trend == -1
    first_down = next(b for b in turned.breaks if b.direction == -1)
    assert first_down.event is structure.StructureEvent.CHANGE_OF_CHARACTER and first_down.level == 119.0


def test_structure_never_changes_its_past():
    """What was known at a bar is the same when later bars are added. Repainting would make backtests lie."""
    series = walk_series(300, seed=21)
    whole = structure.market_structure(series)
    sweeps = structure.liquidity_sweeps(series)
    for cut in (80, 150, 222):
        early = structure.market_structure(series.head(cut))
        assert early.breaks == tuple(b for b in whole.breaks if b.index < cut)
        assert structure.liquidity_sweeps(series.head(cut)) == [s for s in sweeps if s.index < cut]
    gaps = [(g.index, g.low, g.high) for g in structure.fair_value_gaps(series)]
    early_gaps = [(g.index, g.low, g.high) for g in structure.fair_value_gaps(series.head(150))]
    assert early_gaps == [g for g in gaps if g[0] < 150]


# Levels ---------------------------------------------------------------------------------------------------


def test_levels_appear_where_price_turned_several_times():
    waves = path((0, 100), (8, 110), (16, 100), (24, 110.2), (32, 99.9), (40, 109.9), (48, 100.1), (54, 105))
    levels = structure.price_levels(from_closes(waves, spread=0.001))
    support, resistance = structure.nearest_levels(levels)
    assert support is not None and support.price == pytest.approx(100, abs=0.4) and support.touches >= 3
    assert resistance is not None and resistance.price == pytest.approx(110, abs=0.4)
    assert structure.nearest_levels([]) == (None, None)


def test_fibonacci_levels_follow_the_direction_of_the_move():
    up = structure.fibonacci_levels(from_closes(np.linspace(100, 200, 50), spread=0.0))
    assert up["direction"] == "up" and up["levels"]["0.382"] == pytest.approx(200 - 38.2)
    down = structure.fibonacci_levels(from_closes(np.linspace(200, 100, 50), spread=0.0))
    assert down["direction"] == "down" and down["levels"]["0.618"] == pytest.approx(161.8)


def test_gap_is_marked_filled_only_after_price_returns():
    flat = [(100, 101, 99, 100)] * 20
    jump = [*flat, (100, 106, 100, 106), (106, 108, 105, 107)]
    gap = structure.fair_value_gaps(bars(jump))[-1]
    assert (gap.direction, gap.low, gap.high, gap.filled) == (1, 101.0, 105.0, False)
    back = structure.fair_value_gaps(bars([*jump, (107, 107, 100, 101)]))
    assert next(g for g in back if g.index == 21).filled


def test_sweep_below_a_low_that_closes_back_above_it():
    rows = [(c, c + 0.4, c - 0.4, c) for c in path((0, 105), (12, 105), (20, 100), (30, 104))]
    rows.append((103.0, 103.2, 98.5, 102.5))
    found = structure.liquidity_sweeps(bars(rows, volumes=[10.0] * 30 + [50.0, 40.0]))
    assert found[-1].direction == 1 and found[-1].level == pytest.approx(99.6)
    assert found[-1].volume_ratio == pytest.approx(40 / ((19 * 10 + 50) / 20))
    rows[-1] = (103.0, 103.2, 98.5, 99.0)
    assert not [s for s in structure.liquidity_sweeps(bars(rows)) if s.index == len(rows) - 1]


# Patterns -------------------------------------------------------------------------------------------------


def _after_fall(*shape):
    fall = [(100 - i, 100.2 - i, 98.8 - i, 99 - i) for i in range(20)]
    return bars([*fall, *shape])


def _names(series):
    return {(p.name, p.direction) for p in structure.candle_patterns(series, lookback=1)}


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        ([(80.0, 80.1, 77.0, 80.05)], ("doji", 0)),
        ([(80.0, 80.55, 77.5, 80.5)], ("hammer", 1)),
        ([(80.0, 82.5, 79.95, 80.5)], ("inverted_hammer", 1)),
        ([(79.9, 82.0, 79.8, 81.9)], ("bullish_engulfing", 1)),
    ],
)
def test_reversal_candles_after_a_fall(shape, expected):
    assert expected in _names(_after_fall(*shape))


def test_reversal_candles_after_a_rise():
    rise = [(100 + i, 101.2 + i, 99.8 + i, 101 + i) for i in range(20)]
    assert ("shooting_star", -1) in _names(bars([*rise, (120.0, 122.5, 119.45, 119.5)]))
    assert ("hanging_man", -1) in _names(bars([*rise, (120.0, 120.55, 117.5, 120.5)]))
    assert ("bearish_engulfing", -1) in _names(bars([*rise, (120.1, 120.2, 118.0, 118.1)]))
    assert ("three_white_soldiers", 1) in _names(bars(rise))
    star = [*rise, (120.2, 120.5, 119.9, 120.1), (119.9, 120.0, 117.0, 117.2)]
    assert ("evening_star", -1) in _names(bars(star))


def test_the_same_shape_in_a_flat_market_is_not_a_reversal():
    flat = [(100, 100.5, 99.5, 100.1 if i % 2 else 99.9) for i in range(20)]
    names = {name for name, _ in _names(bars([*flat, (100.0, 100.55, 97.5, 100.5)]))}
    assert "hammer" not in names


def test_double_top_and_its_confirmation():
    points = path((0, 100), (15, 120), (25, 110), (35, 120), (42, 112))
    open_pattern = next(p for p in structure.chart_patterns(from_closes(points)) if p.name == "double_top")
    assert open_pattern.direction == -1 and not open_pattern.confirmed
    assert open_pattern.trigger == pytest.approx(110, abs=0.5)
    assert open_pattern.measured_target == pytest.approx(100, abs=1.0)
    broken = np.concatenate([points, [110.5, 108.0]])
    confirmed = next(p for p in structure.chart_patterns(from_closes(broken)) if p.name == "double_top")
    assert confirmed.confirmed


def test_head_and_shoulders_and_triangle():
    head = path((0, 100), (10, 112), (18, 106), (28, 120), (38, 106), (46, 112), (54, 104))
    found = {p.name: p for p in structure.chart_patterns(from_closes(head))}
    assert found["head_and_shoulders"].confirmed and found["head_and_shoulders"].direction == -1
    wedge = path((0, 100), (6, 120), (14, 104), (22, 120), (29, 109), (36, 120), (42, 114), (45, 116.5))
    triangle = next(p for p in structure.chart_patterns(from_closes(wedge)) if "triangle" in p.name)
    assert triangle.name == "ascending_triangle" and triangle.direction == 1 and not triangle.confirmed


def test_breakout_details():
    quiet = 100 + 0.5 * np.sin(np.arange(60))
    series = from_closes(np.concatenate([quiet, [104.0]]), volumes=[10.0] * 60 + [30.0])
    found = structure.detect_breakout(series)
    assert found is not None and found.direction == 1 and found.held
    assert found.volume_ratio == pytest.approx(3.0) and found.margin_atr > 1
    failed = structure.detect_breakout(from_closes(np.concatenate([quiet, [104.0, 100.0]])))
    assert failed is not None and not failed.held
    assert structure.detect_breakout(from_closes(quiet)) is None


def test_bearish_divergence_between_price_and_an_oscillator():
    prices = path((0, 100), (20, 120), (30, 112), (44, 124), (50, 120))
    oscillator = path((0, 50), (20, 80), (30, 50), (44, 65), (50, 50))
    found = structure.oscillator_divergence(from_closes(prices), oscillator)
    assert found is not None and found[0] == -1 and found[1]["second_oscillator"] < found[1]["first_oscillator"]
    agreeing = path((0, 50), (20, 65), (30, 50), (44, 80), (50, 50))
    assert structure.oscillator_divergence(from_closes(prices), agreeing) is None


def test_an_order_block_is_the_last_opposite_bar_before_a_large_move():
    quiet = [(100, 100.5, 99.5, 100)] * 30
    jump = [*quiet, (100, 100.2, 99.4, 99.6), (99.6, 104, 99.6, 104), (104, 104.5, 103.5, 104)]
    block = structure.order_blocks(bars(jump))[-1]
    assert (block.index, block.direction, block.low, block.high, block.revisited) == (30, 1, 99.4, 100.2, False)
    # The move itself is enough to find it: later bars are not used.
    assert structure.order_blocks(bars(jump[:32]))[-1].index == 30
    back = structure.order_blocks(bars([*jump, (104, 104, 100, 101)]))
    assert next(b for b in back if b.index == 30).revisited
    assert structure.order_blocks(bars(quiet)) == []
    assert structure.order_blocks(bars(quiet[:20])) == []
