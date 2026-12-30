"""Machine learning with the controls that market data needs.

Labels look ahead, so training rows whose label overlaps the test period are dropped. Every model is scored on bars it
has never seen, next to a baseline that always quotes the share of rises known at the time. Most models fail that
comparison on daily prices, and the reports say so.
"""

from __future__ import annotations

import functools
import inspect
import itertools
import math
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import numpy.typing as npt
from scipy import stats

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from core.lazy import load
from services.quantitative.arrays import lag, log_returns, rolling_std
from services.quantitative.forecasting import (
    brier_score,
    calibration,
    diebold_mariano,
    evaluate_direction,
    walk_forward_folds,
)
from services.quantitative.indicators import adx, atr, bollinger, donchian, efficiency_ratio, macd, rsi, sma
from services.quantitative.statistics import adjust_p_values, newey_west_variance, shrunk_covariance
from services.quantitative.volume import relative_volume

Matrix = npt.NDArray[np.float64]

# Features -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FeatureSet:
    """One row per usable bar. Row ``i`` only uses bars up to ``bars[i]``."""

    names: tuple[str, ...]
    values: Matrix
    bars: npt.NDArray[np.int64]

    def __len__(self) -> int:
        return len(self.values)

    def only(self, names: Sequence[str]) -> FeatureSet:
        index = [self.names.index(n) for n in names]
        return replace(self, names=tuple(names), values=self.values[:, index])


def build_features(series: CandleSeries) -> FeatureSet:
    """Scale-free descriptions of momentum, trend, volatility, position in the range, and volume."""
    series.require(120, "Feature building")
    opens, highs, lows, closes = series.opens, series.highs, series.lows, series.closes
    n = len(closes)
    returns = np.concatenate([[np.nan], log_returns(closes)])
    unit = atr(highs, lows, closes)
    with np.errstate(divide="ignore", invalid="ignore"):
        fast, slow = rolling_std(returns, 10), rolling_std(returns, 50)
        channel = donchian(highs, lows, 20)
        span = highs - lows
        columns: dict[str, FloatArray] = {
            "return_1": returns / slow,
            "return_5": (np.log(closes) - lag(np.log(closes), 5)) / (slow * math.sqrt(5)),
            "return_20": (np.log(closes) - lag(np.log(closes), 20)) / (slow * math.sqrt(20)),
            "rsi_14": (rsi(closes) - 50.0) / 50.0,
            "macd_histogram": macd(closes).histogram / unit,
            "distance_sma_20": (closes - sma(closes, 20)) / unit,
            "distance_sma_50": (closes - sma(closes, 50)) / unit,
            "band_position": bollinger(closes).position(closes) - 0.5,
            "range_position": (closes - channel.lower) / (channel.upper - channel.lower) - 0.5,
            "adx_14": adx(highs, lows, closes).adx / 100.0,
            "efficiency_20": efficiency_ratio(closes, 20),
            "volatility_ratio": np.log(fast / slow),
            "close_location": np.where(span > 0, (closes - lows) / np.where(span > 0, span, 1.0) - 0.5, 0.0),
            "body": (closes - opens) / unit,
        }
        if series.has_volume and np.all(series.volumes[-100:] > 0):
            columns["relative_volume"] = np.log(relative_volume(series, 20))
    table = np.column_stack(list(columns.values()))
    usable = np.flatnonzero(np.all(np.isfinite(table), axis=1))
    if len(usable) < 50 or n < 120:
        raise InsufficientDataError("There are too few complete bars to build features.")
    return FeatureSet(tuple(columns), table[usable], usable.astype(np.int64))


# Labels ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Labels:
    """Outcome per bar: 1 for a rise, 0 for a fall, NaN where the future is not known yet."""

    values: FloatArray
    returns: FloatArray
    horizon: int
    kind: str


def forward_labels(series: CandleSeries, horizon: int = 5) -> Labels:
    """Rise or fall from the next bar's open, the first price a decision could get, to the close ``horizon`` later."""
    if horizon < 1:
        raise InvalidRequestError("The horizon must be at least one bar.")
    opens, closes = series.opens, series.closes
    n = len(closes)
    result = np.full(n, np.nan)
    if n > horizon:
        result[: n - horizon] = np.log(closes[horizon:] / opens[1 : n - horizon + 1])
    values = np.where(np.isfinite(result), (result > 0).astype(np.float64), np.nan)
    return Labels(values, result, horizon, "forward_return")


