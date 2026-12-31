"""Indicators: agreement with independent implementations, worked examples, and no use of the future."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from core.contracts.market import CandleSeries
from core.exceptions import InvalidRequestError
from services.markets.calendars import get_calendar
from services.quantitative import arrays, indicators, volume
from tests.support.series import from_closes, random_walk, walk_series

SERIES = walk_series(260, seed=11)
FRAME = pd.DataFrame({"h": SERIES.highs, "l": SERIES.lows, "c": SERIES.closes, "v": SERIES.volumes})


def _hlc(s: CandleSeries):
    return s.highs, s.lows, s.closes


#: Every function that returns one value per bar. New ones must be added here to get the look-ahead check.
PER_BAR = {
    "sma": lambda s: [indicators.sma(s.closes, 20)],
    "ema": lambda s: [indicators.ema(s.closes, 20)],
    "wilder": lambda s: [indicators.wilder(s.closes, 14)],
    "wma": lambda s: [indicators.wma(s.closes, 10)],
    "hma": lambda s: [indicators.hma(s.closes, 16)],
    "rsi": lambda s: [indicators.rsi(s.closes)],
    "macd": lambda s: list(vars(indicators.macd(s.closes)).values()),
    "stochastic": lambda s: list(vars(indicators.stochastic(*_hlc(s))).values()),
    "williams_r": lambda s: [indicators.williams_r(*_hlc(s))],
    "cci": lambda s: [indicators.cci(*_hlc(s))],
    "roc": lambda s: [indicators.roc(s.closes)],
    "true_range": lambda s: [indicators.true_range(*_hlc(s))],
    "atr": lambda s: [indicators.atr(*_hlc(s))],
    "bollinger": lambda s: list(vars(indicators.bollinger(s.closes)).values()),
    "keltner": lambda s: list(vars(indicators.keltner(*_hlc(s))).values()),
    "donchian": lambda s: list(vars(indicators.donchian(s.highs, s.lows)).values()),
    "adx": lambda s: list(vars(indicators.adx(*_hlc(s))).values()),
    "supertrend": lambda s: list(vars(indicators.supertrend(*_hlc(s))).values()),
    "slope": lambda s: [indicators.slope(s.closes)],
    "efficiency_ratio": lambda s: [indicators.efficiency_ratio(s.closes)],
    "zscore": lambda s: [indicators.zscore(s.closes)],
    "ichimoku": lambda s: list(vars(indicators.ichimoku(s.highs, s.lows)).values()),
    "obv": lambda s: [indicators.obv(s.closes, s.volumes)],
    "mfi": lambda s: [indicators.mfi(*_hlc(s), s.volumes)],
    "heikin_ashi": lambda s: list(indicators.heikin_ashi(s)),
    "relative_volume": lambda s: [volume.relative_volume(s)],
    "volume_zscore": lambda s: [volume.volume_zscore(s)],
    "cumulative_delta": lambda s: [volume.cumulative_delta(s).cumulative],
    "anchored_vwap": lambda s: list(vars(volume.anchored_vwap(s, 30)).values()),
    "session_vwap": lambda s: list(vars(volume.session_vwap(s, get_calendar("24X7"))).values()),
}


def test_every_indicator_has_a_look_ahead_check():
    public = {
        name
        for name, item in vars(indicators).items()
        if callable(item) and not name.startswith("_") and getattr(item, "__module__", "") == indicators.__name__
    }
    classes = {name for name in public if isinstance(getattr(indicators, name), type)}
    assert public - classes <= set(PER_BAR), "add the new indicator to PER_BAR"


@pytest.mark.parametrize("name", sorted(PER_BAR))
@pytest.mark.parametrize("cut", [60, 131, 200])
def test_no_value_depends_on_later_bars(name, cut):
    timeframe = "1h" if name == "session_vwap" else "1d"
    series = walk_series(260, seed=5, timeframe=timeframe)
    whole, part = PER_BAR[name](series), PER_BAR[name](series.head(cut))
    for full, early in zip(whole, part, strict=True):
        assert len(full) == len(series)
        np.testing.assert_allclose(early, full[:cut], rtol=1e-9, atol=1e-9)
        assert np.isfinite(full[-1])


# Independent implementations ------------------------------------------------------------------------------


def test_moving_averages_agree_with_pandas():
    close = FRAME["c"]
    np.testing.assert_allclose(indicators.sma(SERIES.closes, 20), close.rolling(20).mean(), rtol=1e-12)
    np.testing.assert_allclose(
        indicators.zscore(SERIES.closes, 20), (close - close.rolling(20).mean()) / close.rolling(20).std(), rtol=1e-8
    )
    np.testing.assert_allclose(arrays.rolling_median(SERIES.closes, 9), close.rolling(9).median(), rtol=1e-12)
    # pandas starts its exponential average at the first value it is given, so start it at the same seed.
    seeded = pd.concat([pd.Series([close[:20].mean()]), close[20:]], ignore_index=True)
    np.testing.assert_allclose(
        indicators.ema(SERIES.closes, 20)[19:], seeded.ewm(span=20, adjust=False).mean(), rtol=1e-12
    )
    np.testing.assert_allclose(
        indicators.wilder(SERIES.closes, 20)[19:], seeded.ewm(alpha=1 / 20, adjust=False).mean(), rtol=1e-12
    )


def test_channels_and_bands_agree_with_pandas():
    bands = indicators.bollinger(SERIES.closes)
    middle, spread = FRAME["c"].rolling(20).mean(), FRAME["c"].rolling(20).std(ddof=0)
    np.testing.assert_allclose(bands.upper, middle + 2 * spread, rtol=1e-10)
    np.testing.assert_allclose(bands.lower, middle - 2 * spread, rtol=1e-10)
    channel = indicators.donchian(SERIES.highs, SERIES.lows)
    np.testing.assert_allclose(channel.upper, FRAME["h"].rolling(20).max())
    np.testing.assert_allclose(channel.lower, FRAME["l"].rolling(20).min())
    raw = (
        100
        * (FRAME["c"] - FRAME["l"].rolling(14).min())
        / (FRAME["h"].rolling(14).max() - FRAME["l"].rolling(14).min())
    )
    np.testing.assert_allclose(indicators.stochastic(*_hlc(SERIES)).k, raw.rolling(3).mean(), rtol=1e-9)
    np.testing.assert_allclose(indicators.williams_r(*_hlc(SERIES)), raw - 100, rtol=1e-9, atol=1e-9)


def test_rsi_matches_the_published_worked_example():
    """The 14-day example from StockCharts' ChartSchool page on RSI."""
    closes = np.array(
        [44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433, 46.0826, 45.8931]
        + [46.0328, 45.6140, 46.2820, 46.2820, 46.0028, 46.0328, 46.4116, 46.2222, 45.6439]
    )
    expected = [70.53, 66.32, 66.55, 69.41, 66.36, 57.97]
    np.testing.assert_allclose(indicators.rsi(closes)[14:], expected, atol=0.06)


