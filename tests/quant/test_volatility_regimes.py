"""Volatility and regimes checked against the arch package, statsmodels, and series with a known answer."""

from __future__ import annotations

import math
import warnings

import numpy as np
import pytest

from core.contracts.market import series_from_arrays
from core.exceptions import InsufficientDataError
from services.markets.calendars import get_calendar
from services.quantitative import regimes, volatility
from services.quantitative.arrays import log_returns
from services.quantitative.regimes import Regime
from tests.support.series import from_closes, random_walk, walk_series

arch = pytest.importorskip("arch")


def garch_path(n=2500, *, omega=0.02, alpha=0.08, beta=0.90, seed=3):
    rng = np.random.default_rng(seed)
    out, variance = np.empty(n), omega / (1 - alpha - beta)
    for i in range(n):
        out[i] = math.sqrt(variance) * rng.normal()
        variance = omega + alpha * out[i] ** 2 + beta * variance
    return out * 0.01


RETURNS = garch_path()


# Estimators -----------------------------------------------------------------------------------------------


def intraday_bars(days=1500, steps=200, *, volatility=0.02, gap=0.0, seed=2):
    """Bars sampled from a fine random walk, so the true volatility is known."""
    rng = np.random.default_rng(seed)
    moves = rng.normal(0, volatility / math.sqrt(steps), size=(days, steps))
    jumps = rng.normal(0, gap, days) if gap else np.zeros(days)
    opens, highs, lows, closes = (np.empty(days) for _ in range(4))
    level = 0.0
    for d in range(days):
        level += jumps[d]
        route = level + np.concatenate([[0.0], np.cumsum(moves[d])])
        opens[d], highs[d], lows[d], closes[d] = route[0], route.max(), route.min(), route[-1]
        level = route[-1]
    return series_from_arrays("TEST", "1d", *(100 * np.exp(v) for v in (opens, highs, lows, closes)))


def test_all_estimators_recover_a_known_volatility():
    series = intraday_bars()
    assert volatility.close_to_close(series) == pytest.approx(0.02, rel=0.06)
    # High-low estimators read slightly low because a sampled path misses the true extremes.
    for estimate in (volatility.parkinson, volatility.garman_klass, volatility.yang_zhang):
        assert estimate(series) == pytest.approx(0.02, rel=0.09)


def test_only_gap_aware_estimators_see_overnight_risk():
    series = intraday_bars(gap=0.02)
    total = math.hypot(0.02, 0.02)
    assert volatility.yang_zhang(series) == pytest.approx(total, rel=0.07)
    assert volatility.close_to_close(series) == pytest.approx(total, rel=0.06)
    assert volatility.parkinson(series) == pytest.approx(0.02, rel=0.09)


def test_annualising_depends_on_timeframe_and_market():
    """The old release multiplied by the square root of 252 whatever the bars were."""
    nyse, crypto = get_calendar("XNYS"), get_calendar("24X7")
    daily, hourly = walk_series(50), walk_series(50, timeframe="1h")
    assert volatility.annualisation(daily, nyse) == pytest.approx(math.sqrt(252), rel=0.01)
    assert volatility.annualisation(daily, crypto) == pytest.approx(math.sqrt(365))
    assert volatility.annualisation(hourly, crypto) == pytest.approx(math.sqrt(365 * 24))


def test_ewma_variance_is_known_before_the_return():
    result = volatility.ewma_variance(RETURNS)
    changed = RETURNS.copy()
    changed[-1] = 1.0
    np.testing.assert_allclose(volatility.ewma_variance(changed), result)
    expected = 0.94 * result[100] + 0.06 * RETURNS[100] ** 2
    assert result[101] == pytest.approx(expected)


def test_volatility_percentile_rises_after_a_shock():
    calm = random_walk(300, volatility=0.005, seed=4)
    wild = calm[-1] * np.exp(np.cumsum(np.random.default_rng(5).normal(0, 0.04, 25)))
    assert volatility.volatility_percentile(from_closes(np.concatenate([calm, wild]))) > 0.95
    settled = wild[-1] * np.exp(np.cumsum(np.random.default_rng(6).normal(0, 0.002, 40)))
    assert volatility.volatility_percentile(from_closes(np.concatenate([calm, wild, settled]))) < 0.05


# Clustering and GARCH -------------------------------------------------------------------------------------


