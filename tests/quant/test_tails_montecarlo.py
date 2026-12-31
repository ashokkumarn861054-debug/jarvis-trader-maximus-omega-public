"""Loss measures and simulations."""

from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy import stats

from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative import montecarlo, tails
from services.quantitative.volatility import ewma_next_variance
from tests.support.series import random_walk

NORMAL = np.random.default_rng(3).normal(0.0, 0.01, 200_000)
FAT = np.random.default_rng(4).standard_t(3, 20_000) * 0.01


# Value at risk --------------------------------------------------------------------------------------------


def test_all_measures_agree_with_theory_on_normal_returns():
    z = stats.norm.ppf(0.95)
    for estimate in (tails.historical_var, tails.normal_var, tails.cornish_fisher_var):
        assert estimate(NORMAL, 0.95) == pytest.approx(0.01 * z, rel=0.02)
    theory = 0.01 * stats.norm.pdf(z) / 0.05
    assert tails.expected_shortfall(NORMAL, 0.95) == pytest.approx(theory, rel=0.02)
    assert tails.normal_shortfall(NORMAL, 0.95) == pytest.approx(theory, rel=0.02)


def test_expected_shortfall_by_hand():
    returns = np.concatenate([np.full(95, 0.01), [-0.02, -0.03, -0.04, -0.05, -0.06]])
    assert tails.expected_shortfall(returns, 0.95) == pytest.approx(0.04)
    assert tails.expected_shortfall(returns, 0.98) == pytest.approx(0.055)
    # A series without losses has no loss to report.
    assert tails.historical_var(np.full(50, 0.01), 0.95) == 0.0


def test_a_volatility_forecast_can_replace_the_sample():
    assert tails.normal_var(NORMAL, 0.99, volatility=0.03) == pytest.approx(0.03 * stats.norm.ppf(0.99), rel=0.01)


def test_normal_assumption_understates_fat_tails():
    assert tails.historical_var(FAT, 0.999) > 1.5 * tails.normal_var(FAT, 0.999)


@settings(max_examples=80, deadline=None)
@given(seed=st.integers(0, 5000), confidence=st.sampled_from([0.9, 0.95, 0.975, 0.99]))
def test_shortfall_is_never_smaller_than_value_at_risk(seed, confidence):
    returns = np.random.default_rng(seed).standard_t(4, 300) * 0.02
    assert tails.expected_shortfall(returns, confidence) >= tails.historical_var(returns, confidence) * 0.999
    assert tails.historical_var(returns, 0.99) >= tails.historical_var(returns, 0.9)


@pytest.mark.parametrize("confidence", [0.5, 1.0, 95])
def test_bad_confidence_levels_are_refused(confidence):
    with pytest.raises(InvalidRequestError):
        tails.historical_var(NORMAL, confidence)
    with pytest.raises(InsufficientDataError):
        tails.historical_var(NORMAL[:10], 0.95)


def test_var_backtest_accepts_a_right_model_and_rejects_wrong_ones():
    returns = NORMAL[:2000]
    right = tails.backtest_var(returns, np.full(2000, 0.01 * stats.norm.ppf(0.95)))
    assert right.acceptable and right.expected == pytest.approx(100)
    low = tails.backtest_var(returns, np.full(2000, 0.012))
    assert low.kupiec_p_value < 0.01 and not low.acceptable
    # Kupiec's statistic, written out for the same count.
    x, n = low.exceptions, low.observations
    ratio = -2 * ((n - x) * math.log(0.95) + x * math.log(0.05) - (n - x) * math.log(1 - x / n) - x * math.log(x / n))
    assert low.kupiec_p_value == pytest.approx(stats.chi2.sf(ratio, 1))


def test_var_backtest_notices_clustered_losses():
    returns = np.full(1000, 0.001)
    returns[100:125] = returns[600:625] = -0.05
    result = tails.backtest_var(returns, np.full(1000, 0.02))
    assert result.kupiec_p_value > 0.05 and result.independence_p_value < 0.001 and not result.acceptable