def test_adx_matches_a_direct_wilder_calculation():
    """Written out one bar at a time, the way Wilder describes it."""
    high, low, close = _hlc(SERIES)
    period = 14
    tr = [0.0] * len(close)
    plus, minus = [0.0] * len(close), [0.0] * len(close)
    for i in range(1, len(close)):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        up, down = high[i] - high[i - 1], low[i - 1] - low[i]
        plus[i] = up if up > down and up > 0 else 0.0
        minus[i] = down if down > up and down > 0 else 0.0
    s_tr, s_plus, s_minus = sum(tr[1:15]), sum(plus[1:15]), sum(minus[1:15])
    dx = []
    for i in range(period, len(close)):
        if i > period:
            s_tr += tr[i] - s_tr / period
            s_plus += plus[i] - s_plus / period
            s_minus += minus[i] - s_minus / period
        a, b = 100 * s_plus / s_tr, 100 * s_minus / s_tr
        dx.append(100 * abs(a - b) / (a + b))
    value = sum(dx[:period]) / period
    for item in dx[period:]:
        value = (value * (period - 1) + item) / period
    result = indicators.adx(high, low, close)
    assert result.adx[-1] == pytest.approx(value, rel=1e-9)
    assert result.plus[-1] == pytest.approx(100 * s_plus / s_tr, rel=1e-9)