def test_clustering_test_matches_statsmodels():
    from statsmodels.stats.diagnostic import het_arch

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        statistic, p, *_ = het_arch(RETURNS - RETURNS.mean(), nlags=5)
    ours = volatility.arch_test(RETURNS, 5)
    assert ours.statistic == pytest.approx(statistic, rel=1e-8) and ours.p_value == pytest.approx(p, rel=1e-6)
    assert ours.clustered
    assert not volatility.arch_test(np.random.default_rng(1).normal(size=800)).clustered


@pytest.mark.parametrize("returns", [RETURNS, garch_path(900, alpha=0.15, beta=0.7, seed=8)])
def test_garch_matches_the_arch_package(returns):
    ours = volatility.fit_garch(returns)
    theirs = arch.arch_model(returns * 100, mean="Constant", vol="GARCH", p=1, q=1).fit(disp="off")
    assert ours.converged
    assert ours.alpha == pytest.approx(theirs.params["alpha[1]"], abs=0.004)
    assert ours.beta == pytest.approx(theirs.params["beta[1]"], abs=0.008)
    assert ours.log_likelihood == pytest.approx(theirs.loglikelihood + len(returns) * math.log(100), abs=0.05)
    reference = theirs.forecast(horizon=5).variance.iloc[-1].to_numpy() / 1e4
    np.testing.assert_allclose(ours.forecast(5), reference, rtol=0.01)


def test_garch_reports_its_long_run_level_and_decay():
    fit = volatility.fit_garch(RETURNS)
    assert fit.long_run_variance == pytest.approx(np.var(RETURNS), rel=0.35)
    assert fit.forecast(5000)[-1] == pytest.approx(fit.long_run_variance, rel=1e-3)
    assert fit.half_life == pytest.approx(math.log(0.5) / math.log(fit.persistence))
    assert fit.as_dict(16.0)["next_bar_volatility_annual"] == pytest.approx(16 * math.sqrt(fit.next_variance))
    with pytest.raises(InsufficientDataError):
        volatility.fit_garch(RETURNS[:99])
    with pytest.raises(InsufficientDataError):
        volatility.fit_garch(np.zeros(200))


# Rule-based regimes ---------------------------------------------------------------------------------------


def test_trend_and_range_are_told_apart():
    trend = from_closes(100 * np.exp(np.linspace(0, 0.6, 150)), spread=0.004)
    reading = regimes.classify_regime(trend)
    assert Regime.TRENDING in reading.active and reading.direction == 1
    waves = from_closes(100 + 2 * np.sin(np.arange(150) * 1.3), spread=0.004)
    assert regimes.classify_regime(waves).primary is Regime.RANGING


def test_volatility_regimes_are_relative_to_the_market_itself():
    rng = np.random.default_rng(3)
    steps = rng.normal(0, 0.005, 200)
    loud = np.concatenate([steps, rng.normal(0, 0.03, 20)])
    quiet = np.concatenate([steps, rng.normal(0, 0.0007, 30)])
    assert Regime.HIGH_VOLATILITY in regimes.classify_regime(from_closes(100 * np.exp(np.cumsum(loud)))).active
    calm = regimes.classify_regime(from_closes(100 * np.exp(np.cumsum(quiet)), spread=0.0005))
    assert Regime.LOW_VOLATILITY in calm.active


def test_risk_appetite_needs_other_markets():
    rng = np.random.default_rng(7)
    noise = rng.normal(0, 0.01, 120)
    strong, weak = noise.copy(), noise.copy()
    strong[-20:] += 0.008
    weak[-20:] -= 0.008
    series = walk_series(200, seed=2)
    on = regimes.classify_regime(series, risk_assets={"A": strong}, safe_assets={"B": weak})
    off = regimes.classify_regime(series, risk_assets={"A": weak}, safe_assets={"B": strong})
    assert Regime.RISK_ON in on.active and Regime.RISK_OFF in off.active
    alone = regimes.classify_regime(series)
    assert alone.evidence["risk_appetite"] is None
    assert not {Regime.RISK_ON, Regime.RISK_OFF} & set(alone.active)


def test_liquidity_stress_comes_first():
    series = walk_series(200, seed=2)
    stressed = regimes.classify_regime(series, spread_ratio=5.0)
    assert stressed.primary is Regime.LIQUIDITY_STRESSED and "5.0 times" in stressed.reasons[0]
    assert regimes.classify_regime(series, spread_ratio=1.1).primary is not Regime.LIQUIDITY_STRESSED


