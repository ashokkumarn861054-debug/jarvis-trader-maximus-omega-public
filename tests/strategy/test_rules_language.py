"""The rule language: correct values, no way out of it, and no view of the future."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.exceptions import InvalidRequestError
from services.quantitative import indicators
from services.research.rules import compile_rule, language_reference
from tests.support.series import from_closes, walk_series

SERIES = walk_series(400, seed=11)


def test_values_match_pandas():
    close = pd.Series(SERIES.closes)
    expected = (close > close.rolling(50).mean()) & (close.pct_change(5) * 100 < 3)
    found = compile_rule("close > sma(close, 50) and change(close, 5) < 3").evaluate(SERIES)
    assert np.array_equal(found[60:], expected.to_numpy()[60:]) and not found[:50].any()


def test_logic_and_chained_comparisons():
    value = indicators.rsi(SERIES.closes, 14)
    found = compile_rule("30 <= rsi(14) < 60 and not close < open").evaluate(SERIES)
    expected = (value >= 30) & (value < 60) & (SERIES.closes >= SERIES.opens)
    assert np.array_equal(found[112:], expected[112:])
    either = compile_rule("rsi(14) < 30 or rsi(14) > 70").evaluate(SERIES)
    assert np.array_equal(either[112:], ((value < 30) | (value > 70))[112:])


def test_crossings_and_earlier_values():
    fast, slow = indicators.ema(SERIES.closes, 5), indicators.ema(SERIES.closes, 20)
    crossed = compile_rule("crosses_above(ema(close, 5), ema(close, 20))").evaluate(SERIES)
    for i in np.flatnonzero(crossed):
        assert fast[i] > slow[i] and fast[i - 1] <= slow[i - 1]
    breakout = compile_rule("close > previous(highest(high, 20), 1)").evaluate(SERIES)
    for i in np.flatnonzero(breakout):
        assert SERIES.closes[i] > SERIES.highs[i - 20 : i].max()


@pytest.mark.parametrize(
    "text",
    [
        "__import__('os').system('true')", "close.__class__", "().__class__.__bases__ > 1", "[x for x in close]",
        "lambda: close", "exec('1') > 0", "eval('1') > 0", "open('/etc/passwd') > 0", "print(close) > 0",
        "close > 'a'", "f'{close}' > 1", "close[0] > 1", "close if close > 1 else open", "(x := close) > 1",
        "2 ** 9999 > 1", "close % 2 > 1", "close == 1", "close != 1", "close is 1", "close in (1, 2)",
        "close > 1e999", "close > 1" + "0" * 400, "close > True", "close > None", "sma(close, 0) > 1",
        "sma(close, 501) > 1", "sma(close, 2.5) > 1", "sma(close, rsi(14)) > 1", "sma(close) > 1",
        "sma(close, n=5) > 1", "sma(*close) > 1", "rsi(1) > 1", "unknown > 1", "nothing(close, 5) > 1", "close",
        "close + 1", "", "   ",
        "(close > 1) + 1 > 0", "not close", "close and open", "(" * 400 + "close", "close > 1 and " * 40 + "close > 1",
        "close > 1; close > 2", "import os", "close > \x00 1", "sma(close > 1, 5) > 1", "-(close > 1) > 0",
    ],
)  # fmt: skip
def test_everything_outside_the_language_is_refused(text):
    with pytest.raises(InvalidRequestError):
        compile_rule(text)


@pytest.mark.parametrize(
    "text",
    [
        "close > sma(close, 50)", "ema(close, 10) > ema(close, 30)", "rsi(14) < 45", "adx(14) > 18", "atr(14) > 1",
        "macd_histogram() > 0", "close > upper_band(20)", "close < lower_band(20)", "zscore(close, 20) < -1",
        "stdev(close, 20) > 1", "volume > 1.5 * sma(volume, 20)", "lowest(low, 10) > previous(lowest(low, 10), 10)",
        "crosses_below(close, sma(close, 20))", "(high - low) / close > 0.01",
    ],
)  # fmt: skip
def test_no_rule_changes_when_later_bars_arrive(text):
    rule = compile_rule(text)
    whole = rule.evaluate(SERIES)
    assert whole.any() and not whole.all()
    for cut in (200, 301, 399):
        assert np.array_equal(rule.evaluate(SERIES.head(cut)), whole[:cut])


def test_volume_rules_need_volume():
    with pytest.raises(InvalidRequestError, match="volume"):
        compile_rule("volume > 0").evaluate(from_closes([1.0, 2.0, 3.0]))


def test_every_function_is_described():
    names = {row["name"] for row in language_reference()}
    assert {"close", "sma", "crosses_above", "macd_histogram"} <= names
    assert all(row["description"] for row in language_reference())
