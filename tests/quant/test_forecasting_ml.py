"""Forecasts and machine learning: honest scoring, no leakage, and no invented skill."""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import stats
from sklearn.metrics import brier_score_loss
from sklearn.metrics import log_loss as reference_log_loss

from core.contracts.market import series_from_arrays
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative import forecasting as fc
from services.quantitative import ml
from tests.support.series import from_closes, walk_series

SERIES = walk_series(900, seed=3)
NOISE = ml.make_dataset(SERIES, ml.forward_labels(SERIES, 5))


def planted(strength=1.2, count=900, seed=5):
    """Data where the first feature really does say something about the outcome."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(count, 4))
    y = (rng.random(count) < 1 / (1 + np.exp(-strength * x[:, 0]))).astype(float)
    features = ml.FeatureSet(("signal", "noise_1", "noise_2", "noise_3"), x, np.arange(count))
    return ml.Dataset(features, y, np.where(y > 0, 0.01, -0.01), 1)


SIGNAL = planted()


# Scores ---------------------------------------------------------------------------------------------------


def test_scores_match_scikit_learn():
    rng = np.random.default_rng(1)
    p, y = rng.uniform(0.05, 0.95, 300), rng.integers(0, 2, 300).astype(float)
    assert fc.brier_score(p, y) == pytest.approx(brier_score_loss(y, p))
    assert fc.log_loss(p, y) == pytest.approx(reference_log_loss(y, p))
    assert fc.brier_score(np.full(10, 0.5), np.ones(10)) == 0.25
    assert fc.pinball_loss(0.9, np.array([1.0]), np.array([2.0])) == pytest.approx(0.9)
    assert fc.pinball_loss(0.9, np.array([2.0]), np.array([1.0])) == pytest.approx(0.1)
    assert fc.qlike(np.array([1.0]), np.array([1.0])) == pytest.approx(0.0)
    assert fc.qlike(np.array([1.0]), np.array([2.0])) > 0


def test_calibration_separates_honest_from_overconfident():
    rng = np.random.default_rng(2)
    truth = rng.uniform(0.1, 0.9, 20_000)
    y = (rng.random(20_000) < truth).astype(float)
    honest = fc.calibration(truth, y)
    boastful = fc.calibration(np.clip(0.5 + 2 * (truth - 0.5), 0.01, 0.99), y)
    assert honest.expected_error < 0.015 < 0.1 < boastful.expected_error
    assert sum(b["count"] for b in honest.bins) == 20_000
    with pytest.raises(InsufficientDataError):
        fc.calibration(truth[:5], y[:5])


def test_forecast_comparison_by_hand_and_on_noise():
    rng = np.random.default_rng(3)
    a, b = rng.normal(1.0, 0.3, 200), rng.normal(1.1, 0.3, 200)
    result = fc.diebold_mariano(a, b)
    difference = a - b
    expected = difference.mean() / (difference.std(ddof=1) / math.sqrt(200)) * math.sqrt(199 / 200)
    assert result.statistic == pytest.approx(expected) and result.first_is_better
    assert result.p_value == pytest.approx(2 * stats.t.sf(abs(expected), 199))
    alarms = sum(fc.diebold_mariano(rng.normal(size=100), rng.normal(size=100)).p_value < 0.05 for _ in range(400))
    assert alarms / 400 < 0.085


# Splits ---------------------------------------------------------------------------------------------------


def test_folds_never_let_a_label_see_the_test_period():
    for gap in (0, 5, 20):
        folds = fc.walk_forward_folds(1000, folds=5, minimum_train=300, gap=gap)
        assert folds[-1].test[1] == 1000
        for fold in folds:
            # The label of the last training row ends ``gap`` bars later, which is before the first test row.
            assert fold.train[1] - 1 + gap < fold.test[0]
            assert fold.train[1] - fold.train[0] >= 300
        assert all(a.test[1] == b.test[0] for a, b in zip(folds, folds[1:], strict=False))
    rolling = fc.walk_forward_folds(1000, folds=3, minimum_train=300, rolling=300)
    assert all(f.train[1] - f.train[0] == 300 for f in rolling)
    with pytest.raises(InsufficientDataError):
        fc.walk_forward_folds(220, folds=5, minimum_train=200)


def test_walk_forward_passes_only_past_rows_to_the_model():
    seen: list[tuple[float, float]] = []

    def trainer(x, y):
        newest = x[:, 0].max()

        def predict(unseen):
            seen.append((newest, unseen[:, 0].min()))
            return np.full(len(unseen), 0.5)

        return predict

    row_number = np.arange(900.0)[:, None]
    data = ml.Dataset(ml.FeatureSet(("row",), row_number, np.arange(900)), SIGNAL.outcomes, SIGNAL.returns, 10)
    ml.walk_forward(data, trainer)
    assert len(seen) == 4 and all(train + 10 < test for train, test in seen)


# Point forecasts ------------------------------------------------------------------------------------------


def test_no_forecaster_claims_an_edge_on_a_random_walk():
    rng = np.random.default_rng(11)
    claims = 0
    for _ in range(40):
        result = fc.best_forecast(rng.normal(0, 0.01, 400), 100.0, 1)
        claims += result["has_edge"]
    assert claims <= 5


def test_a_real_pattern_is_found_and_its_range_is_honest():
    rng = np.random.default_rng(12)
    returns = np.zeros(900)
    for i in range(1, 900):
        returns[i] = 0.6 * returns[i - 1] + rng.normal(0, 0.01)
    result = fc.best_forecast(returns, 100.0, 1)
    assert result["model"] == "autoregressive" and result["has_edge"]
    assert result["coverage_80_out_of_sample"] == pytest.approx(0.8, abs=0.05)
    skill = next(e for e in result["evaluations"] if e["model"] == "autoregressive")["skill"]
    assert skill == pytest.approx(1 - math.sqrt(1 - 0.36), abs=0.05)
    low, high = result["range_80"]
    assert low < 100 < high or result["probability_up"] not in (0.0, 1.0)


def test_random_walk_range_grows_with_the_square_root_of_time():
    returns = np.random.default_rng(4).normal(0, 0.01, 5000)
    assert fc.random_walk(returns, 25)[1] == pytest.approx(5 * fc.random_walk(returns, 1)[1])
    centre, _ = fc.drift_forecast(returns + 0.001, 10)
    assert centre == pytest.approx(0.01, abs=0.004)
    with pytest.raises(InvalidRequestError):
        fc.evaluate_forecaster(returns, "crystal_ball")
    with pytest.raises(InsufficientDataError):
        fc.evaluate_forecaster(returns[:160], "drift", 5)


def test_autoregressive_forecast_repeats_its_rule():
    returns = 0.5 ** np.arange(60) * 0.1
    centre, _ = fc.autoregressive_forecast(returns, 3, lags=1)
    last = returns[-1]
    assert centre == pytest.approx(last * (0.5 + 0.25 + 0.125), rel=1e-3)


def test_volatility_forecast_beats_a_flat_average_when_volatility_clusters():
    rng = np.random.default_rng(6)
    level = np.empty(700)
    level[0] = 0.01
    for i in range(1, 700):
        level[i] = math.exp(0.97 * math.log(level[i - 1]) + 0.03 * math.log(0.01) + rng.normal(0, 0.12))
    model = [abs(fc.har_forecast(level[:i]) - level[i]) for i in range(300, 699)]
    flat = [abs(level[:i].mean() - level[i]) for i in range(300, 699)]
    assert np.mean(model) < 0.6 * np.mean(flat)


def test_combined_probabilities_respect_weights_and_doubt():
    strong = fc.combine_probabilities([0.8, 0.8, 0.8], [5, 5, 5])
    weak = fc.combine_probabilities([0.8], [0.2])
    assert 0.5 < weak["probability"] < 0.6 < strong["probability"] < 0.8
    assert fc.combine_probabilities([0.9, 0.1], [1, 1])["probability"] == pytest.approx(0.5)
    assert fc.combine_probabilities([0.9, 0.1], [1, 1])["disagreement"] == pytest.approx(0.4)
    with pytest.raises(InvalidRequestError):
        fc.combine_probabilities([0.5], [-1])


# Features and labels --------------------------------------------------------------------------------------


def test_features_use_only_past_bars():
    whole = ml.build_features(SERIES)
    early = ml.build_features(SERIES.head(400))
    count = len(early)
    assert early.bars.tolist() == whole.bars[:count].tolist()
    np.testing.assert_allclose(early.values, whole.values[:count], rtol=1e-8, atol=1e-8)
    assert "relative_volume" in whole.names and np.all(np.isfinite(whole.values))
    without_volume = ml.build_features(from_closes(SERIES.closes))
    assert "relative_volume" not in without_volume.names


def test_features_do_not_depend_on_the_price_level():
    cheap = from_closes(SERIES.closes * 0.0001, seed=1)
    normal = from_closes(SERIES.closes, seed=1)
    np.testing.assert_allclose(ml.build_features(cheap).values, ml.build_features(normal).values, rtol=1e-6, atol=1e-6)


def test_forward_labels_start_at_the_next_open():
    closes = np.array([10.0, 11.0, 12.0, 9.0, 8.0])
    opens = np.array([10.0, 10.5, 11.5, 11.0, 9.0])
    series = series_from_arrays("T", "1d", opens, np.maximum(opens, closes), np.minimum(opens, closes), closes)
    labels = ml.forward_labels(series, 2)
    assert labels.returns[0] == pytest.approx(math.log(12 / 10.5))
    assert labels.returns[2] == pytest.approx(math.log(8 / 11.0))
    assert labels.values[:3].tolist() == [1.0, 0.0, 0.0]
    assert np.isnan(labels.values[3:]).all()


def test_barrier_labels_count_the_stop_when_a_bar_touches_both():
    flat = [(100.0, 101.0, 99.0, 100.0)] * 20
    wild = [*flat, (100.0, 110.0, 90.0, 109.0), *flat[:6]]
    o, h, low, c = (np.array(v) for v in zip(*wild, strict=True))
    series = series_from_arrays("T", "1d", o, h, low, c)
    labels = ml.barrier_labels(series, 5, target=1.5, stop=1.5)
    assert labels.values[19] == 0.0 and labels.returns[19] == pytest.approx(math.log(97 / 100))
    # A gap through the stop is filled at the open, not at the stop.
    gap = [*flat, (95.0, 96.0, 94.0, 95.0), *flat[:6]]
    o, h, low, c = (np.array(v) for v in zip(*gap, strict=True))
    fell = ml.barrier_labels(series_from_arrays("T", "1d", o, h, low, c), 5)
    assert fell.returns[18] == pytest.approx(math.log(95 / 100))


# Models ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["logistic", "random_forest", "gradient_boosting", "xgboost"])
def test_every_model_finds_a_planted_signal(name):
    if name == "xgboost":
        pytest.importorskip("xgboost")
    result = ml.evaluate_model(SIGNAL, name)
    assert result["useful"] and result["auc"] > 0.7 and result["folds_better"] >= 3


@pytest.mark.parametrize("name", ["logistic", "random_forest", "gradient_boosting"])
def test_no_model_claims_skill_on_random_prices(name):
    assert not ml.evaluate_model(NOISE, name)["useful"]


def test_the_scoring_would_catch_a_leak():
    """Give a model tomorrow's answer and the score must jump. If it did not, the scoring would be blind."""
    leaky = ml.Dataset(
        ml.FeatureSet(("leak",), NOISE.returns[:, None], NOISE.features.bars), NOISE.outcomes, NOISE.returns, 5
    )
    assert ml.evaluate_model(leaky, "logistic", {"strength": 1.0})["auc"] > 0.95