def test_unclear_markets_are_left_unclassified():
    readings = [regimes.classify_regime(walk_series(200, seed=s)) for s in range(40)]
    unclear = [r for r in readings if r.primary is Regime.UNCLASSIFIED]
    assert unclear and all(r.reasons == ("No condition is clear enough to name.",) for r in unclear)
    assert unclear[0].as_dict()["primary"] == "unclassified"
    with pytest.raises(InsufficientDataError):
        regimes.classify_regime(walk_series(79))


# Hidden Markov model --------------------------------------------------------------------------------------


def two_state_path(n=1500, seed=19):
    rng = np.random.default_rng(seed)
    state, states = 0, np.empty(n, dtype=int)
    for i in range(n):
        if rng.random() < (0.02 if state == 0 else 0.05):
            state = 1 - state
        states[i] = state
    return rng.normal(0.0005, 1.0, n) * np.where(states == 0, 0.006, 0.025), states


def test_hidden_markov_model_recovers_known_states():
    returns, states = two_state_path()
    model = regimes.fit_hmm(returns)
    assert model.converged
    np.testing.assert_allclose(model.deviations, [0.006, 0.025], rtol=0.1)
    assert model.transition[0, 0] == pytest.approx(0.98, abs=0.015)
    guess = model.filtered(returns).argmax(axis=1)
    assert np.mean(guess == states) > 0.9
    assert model.expected_duration()[0] == pytest.approx(50, rel=0.4)
    assert regimes.choose_hmm(returns).states == 2


def test_hidden_markov_filter_uses_only_the_past():
    returns, _ = two_state_path(600)
    model = regimes.fit_hmm(returns)
    whole = model.filtered(returns)
    np.testing.assert_allclose(model.filtered(returns[:200]), whole[:200])
    np.testing.assert_allclose(whole.sum(axis=1), 1.0)


def test_hidden_markov_likelihood_matches_direct_enumeration():
    """On a short series every path through the states can be listed."""
    import itertools

    returns, _ = two_state_path(400)
    model = regimes.fit_hmm(returns, iterations=1000, tolerance=1e-12)
    short = returns[:9]
    density = np.exp(model._emission(short))
    total = 0.0
    for route in itertools.product(range(2), repeat=len(short)):
        chance = model.start[route[0]] * density[0, route[0]]
        for t in range(1, len(short)):
            chance *= model.transition[route[t - 1], route[t]] * density[t, route[t]]
        total += chance
    forward = model.start * density[0]
    for t in range(1, len(short)):
        forward = (forward @ model.transition) * density[t]
    assert forward.sum() == pytest.approx(total)
    last = np.array(
        [
            sum(
                model.start[r[0]]
                * density[0, r[0]]
                * math.prod(model.transition[r[t - 1], r[t]] * density[t, r[t]] for t in range(1, len(short)))
                for r in itertools.product(range(2), repeat=len(short))
                if r[-1] == k
            )
            for k in range(2)
        ]
    )
    np.testing.assert_allclose(model.filtered(short)[-1], last / total)


def test_hidden_markov_model_refuses_unusable_input():
    with pytest.raises(InsufficientDataError):
        regimes.fit_hmm(np.random.default_rng(1).normal(size=100))
    with pytest.raises(InsufficientDataError):
        regimes.fit_hmm(np.zeros(300))


# Change points --------------------------------------------------------------------------------------------


def test_change_detection_finds_a_shift_and_rarely_invents_one():
    rng = np.random.default_rng(41)
    before, after = rng.normal(0, 0.01, 150), rng.normal(-0.012, 0.01, 60)
    result = regimes.cusum_change(from_closes(100 * np.exp(np.cumsum(np.concatenate([before, after])))))
    assert result["changed"] and result["direction"] == -1 and 148 <= result["index"] <= 175
    alarms = sum(regimes.cusum_change(walk_series(160, seed=s))["changed"] for s in range(100))
    assert alarms <= 12
    # Calm and wild times without any trend. A fixed alarm level called two of three such series changed.
    alarms = 0
    for seed in range(60):
        noise, variance, moves = np.random.default_rng([seed, 5]), 1e-4, np.empty(400)
        for i in range(400):
            moves[i] = noise.standard_t(4) / math.sqrt(2) * math.sqrt(variance)
            variance = 2e-6 + 0.10 * moves[i] ** 2 + 0.88 * variance
        alarms += regimes.cusum_change(from_closes(100 * np.exp(np.cumsum(moves))))["changed"]
    assert alarms <= 10
    assert len(log_returns(np.ones(5))) == 4