def barrier_labels(series: CandleSeries, horizon: int = 10, *, target: float = 1.5, stop: float = 1.5) -> Labels:
    """Whether a long trade would reach its target before its stop, both set in average ranges.

    When one bar touches both, the stop counts. When neither is touched, the sign of the return at the horizon decides.
    """
    if horizon < 1 or target <= 0 or stop <= 0:
        raise InvalidRequestError("Barrier labels need a positive horizon, target, and stop.")
    opens, highs, lows, closes = series.opens, series.highs, series.lows, series.closes
    unit = atr(highs, lows, closes)
    n = len(closes)
    values, result = np.full(n, np.nan), np.full(n, np.nan)
    for i in range(n - horizon):
        if not np.isfinite(unit[i]):
            continue
        entry = opens[i + 1]
        high, low = entry + target * unit[i], entry - stop * unit[i]
        exit_price = closes[i + horizon]
        for j in range(i + 1, i + horizon + 1):
            if lows[j] <= low:
                exit_price = min(low, opens[j])
                break
            if highs[j] >= high:
                exit_price = max(high, opens[j])
                break
        result[i] = math.log(exit_price / entry)
        values[i] = 1.0 if result[i] > 0 else 0.0
    return Labels(values, result, horizon, "barrier")


@dataclass(frozen=True)
class Dataset:
    features: FeatureSet
    outcomes: FloatArray
    returns: FloatArray
    horizon: int

    def __len__(self) -> int:
        return len(self.outcomes)


def make_dataset(series: CandleSeries, labels: Labels, features: FeatureSet | None = None) -> Dataset:
    """Pair features with outcomes and drop bars whose outcome is not known yet."""
    table = features or build_features(series)
    outcome = labels.values[table.bars]
    known = np.isfinite(outcome)
    kept = replace(table, values=table.values[known], bars=table.bars[known])
    return Dataset(kept, outcome[known], labels.returns[table.bars][known], labels.horizon)


# Models ---------------------------------------------------------------------------------------------------

Settings = Mapping[str, float]


def _logit(strength: float, **others: Any) -> Any:
    """Logistic regression. From scikit-learn 1.10 on, its ``C`` is written as ``alpha``, which is 1 / C."""
    model = load("sklearn.linear_model").LogisticRegression
    new = "alpha" in inspect.signature(model).parameters
    return model(**({"alpha": 1.0 / strength} if new else {"C": strength}), **others)


def _logistic(settings: Settings) -> Any:
    model = _logit(float(settings.get("strength", 0.05)), max_iter=500)
    return load("sklearn.pipeline").make_pipeline(load("sklearn.preprocessing").StandardScaler(), model)


def _forest(settings: Settings) -> Any:
    return load("sklearn.ensemble").RandomForestClassifier(
        n_estimators=int(settings.get("trees", 150)),
        max_depth=int(settings.get("depth", 4)),
        min_samples_leaf=int(settings.get("leaf", 20)),
        max_features="sqrt",
        random_state=7,
        n_jobs=1,
    )


def _boosting(settings: Settings) -> Any:
    return load("sklearn.ensemble").HistGradientBoostingClassifier(
        max_iter=int(settings.get("trees", 100)),
        max_depth=int(settings.get("depth", 3)),
        learning_rate=float(settings.get("rate", 0.04)),
        min_samples_leaf=int(settings.get("leaf", 20)),
        l2_regularization=1.0,
        random_state=7,
    )


@functools.cache
def xgboost_available() -> bool:
    """Whether it is installed and also loads. Its library can lack a system file, or Windows can refuse it."""
    try:
        load("xgboost")
    except (ImportError, OSError, ValueError, RuntimeError):  # Its own error is a ValueError.
        return False
    return True


