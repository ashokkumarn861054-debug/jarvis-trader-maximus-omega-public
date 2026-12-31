"""The small neural networks: exact gradients, real learning, and an honest verdict."""

from __future__ import annotations

import math

import numpy as np
import pytest

from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative import ml, neural
from tests.support.series import walk_series


@pytest.mark.parametrize("kind", sorted(neural.NETWORKS))
def test_gradients_match_numerical_derivatives(kind):
    rng = np.random.default_rng(1)
    network = neural.NETWORKS[kind](3, 4, rng)
    x, y = rng.normal(size=(6, network.steps, 3)), rng.integers(0, 2, size=(6, 1)).astype(float)
    out = network.forward(x)
    _, seed = neural.loss_and_seed(out.value, y)
    out.backward(seed)
    for name, parameter in network.parameters.items():
        assert parameter.grad is not None and parameter.grad.shape == parameter.value.shape, name
        flat = parameter.value.reshape(-1)
        for index in range(0, flat.size, max(1, flat.size // 5)):
            kept, h = flat[index], 1e-5
            flat[index] = kept + h
            high, _ = neural.loss_and_seed(network.forward(x).value, y)
            flat[index] = kept - h
            low, _ = neural.loss_and_seed(network.forward(x).value, y)
            flat[index] = kept
            expected = (high - low) / (2 * h)
            assert parameter.grad.reshape(-1)[index] == pytest.approx(expected, abs=1e-7, rel=1e-4), name


def sequence_data(count=1000, seed=4):
    """The outcome depends on a feature four bars ago, which only a model with memory can use."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(count, 2))
    drive = np.concatenate([np.zeros(4), x[:-4, 0]])
    y = (rng.random(count) < 1 / (1 + np.exp(-3 * drive))).astype(float)
    return ml.Dataset(ml.FeatureSet(("a", "b"), x, np.arange(count)), y, y - 0.5, 1)


@pytest.mark.parametrize("kind", ["recurrent", "transformer"])
def test_sequence_networks_use_earlier_bars(kind):
    result = neural.evaluate_network(sequence_data(2500), kind, folds=2, minimum_train=1500)
    assert result["justified"] and result["auc"] > 0.75
    assert "beat both" in result["verdict"]


def test_feed_forward_network_learns_a_curve_that_a_line_cannot():
    rng = np.random.default_rng(7)
    x = rng.normal(size=(1200, 2))
    y = (rng.random(1200) < np.where(np.abs(x[:, 0]) > 0.8, 0.9, 0.1)).astype(float)
    data = ml.Dataset(ml.FeatureSet(("a", "b"), x, np.arange(1200)), y, y - 0.5, 1)
    result = neural.evaluate_network(data, "feed_forward", folds=2, minimum_train=800)
    assert result["justified"] and result["brier"] < 0.15 < result["logistic_brier"]


@pytest.mark.parametrize("kind", sorted(neural.NETWORKS))
def test_networks_are_not_justified_on_random_prices(kind):
    series = walk_series(700, seed=6)
    data = ml.make_dataset(series, ml.forward_labels(series, 5))
    result = neural.evaluate_network(data, kind, folds=2, minimum_train=400)
    assert not result["justified"] and "not justified" in result["verdict"]
    assert result["parameters"] < 1000


def test_training_is_repeatable_and_checks_its_input():
    data = sequence_data(400)
    first = neural.predict_latest("recurrent", data, data.features)
    assert first == neural.predict_latest("recurrent", data, data.features) and 0 < first < 1
    with pytest.raises(InvalidRequestError):
        neural.train_network("giant", data.features.values, data.outcomes, gap=1)
    with pytest.raises(InsufficientDataError):
        neural.train_network("recurrent", data.features.values[:50], data.outcomes[:50], gap=1)


def test_sequences_and_loss_by_hand():
    rows = np.arange(4.0)[:, None]
    assert neural.to_sequences(rows, 3)[:, :, 0].tolist() == [[0, 0, 0], [0, 0, 1], [0, 1, 2], [1, 2, 3]]
    loss, seed = neural.loss_and_seed(np.zeros((2, 1)), np.array([[1.0], [0.0]]))
    assert loss == pytest.approx(math.log(2)) and seed.ravel().tolist() == [-0.25, 0.25]
