"""Small neural networks: a feed-forward net, a recurrent net (GRU), and a one-layer transformer.

They are deliberately small. A few thousand bars cannot support a large network, and on most price series these do not
beat a plain logistic model. ``evaluate_network`` always reports that comparison. The gradients come from a compact
reverse-mode engine, which avoids a large deep-learning dependency and is checked against numerical derivatives.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative.forecasting import diebold_mariano
from services.quantitative.ml import Dataset, FeatureSet, Matrix, OutOfSample, model_trainer, score, walk_forward

Array = npt.NDArray[np.float64]


def _shrink(gradient: Array, shape: tuple[int, ...]) -> Array:
    """Undo broadcasting by summing over the axes that were stretched."""
    while gradient.ndim > len(shape):
        gradient = gradient.sum(axis=0)
    for axis, size in enumerate(shape):
        if size == 1 and gradient.shape[axis] != 1:
            gradient = gradient.sum(axis=axis, keepdims=True)
    return gradient


class Tensor:
    """A value that remembers how it was made, so gradients can flow back through it."""

    __slots__ = ("_back", "_parents", "grad", "value")

    def __init__(
        self, value: Array, parents: tuple[Tensor, ...] = (), back: Callable[[Array], tuple[Array, ...]] | None = None
    ) -> None:
        self.value = value
        self.grad: Array | None = None
        self._parents = parents
        self._back = back

    @property
    def shape(self) -> tuple[int, ...]:
        return self.value.shape

    def __add__(self, other: Tensor) -> Tensor:
        return Tensor(
            self.value + other.value, (self, other), lambda g: (_shrink(g, self.shape), _shrink(g, other.shape))
        )

    def __sub__(self, other: Tensor) -> Tensor:
        return Tensor(
            self.value - other.value, (self, other), lambda g: (_shrink(g, self.shape), _shrink(-g, other.shape))
        )

    def __mul__(self, other: Tensor) -> Tensor:
        return Tensor(
            self.value * other.value,
            (self, other),
            lambda g: (_shrink(g * other.value, self.shape), _shrink(g * self.value, other.shape)),
        )

    def __matmul__(self, other: Tensor) -> Tensor:
        def back(g: Array) -> tuple[Array, ...]:
            left = g @ np.swapaxes(other.value, -1, -2)
            right = np.swapaxes(self.value, -1, -2) @ g
            return _shrink(left, self.shape), _shrink(right, other.shape)

        return Tensor(self.value @ other.value, (self, other), back)

    def scale(self, factor: float) -> Tensor:
        return Tensor(self.value * factor, (self,), lambda g: (g * factor,))

    def tanh(self) -> Tensor:
        out = np.tanh(self.value)
        return Tensor(out, (self,), lambda g: (g * (1.0 - out**2),))

    def sigmoid(self) -> Tensor:
        out = 1.0 / (1.0 + np.exp(-np.clip(self.value, -40, 40)))
        return Tensor(out, (self,), lambda g: (g * out * (1.0 - out),))

    def transpose(self) -> Tensor:
        return Tensor(np.swapaxes(self.value, -1, -2), (self,), lambda g: (np.swapaxes(g, -1, -2),))

    def softmax(self) -> Tensor:
        shifted = np.exp(self.value - self.value.max(axis=-1, keepdims=True))
        out = shifted / shifted.sum(axis=-1, keepdims=True)
        return Tensor(out, (self,), lambda g: (out * (g - (g * out).sum(axis=-1, keepdims=True)),))

    def step(self, index: int) -> Tensor:
        """One time step of a (batch, time, features) tensor."""

        def back(g: Array) -> tuple[Array, ...]:
            full = np.zeros_like(self.value)
            full[:, index] = g
            return (full,)

        return Tensor(self.value[:, index], (self,), back)

    def normalised(self) -> Tensor:
        """Zero mean and unit spread over the last axis (layer normalisation without learned scale)."""
        centred = self.value - self.value.mean(axis=-1, keepdims=True)
        spread = np.sqrt((centred**2).mean(axis=-1, keepdims=True) + 1e-6)
        out = centred / spread

        def back(g: Array) -> tuple[Array, ...]:
            g = g / spread
            g = g - g.mean(axis=-1, keepdims=True)
            return (g - out * (g * out).mean(axis=-1, keepdims=True),)

        return Tensor(out, (self,), back)

    def dropout(self, rate: float, rng: np.random.Generator | None) -> Tensor:
        if rng is None or rate <= 0:
            return self
        mask = (rng.random(self.shape) >= rate) / (1.0 - rate)
        return Tensor(self.value * mask, (self,), lambda g: (g * mask,))

    def backward(self, seed: Array) -> None:
        order: list[Tensor] = []
        seen: set[int] = set()
        stack: list[tuple[Tensor, bool]] = [(self, False)]
        while stack:
            node, ready = stack.pop()
            if ready:
                order.append(node)
                continue
            if id(node) in seen:
                continue
            seen.add(id(node))
            stack.append((node, True))
            stack.extend((parent, False) for parent in node._parents)
        self.grad = seed
        for node in reversed(order):
            if node._back is None or node.grad is None:
                continue
            for parent, gradient in zip(node._parents, node._back(node.grad), strict=True):
                parent.grad = gradient if parent.grad is None else parent.grad + gradient


# Networks -------------------------------------------------------------------------------------------------

Parameters = dict[str, Tensor]


def _dense(rng: np.random.Generator, inputs: int, outputs: int) -> Tensor:
    limit = math.sqrt(6.0 / (inputs + outputs))
    return Tensor(rng.uniform(-limit, limit, size=(inputs, outputs)))


def _bias(size: int) -> Tensor:
    return Tensor(np.zeros((1, size)))


class FeedForward:
    """Two small hidden layers on the newest bar's features."""

    steps = 1

    def __init__(self, features: int, hidden: int, rng: np.random.Generator) -> None:
        self.parameters: Parameters = {
            "w1": _dense(rng, features, hidden),
            "b1": _bias(hidden),
            "w2": _dense(rng, hidden, hidden),
            "b2": _bias(hidden),
            "w3": _dense(rng, hidden, 1),
            "b3": _bias(1),
        }

    def forward(self, x: Array, rng: np.random.Generator | None = None) -> Tensor:
        p = self.parameters
        h = (Tensor(x[:, -1]) @ p["w1"] + p["b1"]).tanh().dropout(0.2, rng)
        h = (h @ p["w2"] + p["b2"]).tanh().dropout(0.2, rng)
        return h @ p["w3"] + p["b3"]