def _xgboost(settings: Settings) -> Any:
    if not xgboost_available():
        raise InvalidRequestError("XGBoost is not installed here, or this computer cannot load it.")
    return load("xgboost").XGBClassifier(
        n_estimators=int(settings.get("trees", 120)),
        max_depth=int(settings.get("depth", 3)),
        learning_rate=float(settings.get("rate", 0.04)),
        min_child_weight=float(settings.get("leaf", 10)),
        subsample=0.8,
        colsample_bytree=0.8,
        reg_lambda=2.0,
        random_state=7,
        n_jobs=1,
        verbosity=0,
    )


MODELS: dict[str, Callable[[Settings], Any]] = {
    "logistic": _logistic,
    "random_forest": _forest,
    "gradient_boosting": _boosting,
    "xgboost": _xgboost,
}

#: Small grids. Every extra setting tried makes a lucky result more likely.
GRIDS: dict[str, dict[str, tuple[float, ...]]] = {
    "logistic": {"strength": (0.005, 0.05, 0.5)},
    "random_forest": {"depth": (3, 5), "leaf": (10, 30)},
    "gradient_boosting": {"depth": (2, 3), "rate": (0.02, 0.06)},
    "xgboost": {"depth": (2, 3), "rate": (0.02, 0.06)},
}


def make_model(name: str, settings: Settings | None = None) -> Any:
    if name not in MODELS:
        raise InvalidRequestError(f"Unknown model '{name}'. Choose from {', '.join(MODELS)}.")
    return MODELS[name](settings or {})


def fit_model(name: str, x: Matrix, y: FloatArray, settings: Settings | None = None) -> Any:
    if len(np.unique(y)) < 2:
        raise InsufficientDataError("The training period contains only rises or only falls.")
    model = make_model(name, settings)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model.fit(x, y.astype(int))
    return model


def predict_up(model: Any, x: Matrix) -> FloatArray:
    return np.asarray(model.predict_proba(x)[:, 1], dtype=np.float64)


# Evaluation -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OutOfSample:
    """Predictions for bars that were never used for training, in time order."""

    probabilities: FloatArray
    outcomes: FloatArray
    base_rates: FloatArray
    returns: FloatArray
    bars: npt.NDArray[np.int64]
    fold: npt.NDArray[np.int64]


Trainer = Callable[[Matrix, FloatArray], Callable[[Matrix], FloatArray]]


def model_trainer(name: str, settings: Settings | None = None) -> Trainer:
    def train(x: Matrix, y: FloatArray) -> Callable[[Matrix], FloatArray]:
        model = fit_model(name, x, y, settings)
        return lambda unseen: predict_up(model, unseen)

    return train


def walk_forward(data: Dataset, trainer: Trainer, *, folds: int = 4, minimum_train: int = 200) -> OutOfSample:
    """Train on the past and predict the next block, dropping the rows whose labels overlap it."""
    parts = walk_forward_folds(len(data), folds=folds, minimum_train=minimum_train, gap=data.horizon)
    probabilities, base, fold_ids, rows = [], [], [], []
    for k, part in enumerate(parts):
        train, test = slice(*part.train), slice(*part.test)
        predict = trainer(data.features.values[train], data.outcomes[train])
        probabilities.append(np.clip(predict(data.features.values[test]), 1e-6, 1 - 1e-6))
        count = part.test[1] - part.test[0]
        base.append(np.full(count, float(np.mean(data.outcomes[train]))))
        fold_ids.append(np.full(count, k, dtype=np.int64))
        rows.append(np.arange(*part.test))
    row = np.concatenate(rows)
    return OutOfSample(
        np.concatenate(probabilities),
        data.outcomes[row],
        np.concatenate(base),
        data.returns[row],
        data.features.bars[row],
        np.concatenate(fold_ids),
    )


def score(result: OutOfSample, horizon: int) -> dict[str, Any]:
    """Everything needed to judge a classifier, including whether it beats the baseline in most periods."""
    report = evaluate_direction(result.probabilities, result.outcomes, result.base_rates, horizon=horizon)
    both = len(np.unique(result.outcomes)) == 2
    auc = load("sklearn.metrics").roc_auc_score
    report["auc"] = float(auc(result.outcomes, result.probabilities)) if both else None
    folds = []
    for k in np.unique(result.fold):
        chosen = result.fold == k
        model = brier_score(result.probabilities[chosen], result.outcomes[chosen])
        base = brier_score(result.base_rates[chosen], result.outcomes[chosen])
        folds.append({"fold": int(k) + 1, "brier": model, "baseline": base, "better": bool(model < base)})
    report["folds"] = folds
    report["folds_better"] = sum(1 for f in folds if f["better"])
    # Overlapping labels are not independent, so the effective sample is smaller than the row count.
    report["independent_observations"] = len(result.outcomes) // horizon
    report["useful"] = bool(report["beats_baseline"] and report["folds_better"] > len(folds) / 2)
    return report