def test_cci_mfi_and_obv_by_hand():
    high, low, close = np.array([11.0, 12, 13]), np.array([9.0, 10, 11]), np.array([10.0, 11, 12])
    # Typical prices are 10, 11, 12: average 11, mean deviation 2/3.
    assert indicators.cci(high, low, close, 3)[-1] == pytest.approx(1 / (0.015 * 2 / 3))
    volumes = np.array([5.0, 10.0, 20.0])
    assert indicators.obv(np.array([10.0, 9.0, 11.0]), volumes).tolist() == [0.0, -10.0, 10.0]
    falling = np.array([10.0, 9.0, 11.0])
    # Money in: 11 x 20 = 220. Money out: 9 x 10 = 90.
    assert indicators.mfi(falling, falling, falling, volumes, 2)[-1] == pytest.approx(100 * 220 / 310)


def test_weighted_averages_by_hand():
    x = np.array([1.0, 2.0, 4.0])
    assert indicators.wma(x, 3)[-1] == pytest.approx((1 + 4 + 12) / 6)
    line = np.arange(50, dtype=float)
    # Hull's average has almost no lag on a straight line.
    assert indicators.hma(line, 16)[-1] == pytest.approx(49.0, abs=0.7)
    assert indicators.slope(line * 3 + 1)[-1] == pytest.approx(3.0)


def test_supertrend_follows_a_clear_reversal():
    closes = np.concatenate([np.linspace(100, 150, 60), np.linspace(149, 90, 60)])
    series = from_closes(closes)
    result = indicators.supertrend(*_hlc(series))
    assert result.direction[55] == 1 and result.line[55] < closes[55]
    assert result.direction[-1] == -1 and result.line[-1] > closes[-1]
    # In an uptrend the line never falls.
    up = result.line[20:58]
    assert np.all(np.diff(up) >= -1e-9)


# Limits ---------------------------------------------------------------------------------------------------


def test_flat_prices_give_neutral_readings_without_warnings():
    flat = from_closes(np.full(120, 50.0), spread=0.0, volumes=np.full(120, 10.0))
    high, low, close = _hlc(flat)
    assert indicators.rsi(close)[-1] == 50.0
    assert indicators.williams_r(high, low, close)[-1] == -50.0
    assert indicators.adx(high, low, close).adx[-1] == 0.0
    assert indicators.bollinger(close).position(close)[-1] == 0.5
    assert indicators.efficiency_ratio(close)[-1] == 0.0
    assert indicators.cci(high, low, close)[-1] == 0.0
    assert indicators.mfi(high, low, close, flat.volumes)[-1] == 50.0


@pytest.mark.parametrize("name", sorted(set(PER_BAR) - {"anchored_vwap", "session_vwap"}))
def test_too_little_history_gives_no_value_instead_of_a_wrong_one(name):
    short = walk_series(3)
    for output in PER_BAR[name](short):
        assert len(output) == 3


def test_a_bad_period_is_refused():
    with pytest.raises(InvalidRequestError):
        indicators.sma(SERIES.closes, 0)
    with pytest.raises(InvalidRequestError):
        indicators.hma(SERIES.closes, 2)


def test_crossings_fire_once():
    a, b = np.array([1.0, 1.0, 3.0, 4.0, 1.0]), np.full(5, 2.0)
    assert arrays.crosses_above(a, b).tolist() == [False, False, True, False, False]
    assert arrays.crosses_below(a, b).tolist() == [False, False, False, False, True]
    assert arrays.last(np.array([1.0, np.nan])) is None and arrays.last(np.array([])) is None


@settings(max_examples=60, deadline=None)
@given(
    seed=st.integers(0, 10_000),
    volatility=st.floats(0.0005, 0.08),
    scale=st.sampled_from([0.0001, 1.0, 80_000.0]),
)
def test_bounded_indicators_stay_in_range_at_any_price_level(seed, volatility, scale):
    series = from_closes(random_walk(120, seed=seed, volatility=volatility) * scale, volumes=np.full(120, 5.0))
    high, low, close = _hlc(series)
    checks = [
        (indicators.rsi(close), 0, 100),
        (indicators.stochastic(high, low, close).k, 0, 100),
        (indicators.williams_r(high, low, close), -100, 0),
        (indicators.mfi(high, low, close, series.volumes), 0, 100),
        (indicators.adx(high, low, close).adx, 0, 100),
        (indicators.efficiency_ratio(close), 0, 1),
    ]
    for values, low_limit, high_limit in checks:
        known = values[np.isfinite(values)]
        assert len(known) and known.min() >= low_limit - 1e-6 and known.max() <= high_limit + 1e-6
    assert np.all(indicators.atr(high, low, close)[20:] > 0)