def test_models_are_repeatable():
    first = ml.evaluate_model(SIGNAL, "random_forest")
    assert ml.evaluate_model(SIGNAL, "random_forest")["brier"] == first["brier"]
    with pytest.raises(InvalidRequestError):
        ml.make_model("oracle")
    with pytest.raises(InsufficientDataError):
        ml.fit_model("logistic", np.zeros((50, 1)), np.ones(50))


def test_nested_tuning_reports_an_unbiased_score():
    result = ml.tune(SIGNAL, "logistic")
    assert result["settings_tried"] == 3 and len(result["chosen_per_fold"]) == 3
    assert result["tuned"]["useful"] and result["recommended"] in ml.grid("logistic")
    assert not ml.tune(NOISE, "logistic")["tuned"]["useful"]


def test_feature_ranking_and_redundancy():
    twin = SIGNAL.features.values[:, 0] + np.random.default_rng(1).normal(0, 0.05, len(SIGNAL))
    names = (*SIGNAL.features.names, "twin")
    data = ml.Dataset(
        ml.FeatureSet(names, np.column_stack([SIGNAL.features.values, twin]), SIGNAL.features.bars),
        SIGNAL.outcomes, SIGNAL.returns, 1,
    )  # fmt: skip
    result = ml.rank_features(data)
    assert set(result["significant"]) == {"signal", "twin"} and len(result["redundant"]) == 1
    assert ml.rank_features(NOISE)["significant"] == []


