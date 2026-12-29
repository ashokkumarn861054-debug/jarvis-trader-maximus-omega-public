"""Statistics checked against statsmodels, arch, scikit-learn, and series whose answer is known."""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import stats
from sklearn.covariance import LedoitWolf

from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative import statistics as st
from tests.support.series import random_walk

statsmodels = pytest.importorskip("statsmodels.api")
from statsmodels.stats.diagnostic import acorr_ljungbox  # noqa: E402
from statsmodels.stats.multitest import multipletests  # noqa: E402
from statsmodels.tsa.adfvalues import mackinnoncrit  # noqa: E402
from statsmodels.tsa.stattools import acf, adfuller, coint  # noqa: E402

RNG = np.random.default_rng(5)
NOISE = RNG.standard_t(5, 600) * 0.01
AR = np.empty(600)
AR[0] = 0.0
for _i in range(1, 600):
    AR[_i] = 0.4 * AR[_i - 1] + NOISE[_i]


def test_summary_matches_scipy():
    result = st.describe(NOISE)
    assert result["skew"] == pytest.approx(stats.skew(NOISE))
    assert result["std"] == pytest.approx(np.std(NOISE, ddof=1))
    assert result["looks_normal"] is False
    assert st.describe(np.random.default_rng(1).normal(size=500))["looks_normal"] is True


def test_autocorrelation_and_ljung_box_match_statsmodels():
    np.testing.assert_allclose(st.autocorrelation(AR, 10), acf(AR, nlags=10, fft=False)[1:], rtol=1e-10)
    reference = acorr_ljungbox(AR, lags=[10])
    statistic, p = st.ljung_box(AR, 10)
    assert statistic == pytest.approx(float(reference["lb_stat"].iloc[0]))
    assert p == pytest.approx(float(reference["lb_pvalue"].iloc[0]))
    assert st.ljung_box(NOISE, 10)[1] > 0.05 > p


def test_ljung_box_can_allow_for_calm_and_wild_times():
    """Returns without any memory, whose size comes in clusters, must be called random about 19 times in 20."""
    rng, plain, clustered, linked = np.random.default_rng(8), 0, 0, 0
    for _ in range(200):
        r, variance = np.empty(500), 1.0
        shocks = rng.standard_normal(500)
        for i in range(500):
            r[i] = shocks[i] * np.sqrt(variance)
            variance = 0.05 + 0.25 * r[i] ** 2 + 0.70 * variance
        plain += st.ljung_box(r)[1] < 0.05
        clustered += st.ljung_box(r, clustered=True)[1] < 0.05
        echo = r + 0.4 * np.concatenate([[0.0], r[:-1]])
        linked += st.ljung_box(echo, clustered=True)[1] < 0.05
    assert plain > 40, "the classic test finds memory where there is none"
    assert clustered <= 20
    assert linked > 150, "a real link must still be found"
    # With moves of one size both tests say the same.
    even = rng.normal(size=20_000)
    assert st.ljung_box(even, clustered=True)[0] == pytest.approx(st.ljung_box(even)[0], rel=0.05)


def test_mean_reversion_tests_tell_a_pull_from_luck():
    """Regression residuals add up to zero, so their path always returns. That alone must not count as a pull."""
    rng, false_pull, false_ratio, pull, ratio = np.random.default_rng(21), 0, 0, 0, 0
    for _ in range(150):
        shocks = rng.standard_t(4, 500) * 0.01
        leftover = shocks[:120] - shocks[:120].mean()
        assert st.half_life(np.cumsum(leftover)) is None or st.half_life(np.cumsum(leftover)) > 0
        false_pull += st.reversion_p_value(leftover) < 0.05
        false_ratio += abs(st.variance_ratio_test(np.cumsum(shocks), 10)[1]) > 1.96
        level = np.zeros(500)
        for i in range(1, 500):
            level[i] = 0.8 * level[i - 1] + shocks[i]
        steps = np.diff(level[:121])
        pull += st.reversion_p_value(steps - steps.mean()) < 0.05
        ratio += st.variance_ratio_test(level, 10)[1] < -1.96
    assert false_pull <= 15
    assert false_ratio <= 15
    assert pull > 110
    assert ratio > 140
    trend = np.cumsum(np.repeat(rng.normal(0, 0.01, 50), 10))
    value, distance = st.variance_ratio_test(trend, 10)
    assert value > 3
    assert distance > 1.96
    with pytest.raises(InsufficientDataError):
        st.variance_ratio_test(np.arange(20.0), 10)


def test_regression_matches_statsmodels_with_plain_and_robust_errors():
    x = np.random.default_rng(3).normal(size=(600, 2))
    y = 0.5 + x @ np.array([1.2, -0.7]) + AR * 20
    ours = st.regress(y, x)
    theirs = statsmodels.OLS(y, statsmodels.add_constant(x)).fit()
    np.testing.assert_allclose(ours.coefficients, theirs.params, rtol=1e-9)
    np.testing.assert_allclose(ours.standard_errors, theirs.bse, rtol=1e-9)
    np.testing.assert_allclose(ours.p_values, theirs.pvalues, rtol=1e-6, atol=1e-12)
    assert ours.r_squared == pytest.approx(theirs.rsquared)
    robust = st.regress(y, x, robust_lags=5)
    reference = statsmodels.OLS(y, statsmodels.add_constant(x)).fit(
        cov_type="HAC", cov_kwds={"maxlags": 5, "use_correction": True}
    )
    np.testing.assert_allclose(robust.standard_errors, reference.bse, rtol=1e-8)