# Extreme values -------------------------------------------------------------------------------------------


def test_extreme_value_fit_recovers_the_tail_and_extends_it():
    fit = tails.fit_extremes(FAT, 0.95)
    # A t distribution with 3 degrees of freedom has a tail index of 1/3.
    assert fit.shape == pytest.approx(1 / 3, abs=0.12) and fit.as_dict()["heavy_tailed"]
    truth = -stats.t.ppf(0.001, 3) * 0.01
    assert fit.var(0.999) == pytest.approx(truth, rel=0.12)
    assert fit.shortfall(0.999) > fit.var(0.999)
    assert fit.var(0.99) == pytest.approx(tails.historical_var(FAT, 0.99), rel=0.06)


def test_extreme_value_limits():
    fit = tails.ExtremeValueFit(0.02, 1.2, 0.01, 50, 1000)
    assert fit.shortfall(0.99) is None
    with pytest.raises(InvalidRequestError):
        fit.var(0.90)
    flat = tails.ExtremeValueFit(0.02, 0.0, 0.01, 50, 1000)
    assert flat.var(0.99) == pytest.approx(0.02 + 0.01 * math.log(5))
    with pytest.raises(InsufficientDataError):
        tails.fit_extremes(NORMAL[:200])


# Drawdown -------------------------------------------------------------------------------------------------


def test_drawdown_by_hand():
    result = tails.drawdown(np.array([100.0, 120.0, 90.0, 100.0, 125.0, 110.0]))
    assert result.depth == pytest.approx(0.25)
    assert (result.peak, result.trough, result.recovery, result.longest) == (1, 2, 4, 2)
    assert result.current == pytest.approx(0.12)
    rising = tails.drawdown(np.array([1.0, 2.0, 3.0]))
    assert rising.depth == 0 and rising.recovery is None and rising.average == 0
    with pytest.raises(InvalidRequestError):
        tails.drawdown(np.array([1.0, 0.0]))


@settings(max_examples=100, deadline=None)
@given(st.lists(st.floats(0.1, 1000), min_size=2, max_size=60))
def test_drawdown_matches_brute_force(values):
    equity = np.array(values)
    worst = max((equity[i] - equity[j]) / equity[i] for i in range(len(equity)) for j in range(i, len(equity)))
    assert tails.drawdown(equity).depth == pytest.approx(max(0.0, worst))


# Simulation -----------------------------------------------------------------------------------------------


def test_normal_simulation_has_the_right_spread_and_no_drift():
    returns = NORMAL[:5000] + 0.002
    result = montecarlo.simulate_summary(returns, 25, method="normal", paths=20_000)
    assert result.percentiles["50"] == pytest.approx(0.0, abs=0.003)
    assert result.percentiles["95"] == pytest.approx(math.exp(1.645 * 0.05) - 1, rel=0.05)
    assert result.probability_of_loss == pytest.approx(0.5, abs=0.02)
    with_drift = montecarlo.simulate_summary(returns, 25, method="normal", paths=20_000, zero_drift=False)
    assert with_drift.percentiles["50"] == pytest.approx(math.exp(0.05) - 1, abs=0.005)
    assert "strong assumption" in with_drift.assumptions[1]


@pytest.mark.parametrize("method", ["filtered_bootstrap", "block_bootstrap", "normal"])
def test_a_price_without_a_trend_ends_where_it_began_on_average(method):
    """A log return of zero is not enough: at 5% a day the average price would still gain 3.8% in thirty days."""
    returns = np.random.default_rng(12).normal(0.004, 0.05, 3000)
    ends = montecarlo.simulate_paths(returns, 30, paths=20_000, method=method, drift=0.0)[:, -1]
    noise = ends.std() / math.sqrt(len(ends))
    assert ends.mean() == pytest.approx(1.0, abs=4 * noise)
    assert 4 * noise < 0.01
    rising = montecarlo.simulate_paths(returns, 30, paths=20_000, method=method, drift=0.01)[:, -1]
    assert rising.mean() == pytest.approx(math.exp(0.3), rel=0.02)