class Recurrent:
    """A gated recurrent unit that reads the last bars in order."""

    steps = 12

    def __init__(self, features: int, hidden: int, rng: np.random.Generator) -> None:
        self.hidden = hidden
        self.parameters = {}
        for gate in ("z", "r", "h"):
            self.parameters[f"w{gate}"] = _dense(rng, features, hidden)
            self.parameters[f"u{gate}"] = _dense(rng, hidden, hidden)
            self.parameters[f"b{gate}"] = _bias(hidden)
        self.parameters["out"] = _dense(rng, hidden, 1)
        self.parameters["bias"] = _bias(1)

    def forward(self, x: Array, rng: np.random.Generator | None = None) -> Tensor:
        p, data = self.parameters, Tensor(x)
        state = Tensor(np.zeros((len(x), self.hidden)))
        one = Tensor(np.ones((1, 1)))
        for t in range(x.shape[1]):
            now = data.step(t)
            update = (now @ p["wz"] + state @ p["uz"] + p["bz"]).sigmoid()
            reset = (now @ p["wr"] + state @ p["ur"] + p["br"]).sigmoid()
            candidate = (now @ p["wh"] + (reset * state) @ p["uh"] + p["bh"]).tanh()
            state = (one - update) * state + update * candidate
        return state.dropout(0.2, rng) @ p["out"] + p["bias"]