def test_mean_test_widens_for_autocorrelated_returns():
    plain, robust = st.mean_test(AR, lags=0), st.mean_test(AR, lags=8)
    assert plain.p_value == pytest.approx(stats.ttest_1samp(AR, 0.0).pvalue)
    assert robust.high - robust.low > 1.2 * (plain.high - plain.low)
    reference = statsmodels.OLS(AR, np.ones(600)).fit(cov_type="HAC", cov_kwds={"maxlags": 8, "use_correction": True})
    assert robust.statistic == pytest.approx(float(reference.tvalues[0]), rel=1e-8)


def test_mean_test_rarely_finds_an_effect_in_noise():
    rng = np.random.default_rng(17)
    found = sum(st.mean_test(rng.normal(size=250)).p_value < 0.05 for _ in range(400))
    assert found / 400 == pytest.approx(0.05, abs=0.03)


def test_adjusted_p_values_match_statsmodels():
    p = [0.001, 0.2, 0.03, 0.04, 0.6, 0.011]
    np.testing.assert_allclose(st.adjust_p_values(p), multipletests(p, method="fdr_bh")[1])


def test_bootstrap_interval_covers_the_truth_about_as_often_as_promised():
    rng = np.random.default_rng(23)
    inside = 0
    for i in range(120):
        low, high = st.bootstrap_interval(rng.normal(1.0, 2.0, 80), lambda x: float(x.mean()), samples=300, seed=i)
        inside += low <= 1.0 <= high
    assert 0.86 <= inside / 120 <= 0.99
    with pytest.raises(InvalidRequestError):
        st.bootstrap_interval(np.arange(20.0), np.mean, block=21)


# Bayesian updating ----------------------------------------------------------------------------------------


def test_beta_belief_moves_from_prior_to_evidence():
    belief = st.BetaBelief(2, 2).update(30, 10)
    assert (belief.alpha, belief.beta, belief.mean) == (32, 12, pytest.approx(32 / 44))
    low, high = belief.interval()
    assert low < belief.mean < high
    assert belief.probability_above(0.5) == pytest.approx(1 - stats.beta.cdf(0.5, 32, 12))
    # The order of the evidence does not matter.
    assert st.BetaBelief().update(3, 1).update(2, 5) == st.BetaBelief().update(5, 6)
    with pytest.raises(InvalidRequestError):
        belief.update(-1, 0)


def test_normal_belief_by_hand():
    belief = st.NormalBelief(0.0, 1.0).update(np.array([2.0, 4.0]), 2.0)
    assert belief.mean == pytest.approx(3.0 / 2.0) and belief.variance == pytest.approx(0.5)
    assert belief.probability_positive() == pytest.approx(stats.norm.cdf(1.5 / math.sqrt(0.5)))
    assert st.NormalBelief(1.0, 2.0).update(np.array([]), 1.0) == st.NormalBelief(1.0, 2.0)


# Correlation ----------------------------------------------------------------------------------------------


def test_correlation_interval_and_recent_value():
    rng = np.random.default_rng(2)
    x = rng.normal(size=300)
    y = 0.6 * x + 0.8 * rng.normal(size=300)
    result = st.correlation(x, y)
    assert result.low < 0.6 < result.high and result.p_value < 1e-10
    assert result.recent == pytest.approx(np.corrcoef(x[-30:], y[-30:])[0, 1])
    with pytest.raises(InsufficientDataError):
        st.correlation(np.ones(50), y[:50])
    with pytest.raises(InvalidRequestError):
        st.correlation(x, y[:-1])


def test_lead_lag_finds_the_leader_and_ignores_noise():
    rng = np.random.default_rng(8)
    leader = rng.normal(size=400)
    follower = np.concatenate([rng.normal(size=2), leader[:-2]]) * 0.5 + rng.normal(size=400)
    result = st.lead_lag(leader, follower)
    assert result["best_lag"] == 2 and result["significant"]
    assert st.lead_lag(follower, leader)["best_lag"] == -2
    false_alarms = sum(st.lead_lag(rng.normal(size=300), rng.normal(size=300))["significant"] for _ in range(200))
    assert false_alarms / 200 < 0.09


def test_shrunk_covariance_matches_scikit_learn():
    rng = np.random.default_rng(4)
    returns = rng.normal(size=(120, 6)) @ rng.normal(size=(6, 6))
    ours, pull = st.shrunk_covariance(returns)
    theirs = LedoitWolf().fit(returns)
    assert pull == pytest.approx(theirs.shrinkage_, rel=1e-9)
    np.testing.assert_allclose(ours, theirs.covariance_, rtol=1e-9)