def test_block_bootstrap_replays_real_runs():
    returns = np.arange(1, 101) * 1e-4
    growth = montecarlo.simulate_paths(returns, 20, paths=100, block=10, method="block_bootstrap")
    steps = np.diff(np.log(np.concatenate([np.ones((100, 1)), growth], axis=1)), axis=1)
    # Inside a block every step is exactly one unit after the one before.
    np.testing.assert_allclose(np.diff(steps[:, :10], axis=1), 1e-4, atol=1e-12)
    assert np.all((steps > 0.5e-4) & (steps < 100.5e-4))


def changing_market(count: int, seed: int) -> np.ndarray:
    """Fat-tailed moves whose swings grow after large moves and slowly calm down, as real prices do."""
    rng = np.random.default_rng(seed)
    shocks = rng.standard_t(6, count) * math.sqrt(4 / 6)
    out, variance = np.empty(count), 1e-4
    for i, shock in enumerate(shocks):
        out[i] = math.sqrt(variance) * shock
        variance = 3e-6 + 0.10 * out[i] ** 2 + 0.87 * variance
    return out


def test_a_range_follows_how_much_the_price_swings_now():
    calm, wild = NORMAL[:900] * 0.5, NORMAL[900:1000] * 3
    now_wild, now_calm = np.concatenate([calm, wild]), np.concatenate([wild, calm])

    def width(returns, horizon, method="filtered_bootstrap"):
        found = montecarlo.simulate_summary(returns, horizon, method=method, paths=5_000).percentiles
        return found["95"] - found["5"]

    # The first wild moves surprised everybody, so the range after them is a little wider than the swings alone.
    assert 2 * 1.645 * 0.03 < width(now_wild, 1) < 1.4 * 2 * 1.645 * 0.03
    assert width(now_calm, 1) == pytest.approx(2 * 1.645 * 0.005, rel=0.1)
    # The older method sees the same moves in another order, so it cannot tell the two markets apart.
    assert width(now_wild, 1, "block_bootstrap") == pytest.approx(width(now_calm, 1, "block_bootstrap"), rel=0.2)
    # Swings return to their usual level, so far ahead the two markets look more and more alike.
    ratios = [width(now_wild, h) / width(now_calm, h) for h in (1, 21, 250)]
    assert ratios[0] > 4 and ratios[0] > ratios[1] > ratios[2] and ratios[2] < 1.5


@pytest.mark.parametrize("horizon", [1, 5, 21])
def test_the_range_keeps_its_promise_when_the_market_is_nervous(horizon):
    returns = changing_market(4_000, 21)
    ends, nervous = {"filtered_bootstrap": [], "block_bootstrap": []}, []
    for now in range(1_000, len(returns) - horizon, 7):
        known, real = returns[now - 1_000 : now], math.exp(returns[now : now + horizon].sum())
        nervous.append(ewma_next_variance(known) / np.mean(known**2))
        for method, held in ends.items():
            paths = montecarlo.simulate_paths(known, horizon, paths=600, method=method, drift=0.0, seed=now)[:, -1]
            low, high = np.quantile(paths, [0.05, 0.95])
            held.append(low <= real <= high)
    top = np.array(nervous) > np.quantile(nervous, 0.8)
    sized, plain = (np.array(ends[m]) for m in ("filtered_bootstrap", "block_bootstrap"))
    assert sized.mean() == pytest.approx(0.9, abs=0.04)
    assert sized[top].mean() == pytest.approx(0.9, abs=0.06)
    assert plain[top].mean() < sized[top].mean() - 0.05


def test_a_price_that_stood_still_gives_no_absurd_range():
    returns = np.concatenate([NORMAL[:400], np.zeros(200), [0.01]])
    found = montecarlo.simulate_summary(returns, 5, paths=5_000).percentiles
    assert -0.1 < found["5"] < -0.005 and 0.005 < found["95"] < 0.1
    with pytest.raises(InsufficientDataError, match="did not move"):
        montecarlo.simulate_paths(np.zeros(200), 5)


# The record of a range on the past ------------------------------------------------------------------------