def test_permutation_importance_and_explanations():
    model = ml.fit_model("logistic", SIGNAL.features.values[:600], SIGNAL.outcomes[:600], {"strength": 1.0})
    x, y = SIGNAL.features.values[600:], SIGNAL.outcomes[600:]

    def predict(rows):
        return ml.predict_up(model, rows)

    ranking = ml.permutation_importance(predict, x, y, SIGNAL.features.names)
    assert ranking[0]["feature"] == "signal" and ranking[0]["matters"]
    row = np.array([2.0, 0.0, 0.0, 0.0])
    result = ml.explain_prediction(predict, row, x, SIGNAL.features.names)
    total = result["average_prediction"] + sum(e["effect"] for e in result["effects"])
    assert total == pytest.approx(result["prediction"]) and result["effects"][0]["feature"] == "signal"


def test_calibration_repairs_overconfidence():
    raw = ml.walk_forward(planted(count=2400), ml.model_trainer("logistic", {"strength": 1.0}))
    odds = np.log(raw.probabilities / (1 - raw.probabilities))
    from dataclasses import replace

    loud = replace(raw, probabilities=1 / (1 + np.exp(-3 * odds)))
    result = ml.calibrate(loud)
    assert result["overconfident"] and result["slope"] == pytest.approx(1 / 3, abs=0.12)
    assert result["best"] == "platt" or result["scores"]["isotonic"]["brier"] < result["scores"]["raw"]["brier"]
    assert result["scores"]["platt"]["calibration_error"] < result["scores"]["raw"]["calibration_error"]


