"""One behaviour test per machine learning agent: a pattern that is really there, against plain noise."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from core import lazy
from services.agents.framework import NotApplicable
from services.quantitative import ml
from tests.support.agents import FakeData, path, run

COUNT = 700


def with_memory() -> FakeData:
    """Each return leans strongly the same way as the one before it, so a model can learn something."""
    shocks = np.random.default_rng(70).normal(0, 0.01, COUNT)
    for i in range(1, COUNT):
        shocks[i] += 0.6 * shocks[i - 1]
    return FakeData(path("RELIANCE.NS", shocks))


def noise() -> FakeData:
    return FakeData(path("RELIANCE.NS", np.random.default_rng(71).normal(0, 0.01, COUNT)))


def test_feature_engineering_proves_that_nothing_looks_ahead() -> None:
    out = run("feature_engineering", noise())
    assert out.data["look_ahead_free"] is True
    assert len(out.data["features"]) == 15


def test_feature_selection_finds_links_only_where_they_exist() -> None:
    assert run("feature_selection", with_memory(), bars_ahead=1).data["significant"]
    assert run("feature_selection", noise(), bars_ahead=1).data["significant"] == []


def test_model_training_is_repeatable_and_beats_a_constant_when_there_is_something_to_learn() -> None:
    out = run("model_training", with_memory(), bars_ahead=1)
    assert out.data["repeatable"] is True
    assert out.data["error_unseen"] < out.data["error_constant"] - 0.01
    assert out.data["card"]["rows"] < COUNT * 0.8


def test_model_evaluation_recommends_models_only_on_the_learnable_series() -> None:
    assert "logistic" in run("model_evaluation", with_memory(), bars_ahead=1).data["worth_using"]
    assert run("model_evaluation", noise(), bars_ahead=1).data["worth_using"] == []


def test_hyperparameter_search_reports_what_it_tried() -> None:
    out = run("hyperparameter_optimization", noise(), bars_ahead=1)
    assert out.data["tried"] > 1
    assert out.data["default_error"] > 0.2  # noise cannot be predicted much better than a coin


@pytest.mark.skipif(importlib.util.find_spec("xgboost") is None, reason="XGBoost is optional")
def test_xgboost_shows_how_much_it_memorised() -> None:
    out = run("xgboost_model", noise())
    assert out.data["memorised"] > 0.7
    assert out.stance == 0.0


@pytest.mark.parametrize("fault", ["ImportError('none')", "ValueError('it could not be loaded')", "OSError('refused')"])
def test_a_computer_that_cannot_load_xgboost_does_without_it(
    fault: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "xgboost.py").write_text(f"raise {fault}\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "xgboost", raising=False)
    monkeypatch.delitem(lazy._LOADED, "xgboost", raising=False)
    monkeypatch.syspath_prepend(tmp_path)
    ml.xgboost_available.cache_clear()
    try:
        with pytest.raises(NotApplicable, match="cannot load"):
            run("xgboost_model", noise())
        tried = [row["model"] for row in run("model_evaluation", noise(), bars_ahead=1).data["models"]]
        assert "gradient_boosting" in tried and "xgboost" not in tried
    finally:
        ml.xgboost_available.cache_clear()


def test_random_forest_relies_on_the_measurement_that_carries_the_pattern() -> None:
    out = run("random_forest_model", with_memory(), bars_ahead=1)
    assert out.data["relies_on"]
    assert out.data["unseen"]["useful"] is True


def test_deep_learning_reports_how_far_random_starts_disagree() -> None:
    out = run("deep_learning_model", noise())
    assert 0 <= out.data["spread"] <= 1
    assert out.data["justified"] is False


def test_sequence_model_sees_that_order_matters_when_the_pattern_is_two_bars_old() -> None:
    shocks = np.random.default_rng(75).normal(0, 0.01, COUNT)
    for i in range(3, COUNT):
        shocks[i] += 0.8 * shocks[i - 3]  # the next move repeats the one from two bars before the newest
    out = run("sequence_model", FakeData(path("RELIANCE.NS", shocks)), bars_ahead=1)
    assert out.data["error_in_order"] < out.data["error_shuffled"]
    assert out.data["order_matters"] is True


def test_transformer_admits_there_is_too_little_data() -> None:
    out = run("transformer_model", noise())
    assert out.data["enough_data"] is False
    assert out.data["bars_needed"] > COUNT
    assert out.stance == 0.0


def test_anomaly_detection_flags_a_crash_on_the_newest_bar() -> None:
    moves = np.random.default_rng(72).normal(0, 0.005, 500)
    moves[-1] = -0.2
    out = run("anomaly_detection", FakeData(path("RELIANCE.NS", moves)))
    assert out.data["newest_is_unusual"] is True
    assert out.warnings


def test_market_states_separates_calm_from_wild() -> None:
    rng = np.random.default_rng(73)
    moves = np.concatenate([rng.normal(0, 0.003, 300), rng.normal(0, 0.04, 100), rng.normal(0, 0.003, 300)])
    out = run("clustering", FakeData(path("RELIANCE.NS", moves)))
    assert len(out.data["groups"]) >= 2
    assert out.data["present"] in range(len(out.data["groups"]))


def test_calibration_compares_raw_and_corrected_probabilities() -> None:
    out = run("probability_calibration", with_memory(), bars_ahead=1)
    assert out.data["best"] in out.data["methods"]
    assert out.data["useful_after"] is True


def test_drift_detection_warns_after_the_market_changes_character() -> None:
    rng = np.random.default_rng(74)
    moves = np.concatenate([rng.normal(0, 0.004, 640), rng.normal(0.01, 0.05, 60)])
    out = run("drift_detection", FakeData(path("RELIANCE.NS", moves)))
    assert out.data["share"] > 0.3
    assert out.data["retrain"] is True
    assert out.warnings


def test_explanation_names_the_push_behind_the_answer() -> None:
    out = run("explainability", with_memory(), bars_ahead=1)
    effects = out.data["pushed_up"] + out.data["pushed_down"]
    assert effects
    assert all(e["effect"] > 0 for e in out.data["pushed_up"])
    assert all(e["effect"] < 0 for e in out.data["pushed_down"])