def test_principal_components_find_a_common_driver():
    rng = np.random.default_rng(6)
    driver = rng.normal(size=500)
    returns = np.column_stack([driver + 0.5 * rng.normal(size=500) for _ in range(5)])
    result = st.principal_components(returns, list("ABCDE"))
    assert result["meaningful_factors"] == 1 and result["explained"][0] > 0.7
    assert abs(np.corrcoef(result["scores"][:, 0], driver)[0, 1]) > 0.95
    noise = st.principal_components(rng.normal(size=(500, 5)), list("ABCDE"))
    assert noise["explained"][0] < 0.27


# Stationarity ---------------------------------------------------------------------------------------------


def test_critical_values_match_mackinnon():
    for variables in (1, 2):
        for n in (50, 200, 1000):
            ours = [b0 + b1 / n + b2 / n**2 + b3 / n**3 for b0, b1, b2, b3 in st._MACKINNON[variables]]
            np.testing.assert_allclose(ours, mackinnoncrit(N=variables, regression="c", nobs=n), rtol=1e-6)


@pytest.mark.parametrize("series", [AR, np.cumsum(NOISE), np.cumsum(AR)])
def test_unit_root_test_matches_statsmodels(series):
    statistic, _, lags, used, critical, _ = adfuller(series, autolag="AIC", result_object=False)
    ours = st.adf_test(series)
    assert (ours.lags, ours.observations) == (lags, used)
    assert ours.statistic == pytest.approx(statistic, rel=1e-8)
    assert ours.critical_5 == pytest.approx(critical["5%"], abs=1e-3)
    assert ours.stationary == (series is AR)


def test_cointegration_matches_statsmodels_and_recovers_the_hedge_ratio():
    x = np.log(random_walk(600, seed=9))
    y = 0.3 + 1.7 * x + AR
    ours = st.engle_granger(y, x)
    statistic, _, critical = coint(y, x, autolag="aic")
    assert ours.test.statistic == pytest.approx(statistic, rel=1e-6)
    assert ours.test.critical_5 == pytest.approx(critical[1], abs=0.01)
    assert ours.cointegrated and ours.hedge_ratio == pytest.approx(1.7, abs=0.02)
    # A gap in an AR(1) with coefficient 0.4 halves in ln(0.5) / ln(0.4) bars.
    assert ours.half_life == pytest.approx(math.log(0.5) / math.log(0.4), rel=0.25)


def test_unrelated_random_walks_are_rarely_called_cointegrated():
    rng = np.random.default_rng(31)
    found = 0
    for _ in range(150):
        a, b = np.cumsum(rng.normal(size=250)), np.cumsum(rng.normal(size=250))
        found += st.engle_granger(a, b).cointegrated
    assert found / 150 < 0.12


def test_half_life_and_hurst_tell_reverting_from_wandering():
    walk = np.cumsum(np.random.default_rng(12).normal(size=3000))
    assert st.hurst_exponent(walk) == pytest.approx(0.5, abs=0.07)
    assert st.hurst_exponent(AR) < 0.2
    assert st.half_life(np.exp(np.linspace(0, 1, 60))) is None
    with pytest.raises(InsufficientDataError):
        st.hurst_exponent(np.ones(200))


# Kalman filters -------------------------------------------------------------------------------------------


def test_kalman_regression_follows_a_changing_ratio_and_uses_only_the_past():
    rng = np.random.default_rng(14)
    x = 100 + np.cumsum(rng.normal(size=800))
    ratio = np.where(np.arange(800) < 400, 1.0, 1.5)
    y = ratio * x + rng.normal(size=800)
    result = st.kalman_regression(y, x, drift=1e-4, noise=1.0)
    fitted = result.slope * x + result.intercept
    assert abs(fitted[395] - y[395]) < 4 and abs(fitted[-1] - y[-1]) < 4
    early = st.kalman_regression(y[:300], x[:300], drift=1e-4, noise=1.0)
    np.testing.assert_allclose(early.slope, result.slope[:300])


def test_kalman_regression_equals_least_squares_when_nothing_drifts():
    rng = np.random.default_rng(15)
    x = rng.normal(size=500) * 3
    y = 2.0 * x + 1.0 + rng.normal(size=500) * 0.1
    result = st.kalman_regression(y, x, drift=1e-15, noise=0.01)
    plain = st.regress(y, x[:, None])
    assert result.slope[-1] == pytest.approx(plain.coefficients[1], abs=1e-3)
    assert result.intercept[-1] == pytest.approx(plain.coefficients[0], abs=1e-3)


def test_kalman_trend_predicts_before_it_sees_and_its_errors_are_scaled():
    x = np.cumsum(np.random.default_rng(16).normal(0.0, 1.0, 1500))
    result = st.kalman_trend(x)
    z = (x - result.prediction)[50:] / result.prediction_std[50:]
    assert 0.6 < np.std(z) < 1.4
    np.testing.assert_allclose(st.kalman_trend(x[:200]).prediction, result.prediction[:200])
    line = st.kalman_trend(np.arange(300.0) + np.random.default_rng(1).normal(0, 0.1, 300))
    assert line.trend[-1] == pytest.approx(1.0, abs=0.05)