def test_feature_drift_is_found_only_when_it_happens():
    rng = np.random.default_rng(8)
    stable = ml.FeatureSet(("a", "b"), rng.normal(size=(800, 2)), np.arange(800))
    assert ml.feature_drift(stable)["drifted"] == []
    moved = stable.values.copy()
    moved[-100:, 0] += 1.5
    assert ml.feature_drift(ml.FeatureSet(("a", "b"), moved, np.arange(800)))["drifted"] == ["a"]
    assert ml.stability_index(np.arange(100.0), np.arange(100.0)) == pytest.approx(0.0)
    with pytest.raises(InsufficientDataError):
        ml.feature_drift(ml.FeatureSet(("a",), rng.normal(size=(200, 1)), np.arange(200)))


def test_performance_drift_is_found_when_a_signal_dies():
    data = planted(strength=2.5, count=2400)
    outcomes = data.outcomes.copy()
    outcomes[-700:] = np.random.default_rng(1).integers(0, 2, 700)
    from dataclasses import replace

    broken = ml.walk_forward(replace(data, outcomes=outcomes), ml.model_trainer("logistic"), folds=4)
    healthy = ml.walk_forward(data, ml.model_trainer("logistic"), folds=4)
    assert ml.performance_drift(broken, 1)["worse"] and not ml.performance_drift(healthy, 1)["worse"]


def test_anomaly_detection_points_at_the_strange_feature():
    rng = np.random.default_rng(9)
    x = rng.normal(size=(500, 3))
    x[-1] = [0.0, 9.0, 0.0]
    result = ml.find_anomalies(ml.FeatureSet(("a", "b", "c"), x, np.arange(500)))
    assert result["latest_is_anomalous"] and result["bars"][-1]["main_cause"] == "b"
    assert result["bars"][-1]["deviations"] > 8 and result["count"] <= 4


def test_anomaly_detection_finds_a_strange_combination_of_ordinary_values():
    rng = np.random.default_rng(9)
    a = rng.normal(size=600)
    x = np.column_stack([a, a + rng.normal(0, 0.05, 600)])
    x[-1] = [2.0, -2.0]
    result = ml.find_anomalies(ml.FeatureSet(("a", "b"), x, np.arange(600)))
    assert result["latest_is_anomalous"] and abs(result["bars"][-1]["deviations"]) < 3


def test_clustering_finds_real_groups_and_admits_when_there_are_none():
    rng = np.random.default_rng(10)
    groups = np.concatenate([rng.normal(-4, 1, (200, 2)), rng.normal(4, 1, (200, 2)), rng.normal([-4, 4], 1, (200, 2))])
    found = ml.cluster_states(ml.FeatureSet(("a", "b"), groups, np.arange(600)), np.zeros(600))
    assert found["states"] == 3 and found["clear"] and found["groups"][0]["average_return_after"] == 0.0
    blob = ml.cluster_states(ml.FeatureSet(tuple("abcdef"), rng.normal(size=(600, 6)), np.arange(600)))
    assert not blob["clear"]


def test_ensemble_reports_disagreement():
    result = ml.ensemble(SIGNAL, ["logistic", "random_forest", "gradient_boosting"])
    assert result["ensemble"]["useful"] and result["average_disagreement"] > 0
    worst = max(m["brier"] for m in result["members"].values())
    assert result["ensemble"]["brier"] < worst
    with pytest.raises(InvalidRequestError):
        ml.ensemble(SIGNAL, ["logistic"])