def test_the_record_uses_only_what_was_known(monkeypatch):
    returns = np.arange(1, 1501) * 1e-6
    seen = []

    def spy(known, horizon, **rest):
        seen.append((known.copy(), horizon))
        return np.ones((10, horizon))

    monkeypatch.setattr(montecarlo, "simulate_paths", spy)
    record = montecarlo.range_record(returns, 24)
    assert record["periods"] == len(seen) > 40
    begins = [round(known[-1] * 1e6) for known, _ in seen]  # The value of a return is its position, counted from 1.
    assert all(len(known) == min(1_000, begin) for (known, _), begin in zip(seen, begins, strict=True))
    assert begins[0] == 1_500 - 24, "the newest test ends at the newest price"
    assert min(begins) >= 250
    gaps = -np.diff(begins)
    assert np.all(gaps >= 24), "no two periods share a day"
    assert all(math.gcd(int(gap), 7 * 24) == 1 for gap in gaps), "the tests do not all start on the same weekday"


def test_the_record_says_whether_the_range_can_be_trusted():
    returns = changing_market(2_000, 22)
    good = montecarlo.range_record(returns, 5)
    assert good["verdict"] == "held" and good["share"] == round(good["held"] / good["periods"], 4)
    assert good["periods"] > 100 and good["promised"] == 0.9
    # Swings that keep growing or shrinking break a method that does not look at the present.
    growing = NORMAL[:2_000] * np.exp(np.linspace(0, 3, 2_000))
    blind = montecarlo.range_record(growing, 5, method="block_bootstrap")
    assert blind["verdict"] == "too_narrow"
    assert montecarlo.range_record(growing[::-1], 5, method="block_bootstrap")["verdict"] == "too_wide"
    assert montecarlo.range_record(growing, 5)["share"] > blind["share"] + 0.1
    assert montecarlo.range_record(returns[:300], 21)["verdict"] == "too_few"
    nothing = montecarlo.range_record(returns[:200], 5)
    assert (nothing["periods"], nothing["share"], nothing["verdict"]) == (0, None, "too_few")


def test_simulation_is_repeatable_and_bounded():
    returns = NORMAL[:500]
    first = montecarlo.simulate_paths(returns, 10, seed=5)
    np.testing.assert_array_equal(first, montecarlo.simulate_paths(returns, 10, seed=5))
    assert not np.array_equal(first, montecarlo.simulate_paths(returns, 10, seed=6))
    for bad in ({"horizon": 0}, {"horizon": 10, "paths": 50_000}, {"horizon": 10, "method": "magic"}):
        with pytest.raises(InvalidRequestError):
            montecarlo.simulate_paths(returns, **bad)
    with pytest.raises(InsufficientDataError):
        montecarlo.simulate_paths(returns[:20], 10)


def test_path_drawdowns_match_the_single_path_function():
    growth = random_walk(50, volatility=0.03, seed=2)[None, :] / 100.0
    full = np.concatenate([[1.0], growth[0]])
    assert montecarlo.path_drawdowns(growth)[0] == pytest.approx(tails.drawdown(full).depth)


def test_trade_resampling():
    winning = montecarlo.resample_trades([0.02, -0.01] * 30)
    assert winning["probability_of_loss"] < 0.05 and winning["probability_of_ruin"] == 0.0
    losing = montecarlo.resample_trades([0.10, -0.15] * 30)
    assert losing["probability_of_ruin"] > 0.5
    assert losing["drawdown_percentiles"]["99"] >= losing["drawdown_percentiles"]["50"]
    with pytest.raises(InsufficientDataError):
        montecarlo.resample_trades([0.01] * 5)
    with pytest.raises(InvalidRequestError):
        montecarlo.resample_trades([-1.0] * 30)


def test_scenarios_cover_the_same_markets():
    classes = {frozenset(s.shocks) for s in montecarlo.SCENARIOS}
    assert len(classes) == 1
    assert len({s.name for s in montecarlo.SCENARIOS}) == len(montecarlo.SCENARIOS)