class Transformer:
    """One attention layer over the last bars, with positions added and the newest bar read out."""

    steps = 16

    def __init__(self, features: int, hidden: int, rng: np.random.Generator) -> None:
        self.hidden = hidden
        position = np.arange(self.steps)[:, None]
        rate = np.exp(-math.log(200.0) * (2 * (np.arange(hidden) // 2)) / hidden)[None, :]
        angle = position * rate
        self.positions = np.where(np.arange(hidden) % 2 == 0, np.sin(angle), np.cos(angle))[None, :, :]
        self.parameters = {
            "embed": _dense(rng, features, hidden),
            "query": _dense(rng, hidden, hidden),
            "key": _dense(rng, hidden, hidden),
            "value": _dense(rng, hidden, hidden),
            "mix": _dense(rng, hidden, hidden),
            "mix_bias": _bias(hidden),
            "back": _dense(rng, hidden, hidden),
            "out": _dense(rng, hidden, 1),
            "bias": _bias(1),
        }

    def forward(self, x: Array, rng: np.random.Generator | None = None) -> Tensor:
        p = self.parameters
        h = Tensor(x) @ p["embed"] + Tensor(self.positions[:, -x.shape[1] :] * 0.5)
        inner = h.normalised()
        weights = ((inner @ p["query"]) @ (inner @ p["key"]).transpose()).scale(1.0 / math.sqrt(self.hidden)).softmax()
        h = h + (weights @ (inner @ p["value"])).dropout(0.2, rng)
        inner = h.normalised()
        h = h + ((inner @ p["mix"] + p["mix_bias"]).tanh() @ p["back"]).dropout(0.2, rng)
        return h.normalised().step(x.shape[1] - 1) @ p["out"] + p["bias"]


Network = FeedForward | Recurrent | Transformer
NETWORKS: dict[str, type[FeedForward] | type[Recurrent] | type[Transformer]] = {
    "feed_forward": FeedForward,
    "recurrent": Recurrent,
    "transformer": Transformer,
}


# Training -------------------------------------------------------------------------------------------------


def loss_and_seed(logits: Array, y: Array) -> tuple[float, Array]:
    """Average cross-entropy and its derivative with respect to the logits."""
    z = np.clip(logits, -40, 40)
    p = 1.0 / (1.0 + np.exp(-z))
    loss = float(np.mean(np.maximum(z, 0) - z * y + np.log1p(np.exp(-np.abs(z)))))
    return loss, (p - y) / len(y)


def to_sequences(x: Matrix, steps: int) -> Array:
    """Rows of the last ``steps`` bars. The first rows repeat the earliest bar so none is lost."""
    padded = np.concatenate([np.repeat(x[:1], steps - 1, axis=0), x], axis=0)
    return np.stack([padded[i : i + steps] for i in range(len(x))])


@dataclass(frozen=True)
class TrainingSummary:
    epochs: int
    train_loss: float
    validation_loss: float
    parameters: int


def train_network(
    kind: str,
    x: Matrix,
    y: FloatArray,
    *,
    gap: int,
    hidden: int = 8,
    epochs: int = 80,
    patience: int = 10,
    seed: int = 7,
) -> tuple[Callable[[Matrix], FloatArray], TrainingSummary]:
    """Adam with weight decay. Stops when the loss on the newest fifth of the training period stops falling."""
    if kind not in NETWORKS:
        raise InvalidRequestError(f"Unknown network '{kind}'. Choose from {', '.join(NETWORKS)}.")
    if len(x) < 150:
        raise InsufficientDataError("A neural network needs at least 150 training rows.")
    rng = np.random.default_rng(seed)
    centre, spread = x.mean(axis=0), np.maximum(x.std(axis=0), 1e-9)
    network = NETWORKS[kind](x.shape[1], hidden, rng)
    steps = network.steps

    def prepare(raw: Matrix) -> Array:
        return to_sequences(np.clip((raw - centre) / spread, -5, 5), steps)

    data, target = prepare(x), y[:, None]
    cut = int(len(x) * 0.8)
    train, held = slice(0, cut - gap), slice(cut, len(x))
    base = float(np.clip(y[train].mean(), 0.02, 0.98))
    bias = "b3" if kind == "feed_forward" else "bias"
    network.parameters[bias].value[:] = math.log(base / (1 - base))
    names = list(network.parameters)
    first = {n: np.zeros_like(network.parameters[n].value) for n in names}
    second = {n: np.zeros_like(network.parameters[n].value) for n in names}
    best = {n: network.parameters[n].value.copy() for n in names}
    best_loss, _ = loss_and_seed(network.forward(data[held]).value, target[held])
    waited = step = used = 0
    train_loss = best_loss
    rows = np.arange(train.start, train.stop)
    for _ in range(epochs):
        used += 1
        rng.shuffle(rows)
        losses = []
        for start in range(0, len(rows), 64):
            batch = rows[start : start + 64]
            for n in names:
                network.parameters[n].grad = None
            out = network.forward(data[batch], rng)
            loss, seed_gradient = loss_and_seed(out.value, target[batch])
            losses.append(loss)
            out.backward(seed_gradient)
            step += 1
            for n in names:
                parameter = network.parameters[n]
                gradient = np.clip(parameter.grad if parameter.grad is not None else 0.0, -1.0, 1.0)
                first[n] = 0.9 * first[n] + 0.1 * gradient
                second[n] = 0.999 * second[n] + 0.001 * gradient**2
                move = first[n] / (1 - 0.9**step) / (np.sqrt(second[n] / (1 - 0.999**step)) + 1e-8)
                parameter.value = parameter.value - 0.01 * (move + 0.02 * parameter.value)
        train_loss = float(np.mean(losses))
        held_loss, _ = loss_and_seed(network.forward(data[held]).value, target[held])
        if held_loss < best_loss - 1e-5:
            best_loss, waited = held_loss, 0
            best = {n: network.parameters[n].value.copy() for n in names}
        else:
            waited += 1
            if waited >= patience:
                break
    for n in names:
        network.parameters[n].value = best[n]
    context = x[-(steps - 1) :] if steps > 1 else x[:0]

    def predict(unseen: Matrix) -> FloatArray:
        # The newest training bars stand in for the history of the first unseen rows.
        joined = np.concatenate([context, unseen], axis=0) if len(context) else unseen
        logits = network.forward(prepare(joined)[len(context) :]).value[:, 0]
        return np.asarray(1.0 / (1.0 + np.exp(-np.clip(logits, -40, 40))), dtype=np.float64)

    count = sum(network.parameters[n].value.size for n in names)
    return predict, TrainingSummary(used, train_loss, best_loss, count)


def evaluate_network(data: Dataset, kind: str, *, folds: int = 3, minimum_train: int = 300) -> dict[str, Any]:
    """Score a network on unseen bars and test whether its extra complexity pays for itself."""
    summaries: list[TrainingSummary] = []

    def trainer(x: Matrix, y: FloatArray) -> Callable[[Matrix], FloatArray]:
        predict, summary = train_network(kind, x, y, gap=data.horizon)
        summaries.append(summary)
        return predict

    network = walk_forward(data, trainer, folds=folds, minimum_train=minimum_train)
    simple = walk_forward(data, model_trainer("logistic"), folds=folds, minimum_train=minimum_train)
    test = diebold_mariano(_loss(network), _loss(simple), data.horizon)
    report = score(network, data.horizon)
    justified = bool(report["useful"] and test.first_is_better)
    return {
        "network": kind,
        "parameters": summaries[-1].parameters,
        "epochs": [s.epochs for s in summaries],
        **report,
        "logistic_brier": float(np.mean(_loss(simple))),
        "p_value_against_logistic": test.p_value,
        "justified": justified,
        "verdict": (
            "The network beat both the baseline and a simple model on unseen bars."
            if justified
            else "The network did not beat a simple model on unseen bars, so its extra complexity is not justified."
        ),
    }


def _loss(result: OutOfSample) -> FloatArray:
    return np.asarray((result.probabilities - result.outcomes) ** 2, dtype=np.float64)


def predict_latest(kind: str, data: Dataset, features: FeatureSet, *, names: Sequence[str] | None = None) -> float:
    """Probability of a rise after the newest bar, from a network trained on every known outcome."""
    chosen = features.only(names) if names else features
    train = data.features.only(names) if names else data.features
    predict, _ = train_network(kind, train.values, data.outcomes, gap=data.horizon)
    return float(predict(chosen.values[-NETWORKS[kind].steps :])[-1])