def evaluate_model(
    data: Dataset, name: str, settings: Settings | None = None, *, folds: int = 4, minimum_train: int = 200
) -> dict[str, Any]:
    result = walk_forward(data, model_trainer(name, settings), folds=folds, minimum_train=minimum_train)
    return {"model": name, "settings": dict(settings or {}), **score(result, data.horizon)}


# Hyperparameters ------------------------------------------------------------------------------------------


def grid(name: str) -> list[dict[str, float]]:
    options = GRIDS[name]
    return [dict(zip(options, values, strict=True)) for values in itertools.product(*options.values())]


def tune(data: Dataset, name: str, *, folds: int = 3, inner_folds: int = 3, minimum_train: int = 250) -> dict[str, Any]:
    """Nested search: settings are chosen inside each training period and judged on the period after it.

    Choosing and judging on the same bars would report the luckiest setting as if it were skill.
    """
    candidates = grid(name)
    chosen: list[dict[str, float]] = []

    def best_settings(x: Matrix, y: FloatArray) -> dict[str, float]:
        part = Dataset(
            FeatureSet(data.features.names, x, np.arange(len(x), dtype=np.int64)), y, np.zeros(len(y)), data.horizon
        )
        losses = []
        for settings in candidates:
            inner = walk_forward(
                part, model_trainer(name, settings), folds=inner_folds, minimum_train=min(120, len(x) // 2)
            )
            losses.append(brier_score(inner.probabilities, inner.outcomes))
        return candidates[int(np.argmin(losses))]

    def trainer(x: Matrix, y: FloatArray) -> Callable[[Matrix], FloatArray]:
        settings = best_settings(x, y)
        chosen.append(settings)
        model = fit_model(name, x, y, settings)
        return lambda unseen: predict_up(model, unseen)

    result = walk_forward(data, trainer, folds=folds, minimum_train=minimum_train)
    report = score(result, data.horizon)
    fixed = walk_forward(data, model_trainer(name), folds=folds, minimum_train=minimum_train)
    comparison = diebold_mariano(
        (result.probabilities - result.outcomes) ** 2, (fixed.probabilities - fixed.outcomes) ** 2, data.horizon
    )
    return {
        "model": name,
        "settings_tried": len(candidates),
        "chosen_per_fold": chosen,
        "stable_choice": all(c == chosen[0] for c in chosen),
        "tuned": report,
        "default_brier": brier_score(fixed.probabilities, fixed.outcomes),
        "tuning_helped": comparison.first_is_better,
        "tuning_p_value": comparison.p_value,
        "recommended": best_settings(data.features.values, data.outcomes),
    }


# Feature selection and importance -------------------------------------------------------------------------


def rank_features(data: Dataset, *, redundancy: float = 0.9) -> dict[str, Any]:
    """Rank correlation of each feature with the later return, corrected for overlap and for testing many features."""
    target = stats.rankdata(data.returns)
    target = (target - target.mean()) / target.std()
    rows: list[dict[str, Any]] = []
    p_values: list[float] = []
    for k, name in enumerate(data.features.names):
        column = stats.rankdata(data.features.values[:, k])
        spread = column.std()
        if spread <= 0:
            continue
        product = (column - column.mean()) / spread * target
        strength = float(product.mean())
        error = math.sqrt(newey_west_variance(product, data.horizon) / len(product))
        p = 2.0 * float(stats.norm.sf(abs(strength) / error)) if error > 0 else 1.0
        rows.append({"feature": name, "rank_correlation": strength, "p_value": p})
        p_values.append(p)
    for row, q in zip(rows, adjust_p_values(p_values), strict=True):
        row["adjusted_p_value"] = q
    rows.sort(key=lambda r: -abs(r["rank_correlation"]))
    with np.errstate(invalid="ignore", divide="ignore"):  # a measurement that never changes correlates with nothing
        correlation = np.atleast_2d(np.corrcoef(data.features.values, rowvar=False))
    kept: list[str] = []
    dropped: dict[str, str] = {}
    for row in rows:
        name = str(row["feature"])
        k = data.features.names.index(name)
        twin = next((m for m in kept if abs(correlation[k, data.features.names.index(m)]) > redundancy), None)
        if twin is None:
            kept.append(name)
        else:
            dropped[name] = twin
    return {
        "ranking": rows,
        "kept": kept,
        "redundant": dropped,
        "significant": [str(r["feature"]) for r in rows if r["adjusted_p_value"] < 0.05],
        "tested": len(rows),
    }


def permutation_importance(
    predict: Callable[[Matrix], FloatArray], x: Matrix, y: FloatArray, names: Sequence[str], *, repeats: int = 10
) -> list[dict[str, Any]]:
    """How much worse the score gets when one feature is shuffled, on bars the model has not seen."""
    rng = np.random.default_rng(7)
    base = brier_score(predict(x), y)
    out: list[dict[str, Any]] = []
    for k, name in enumerate(names):
        changes = []
        for _ in range(repeats):
            shuffled = x.copy()
            shuffled[:, k] = rng.permutation(shuffled[:, k])
            changes.append(brier_score(predict(shuffled), y) - base)
        mean, spread = float(np.mean(changes)), float(np.std(changes, ddof=1))
        out.append({"feature": name, "importance": mean, "deviation": spread, "matters": mean > 2 * spread > 0})
    return sorted(out, key=lambda r: -r["importance"])


def explain_prediction(
    predict: Callable[[Matrix], FloatArray], row: FloatArray, background: Matrix, names: Sequence[str]
) -> dict[str, Any]:
    """Split one prediction into feature effects with sampled Shapley values.

    The effects add up to the difference between this prediction and the average one.
    """
    rng = np.random.default_rng(7)
    count, orders = len(names), 40
    sample = background[rng.integers(0, len(background), size=orders)]
    effects = np.zeros(count)
    # Every permutation walks from a background row to the explained row, one feature at a time.
    steps = np.empty((orders * (count + 1), count))
    sequences = []
    for j in range(orders):
        order = rng.permutation(count)
        sequences.append(order)
        current = sample[j].copy()
        steps[j * (count + 1)] = current
        for position, k in enumerate(order, start=1):
            current[k] = row[k]
            steps[j * (count + 1) + position] = current
    values = predict(steps)
    for j, order in enumerate(sequences):
        path = values[j * (count + 1) : (j + 1) * (count + 1)]
        effects[order] += np.diff(path)
    effects /= orders
    average = float(np.mean([values[j * (count + 1)] for j in range(orders)]))
    ranked = sorted(zip(names, effects, row, strict=True), key=lambda t: -abs(t[1]))
    return {
        "prediction": float(predict(row[None, :])[0]),
        "average_prediction": average,
        "effects": [{"feature": n, "effect": float(e), "value": float(v)} for n, e, v in ranked],
    }


# Calibration ----------------------------------------------------------------------------------------------


def calibrate(result: OutOfSample, horizon: int = 1) -> dict[str, Any]:
    """Fit a correction on the first half of the unseen predictions and test it on the second half.

    ``horizon`` is how many bars a label looks ahead. Labels that overlap are not independent, which matters when the
    corrected model is compared with a constant guess.
    """
    half = len(result.outcomes) // 2
    if half < 60:
        raise InsufficientDataError("Calibration needs at least 120 unseen predictions.")
    p, y = result.probabilities, result.outcomes
    if len(np.unique(y[:half])) < 2:
        raise InsufficientDataError("The calibration period contains only rises or only falls.")
    odds = np.log(p / (1.0 - p))[:, None]
    platt = _logit(1e6).fit(odds[:half], y[:half].astype(int))
    isotonic = load("sklearn.isotonic").IsotonicRegression(out_of_bounds="clip", y_min=0.01, y_max=0.99)
    isotonic.fit(p[:half], y[:half])
    versions = {
        "raw": p[half:],
        "platt": np.asarray(platt.predict_proba(odds[half:])[:, 1]),
        "isotonic": np.asarray(isotonic.predict(p[half:])),
        "base_rate": np.full(len(y) - half, float(y[:half].mean())),
    }
    table = {
        name: {"brier": brier_score(v, y[half:]), "calibration_error": calibration(v, y[half:], 5).expected_error}
        for name, v in versions.items()
    }
    best = min(("raw", "platt", "isotonic"), key=lambda name: table[name]["brier"])
    losses = [(versions[name] - y[half:]) ** 2 for name in (best, "base_rate")]
    return {
        "scores": table,
        "best": best,
        "test_observations": len(y) - half,
        "beats_base_rate": diebold_mariano(losses[0], losses[1], horizon).first_is_better,
        "slope": float(platt.coef_[0][0]),
        "intercept": float(platt.intercept_[0]),
        "overconfident": bool(platt.coef_[0][0] < 1.0),
    }


# Drift ----------------------------------------------------------------------------------------------------


def stability_index(reference: FloatArray, recent: FloatArray, bins: int = 10) -> float:
    """Population stability index. Below 0.1 is stable, above 0.25 is a clear shift."""
    edges = np.unique(np.quantile(reference, np.linspace(0, 1, bins + 1)[1:-1]))
    before = np.bincount(np.searchsorted(edges, reference), minlength=len(edges) + 1) / len(reference)
    after = np.bincount(np.searchsorted(edges, recent), minlength=len(edges) + 1) / len(recent)
    before, after = np.maximum(before, 1e-4), np.maximum(after, 1e-4)
    return float(np.sum((after - before) * np.log(after / before)))


def feature_drift(features: FeatureSet, recent: int = 100) -> dict[str, Any]:
    """Compare the newest bars with everything before them."""
    if len(features) < recent * 3:
        raise InsufficientDataError(f"Drift detection needs at least {recent * 3} complete bars.")
    old, new = features.values[:-recent], features.values[-recent:]
    rows: list[dict[str, Any]] = []
    for k, name in enumerate(features.names):
        psi = stability_index(old[:, k], new[:, k])
        # Neighbouring bars share most of their history. A few independent-looking blocks give an honest margin.
        blocks = [
            stability_index(old[:, k], old[start : start + recent, k])
            for start in range(0, len(old) - recent + 1, recent)
        ]
        usual = float(np.max(blocks))
        rows.append(
            {"feature": name, "stability_index": psi, "usual_maximum": usual, "drifted": psi > max(0.25, usual)}
        )
    rows.sort(key=lambda r: -r["stability_index"])
    drifted = [str(r["feature"]) for r in rows if r["drifted"]]
    return {"features": rows, "drifted": drifted, "share_drifted": len(drifted) / len(rows), "recent_bars": recent}


def performance_drift(result: OutOfSample, horizon: int) -> dict[str, Any]:
    """Whether the model's errors grew in the newest third of its unseen predictions."""
    cut = len(result.outcomes) * 2 // 3
    loss = (result.probabilities - result.outcomes) ** 2 - (result.base_rates - result.outcomes) ** 2
    early, late = loss[:cut], loss[cut:]
    if len(late) < 30:
        raise InsufficientDataError("Performance drift needs at least 90 unseen predictions.")
    error = math.sqrt(newey_west_variance(early, horizon) / len(early) + newey_west_variance(late, horizon) / len(late))
    change = float(late.mean() - early.mean())
    p = float(stats.norm.sf(change / error)) if error > 0 else 1.0
    return {"change_in_excess_loss": change, "p_value": p, "worse": bool(change > 0 and p < 0.05)}


# Anomalies and groups -------------------------------------------------------------------------------------


def find_anomalies(features: FeatureSet, bars: int = 20, *, share: float = 0.02) -> dict[str, Any]:
    """Bars unlike their history, judged only by the bars before them.

    The Mahalanobis distance takes the usual links between features into account, so it notices ordinary values in a
    strange combination as well as single extremes. The limit is the distance that ``share`` of past bars exceeded.
    """
    if len(features) < 200 + bars:
        raise InsufficientDataError(f"Anomaly detection needs at least {200 + bars} complete bars.")
    past, recent = features.values[:-bars], features.values[-bars:]
    centre, spread = past.mean(axis=0), np.maximum(past.std(axis=0), 1e-9)
    covariance, _ = shrunk_covariance((past - centre) / spread)
    inverse = np.linalg.inv(covariance)

    def distances(rows: Matrix) -> tuple[FloatArray, Matrix]:
        z = (rows - centre) / spread
        parts = z * (z @ inverse)
        return np.sqrt(np.maximum(parts.sum(axis=1), 0.0)), parts

    limit = float(np.quantile(distances(past)[0], 1.0 - share))
    values, parts = distances(recent)
    out = []
    for i in range(bars):
        top = int(np.argmax(parts[i]))
        out.append(
            {
                "bar": int(features.bars[-bars + i]),
                "distance": float(values[i]),
                "anomalous": bool(values[i] > limit),
                "main_cause": features.names[top],
                "deviations": float((recent[i, top] - centre[top]) / spread[top]),
            }
        )
    return {
        "threshold": limit,
        "bars": out,
        "latest_is_anomalous": out[-1]["anomalous"],
        "count": sum(1 for r in out if r["anomalous"]),
        "expected_by_chance": share * bars,
    }


def cluster_states(features: FeatureSet, returns_after: FloatArray | None = None, maximum: int = 5) -> dict[str, Any]:
    """Group bars into states that look alike, with the number of groups chosen by silhouette."""
    if len(features) < 150:
        raise InsufficientDataError("Clustering needs at least 150 complete bars.")
    x = load("sklearn.preprocessing").StandardScaler().fit_transform(features.values)
    best: tuple[float, int, npt.NDArray[np.int64]] | None = None
    tried = {}
    for k in range(2, maximum + 1):
        labels = load("sklearn.cluster").KMeans(n_clusters=k, n_init=5, random_state=7).fit_predict(x)
        silhouette = load("sklearn.metrics").silhouette_score
        quality = float(silhouette(x, labels, sample_size=min(1500, len(x)), random_state=7))
        tried[k] = quality
        if best is None or quality > best[0]:
            best = (quality, k, labels)
    if best is None:
        raise InsufficientDataError("No grouping of the data could be formed.")
    quality, count, labels = best
    groups = []
    for k in range(count):
        chosen = labels == k
        centre = x[chosen].mean(axis=0)
        order = np.argsort(-np.abs(centre))[:3]
        group: dict[str, Any] = {
            "state": k,
            "share": float(chosen.mean()),
            "traits": {features.names[i]: round(float(centre[i]), 2) for i in order},
        }
        if returns_after is not None:
            known = chosen & np.isfinite(returns_after)
            group["average_return_after"] = float(returns_after[known].mean()) if known.any() else None
        groups.append(group)
    return {
        "states": count,
        "current_state": int(labels[-1]),
        "silhouette": quality,
        # Half is the usual mark for a reasonable structure. Measurements of a random walk alone reach a quarter.
        "clear": quality > 0.5,
        "tried": tried,
        "groups": groups,
    }


# Combining models -----------------------------------------------------------------------------------------


def ensemble(data: Dataset, names: Sequence[str], *, folds: int = 4, minimum_train: int = 200) -> dict[str, Any]:
    """Average several models. Their disagreement is a simple measure of how unsure they are."""
    if len(names) < 2:
        raise InvalidRequestError("An ensemble needs at least two models.")
    results = {
        name: walk_forward(data, model_trainer(name), folds=folds, minimum_train=minimum_train) for name in names
    }
    first = next(iter(results.values()))
    stacked = np.vstack([r.probabilities for r in results.values()])
    combined = replace(first, probabilities=stacked.mean(axis=0))
    spread = stacked.std(axis=0)
    error = (combined.probabilities - combined.outcomes) ** 2
    cut = float(np.median(spread))
    return {
        "members": {name: score(r, data.horizon) for name, r in results.items()},
        "ensemble": score(combined, data.horizon),
        "average_disagreement": float(spread.mean()),
        "error_when_agreeing": float(error[spread <= cut].mean()),
        "error_when_disagreeing": float(error[spread > cut].mean()) if np.any(spread > cut) else None,
    }
