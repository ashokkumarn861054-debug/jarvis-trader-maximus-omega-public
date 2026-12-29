"""Division E: machine learning. Every model is judged on bars it has not seen, against doing nothing clever."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

import numpy as np
from pydantic import Field

from core.contracts.market import CandleSeries
from core.contracts.vocabulary import EvidenceLabel
from services.agents.framework import AgentContext, AgentOutput, AgentParams, Division, NotApplicable
from services.agents.tools import number, percent
from services.quantitative import ml, neural
from services.quantitative.forecasting import brier_score, diebold_mariano
from services.quantitative.statistics import adjust_p_values
from services.research.validation import audit_look_ahead

E = Division("E")
_PAST_ONLY = "Learns only from this instrument's own past prices and volume."


class LearnParams(AgentParams):
    bars_ahead: int = Field(
        default=5, ge=1, le=30, description="The model predicts whether the price rises this far ahead"
    )


def _data(series: CandleSeries, horizon: int) -> tuple[ml.FeatureSet, ml.Dataset]:
    features = ml.build_features(series)
    return features, ml.make_dataset(series, ml.forward_labels(series, horizon), features)


def _view(report: dict[str, Any], chance: float) -> dict[str, Any]:
    """A stance only from a model that earned it on unseen bars."""
    if not report["useful"]:
        return {"stance": 0.0, "confidence": 0.05}
    return {"stance": max(-1.0, min(1.0, 2 * chance - 1)), "confidence": min(0.6, 0.3 + 5 * report["brier_skill"])}


def _words(report: dict[str, Any], name: str) -> str:
    better = "better" if report["useful"] else "no better"
    return f"{name} did {better} than a constant guess on {report['observations']} unseen bars"


@E.agent(
    "feature_engineering",
    "Feature engineering",
    purpose="Builds the measurements that the models learn from and proves that none of them looks ahead.",
    method="Fifteen measurements of return, trend, range, and volume; each is recomputed with the future removed",
    minimum_bars=250,
    outputs={
        "features": "Each measurement: its newest value and how unusual that is",
        "complete_bars": "Bars on which all measurements exist",
        "look_ahead_free": "Whether every value stays the same when later bars are removed",
    },
    limits=(_PAST_ONLY,),
)
def feature_engineering(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars(600)
    found = ml.build_features(s)

    def aligned(series: CandleSeries) -> dict[str, np.ndarray]:
        built = ml.build_features(series)
        table = np.full((len(series), len(built.names)), np.nan)
        table[built.bars] = built.values
        return {name: table[:, i] for i, name in enumerate(built.names)}

    audit = audit_look_ahead(aligned, s, cuts=4, earliest=150)
    spread = np.maximum(found.values.std(axis=0), 1e-12)
    unusual = (found.values[-1] - found.values.mean(axis=0)) / spread
    rows = [
        {"feature": n, "value": float(found.values[-1, i]), "deviations": float(unusual[i])}
        for i, n in enumerate(found.names)
    ]
    top = max(rows, key=lambda r: abs(float(str(r["deviations"]))))
    return AgentOutput(
        f"{len(rows)} measurements on {len(found)} bars. The most unusual now is "
        f"{str(top['feature']).replace('_', ' ')} "
        f"({float(str(top['deviations'])):+.1f} deviations). {'None' if audit['passed'] else 'At least one'} of them "
        "uses "
        "later bars.",
        {"features": rows, "complete_bars": len(found), "look_ahead_free": audit["passed"]},
    )


@E.agent(
    "feature_selection",
    "Feature selection",
    purpose="Finds which measurements are related to later returns and drops the ones that repeat each other.",
    method="Rank correlation with the later return, corrected for testing many, then removal of near copies",
    params=LearnParams,
    minimum_bars=300,
    outputs={
        "ranking": "Every measurement with its correlation and corrected p-value",
        "kept": "Measurements that do not repeat another one",
        "significant": "Measurements with a link that is unlikely to be chance",
    },
    limits=("A single measurement can be useless alone and useful together with others.", _PAST_ONLY),
)
def feature_selection(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    _, data = _data(ctx.bars(1500), params.bars_ahead)
    found = ml.rank_features(data)
    real = found["significant"]
    return AgentOutput(
        f"{len(real)} of {found['tested']} measurements have a link with the return over {params.bars_ahead} bars "
        "that is "
        f"unlikely to be chance; {len(found['kept'])} are not copies of another.",
        {"ranking": found["ranking"], "kept": found["kept"], "significant": real},
    )


@E.agent(
    "model_training",
    "Model training",
    purpose="Trains a simple model and writes down everything needed to repeat it exactly.",
    method="Logistic regression on 80% of the history, checked on the rest, trained twice to prove it repeats",
    params=LearnParams,
    minimum_bars=350,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "card": "Rows, period, measurements, and target of the training",
        "error_seen": "Average squared error on the bars it learned from",
        "error_unseen": "The same on later bars",
        "error_constant": "Error of always saying the usual share of rises",
        "repeatable": "Whether training again gives the same model",
        "fingerprint": "Short hash of the trained model's answers",
        "chance_of_rise": "The model's probability for the newest bar",
    },
    limits=(_PAST_ONLY, "One split of the history. The model evaluation agent uses several."),
)
def model_training(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    s = ctx.bars(1500)
    features, data = _data(s, params.bars_ahead)
    cut = int(len(data) * 0.8)
    known = slice(0, cut - data.horizon)  # the newest training labels would overlap the test period
    x, y = data.features.values, data.outcomes
    first, second = (ml.fit_model("logistic", x[known], y[known]) for _ in range(2))
    answers, again = ml.predict_up(first, x), ml.predict_up(second, x)
    seen, unseen = brier_score(answers[known], y[known]), brier_score(answers[cut:], y[cut:])
    constant = brier_score(np.full(len(y) - cut, float(y[known].mean())), y[cut:])
    chance = float(ml.predict_up(first, features.values[-1:])[0])
    lead = diebold_mariano((answers[cut:] - y[cut:]) ** 2, (float(y[known].mean()) - y[cut:]) ** 2, data.horizon)
    place = "clearly below" if lead.first_is_better else "about the same as" if unseen < constant else "not below"
    return AgentOutput(
        f"Trained on {known.stop} bars. On {len(y) - cut} later bars its error was {number(unseen, 4)}, {place} the "
        f"{number(constant, 4)} of a constant guess.",
        {
            "card": {
                "rows": known.stop, "features": list(data.features.names), "predicts": f"a rise after {data.horizon} "
                "bars",
                "first_bar": s.candles[int(data.features.bars[0])].timestamp,
                "last_bar": s.candles[int(data.features.bars[known.stop - 1])].timestamp,
            },
            "error_seen": seen, "error_unseen": unseen, "error_constant": constant,
            "repeatable": bool(np.array_equal(answers, again)),
            "fingerprint": hashlib.sha256(np.round(answers, 9).tobytes()).hexdigest()[:16],
            "chance_of_rise": chance,
        },
    )  # fmt: skip


@E.agent(
    "model_evaluation",
    "Model evaluation",
    purpose="Compares all model types fairly and says whether any of them is worth using here.",
    method="Repeated training on the past and testing on the next block, with a correction for comparing several",
    params=LearnParams,
    minimum_bars=400,
    timeout=90,
    heavy=True,
    outputs={
        "models": "Error, accuracy, and p-value of each model on unseen bars, best first",
        "worth_using": "Models that beat a constant guess after the correction",
    },
    limits=(_PAST_ONLY, "On daily prices the usual result is that no model is worth using."),
)
def model_evaluation(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    _, data = _data(ctx.bars(1500), params.bars_ahead)
    rows = []
    for name in ml.MODELS:
        ctx.check()
        if name == "xgboost" and not ml.xgboost_available():
            continue
        report = ml.evaluate_model(data, name)
        rows.append(
            {
                "model": name, "error": report["brier"], "constant_error": report["baseline_brier"],
                "accuracy": report["accuracy"], "p_value": report["p_value"], "blocks_better": report["folds_better"],
            }
        )  # fmt: skip
    for row, p in zip(rows, adjust_p_values([float(r["p_value"]) for r in rows]), strict=True):
        row["corrected_p_value"] = p
    rows.sort(key=lambda r: float(r["error"]))
    good = [str(r["model"]) for r in rows if r["corrected_p_value"] < 0.05 and r["error"] < r["constant_error"]]
    return AgentOutput(
        f"{len(rows)} model types were compared on unseen bars. "
        + (f"Worth using: {', '.join(good)}." if good else "None of them beats a constant guess."),
        {"models": rows, "worth_using": good},
    )


class TuneParams(LearnParams):
    model: Literal["logistic", "gradient_boosting", "xgboost", "random_forest"] = Field(
        default="logistic", description="Model type to tune"
    )


@E.agent(
    "hyperparameter_optimization",
    "Hyperparameter search",
    purpose="Searches for better model settings and tells whether the search itself was worth it.",
    method="Nested testing: settings are chosen inside the training part and judged on bars that had no say",
    params=TuneParams,
    minimum_bars=450,
    timeout=120,
    heavy=True,
    outputs={
        "chosen": "Settings that won most often",
        "stable": "Whether the same settings won in every block",
        "tried": "Number of settings",
        "helped": "Whether tuning beat the default settings on unseen bars",
        "useful": "Whether the tuned model beats a constant guess on unseen bars",
        "tuned_error": "Error with tuning",
        "default_error": "Error with the default settings",
    },
    limits=("If the winner changes from block to block, the search found noise.", _PAST_ONLY),
)
def hyperparameter_optimization(ctx: AgentContext, params: TuneParams) -> AgentOutput:
    if params.model == "xgboost" and not ml.xgboost_available():
        raise NotApplicable("XGBoost is not installed here, or this computer cannot load it.")
    _, data = _data(ctx.bars(1200), params.bars_ahead)
    found = ml.tune(data, params.model, folds=2)
    return AgentOutput(
        f"{found['settings_tried']} settings of {params.model.replace('_', ' ')} were tried, and the winner "
        f"{'stayed the same' if found['stable_choice'] else 'changed from block to block'}. Tuning "
        f"{'helped' if found['tuning_helped'] else 'did not help'} on unseen bars, "
        + (
            "and the model beats a constant guess."
            if found["tuned"]["useful"]
            else "and the model is still no better than a constant guess."
        ),
        {
            "chosen": found["recommended"], "stable": found["stable_choice"], "tried": found["settings_tried"],
            "helped": found["tuning_helped"], "useful": found["tuned"]["useful"],
            "tuned_error": found["tuned"]["brier"],
            "default_error": found["default_brier"],
        },
    )  # fmt: skip


@E.agent(
    "xgboost_model",
    "XGBoost",
    purpose="Runs gradient-boosted trees and shows how much of their skill is only memory.",
    method="XGBoost classifier; error on learned bars against error on unseen bars",
    params=LearnParams,
    minimum_bars=400,
    timeout=60,
    heavy=True,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "unseen": "Test on unseen bars",
        "error_on_learned_bars": "Error on the bars it was trained on",
        "memorised": "Share of its apparent skill that disappears on unseen bars",
        "chance_of_rise": "Probability for the newest bar",
    },
    limits=("Boosted trees memorise noisy prices easily.", _PAST_ONLY),
)
def xgboost_model(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    if not ml.xgboost_available():
        raise NotApplicable("XGBoost is not installed here, or this computer cannot load it.")
    features, data = _data(ctx.bars(1500), params.bars_ahead)
    report = ml.evaluate_model(data, "xgboost")
    model = ml.fit_model("xgboost", data.features.values, data.outcomes)
    learned = brier_score(ml.predict_up(model, data.features.values), data.outcomes)
    apparent = report["baseline_brier"] - learned
    real = report["baseline_brier"] - report["brier"]
    memorised = max(0.0, min(1.0, 1 - real / apparent)) if apparent > 0 else None
    chance = float(ml.predict_up(model, features.values[-1:])[0])
    return AgentOutput(
        f"{_words(report, 'XGBoost')}. {percent(memorised, 0)} of its apparent skill was memory.",
        {"unseen": report, "error_on_learned_bars": learned, "memorised": memorised, "chance_of_rise": chance},
        **_view(report, chance),
    )


@E.agent(
    "random_forest_model",
    "Random forest",
    purpose="Runs a forest of decision trees and shows which measurements it really relies on.",
    method="Random forest on 70% of the history; each measurement is shuffled on later bars to see what is lost",
    params=LearnParams,
    minimum_bars=400,
    timeout=60,
    heavy=True,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "unseen": "Test on unseen bars",
        "relies_on": "Measurements whose shuffling makes the forest clearly worse",
        "chance_of_rise": "Probability for the newest bar",
        "tree_agreement": "How far the probability is from a coin toss, from 0 to 1",
    },
    limits=("A forest cannot predict beyond what it has seen before.", _PAST_ONLY),
)
def random_forest_model(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    features, data = _data(ctx.bars(1000), params.bars_ahead)
    report = ml.evaluate_model(data, "random_forest", folds=3)
    ctx.check()
    cut = int(len(data) * 0.7)
    x, y = data.features.values, data.outcomes
    model = ml.fit_model("random_forest", x[: cut - data.horizon], y[: cut - data.horizon])
    lost = ml.permutation_importance(
        lambda z: ml.predict_up(model, z), x[cut:], y[cut:], data.features.names, repeats=4
    )
    used = [r["feature"] for r in lost if r["matters"]]
    ctx.check()
    chance = float(ml.predict_up(model, features.values[-1:])[0])
    names = ", ".join(str(u).replace("_", " ") for u in used[:3])
    return AgentOutput(
        f"{_words(report, 'The forest')}. " + (f"It relies on {names}." if used else "It relies on nothing that "
        "holds."),
        {
            "unseen": report, "relies_on": used, "chance_of_rise": chance, "tree_agreement": abs(2 * chance - 1),
        },
        **_view(report, chance),
    )  # fmt: skip


def _network(ctx: AgentContext, kind: str, params: LearnParams) -> tuple[ml.FeatureSet, ml.Dataset, dict[str, Any]]:
    features, data = _data(ctx.bars(1200), params.bars_ahead)
    report = neural.evaluate_network(data, kind)
    ctx.check()
    return features, data, report


@E.agent(
    "deep_learning_model",
    "Deep learning",
    purpose="Tests a small neural network and how much its answer depends on the luck of its starting point.",
    method="Two hidden layers trained five times from different random starts, against logistic regression",
    params=LearnParams,
    minimum_bars=450,
    timeout=90,
    heavy=True,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "unseen": "Test on unseen bars, also against logistic regression",
        "chance_of_rise": "Average probability of the five networks",
        "spread": "Difference between the highest and lowest of the five",
        "justified": "Whether the network is worth its complexity",
    },
    limits=("A few thousand bars are little for a neural network.", _PAST_ONLY),
)
def deep_learning_model(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    features, data, report = _network(ctx, "feed_forward", params)
    answers = []
    for seed in range(5):
        ctx.check()
        predict, _ = neural.train_network(
            "feed_forward", data.features.values, data.outcomes, gap=data.horizon, seed=seed + 1
        )
        answers.append(float(predict(features.values[-1:])[0]))
    chance, spread = float(np.mean(answers)), max(answers) - min(answers)
    return AgentOutput(
        f"{_words(report, 'The network')}. Five random starts disagree by {percent(spread, 0)} about the next bars.",
        {"unseen": report, "chance_of_rise": chance, "spread": spread, "justified": report["justified"]},
        **_view({**report, "useful": report["justified"] and spread < 0.2}, chance),
    )


@E.agent(
    "sequence_model",
    "Sequence model",
    purpose="Tests a network with memory, and whether the order of past bars tells it anything.",
    method="Recurrent network; its error is compared with the error after shuffling the history before each bar",
    params=LearnParams,
    minimum_bars=450,
    timeout=90,
    heavy=True,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "unseen": "Test on unseen bars",
        "error_in_order": "Error with the true history",
        "error_shuffled": "Error when the history before each bar is mixed up",
        "order_matters": "Whether the true order gives a clearly lower error",
        "chance_of_rise": "Probability for the newest bar",
    },
    limits=("Remembers a few bars only.", _PAST_ONLY),
)
def sequence_model(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    features, data, report = _network(ctx, "recurrent", params)
    cut = int(len(data) * 0.7)
    x, y = data.features.values, data.outcomes
    predict, _ = neural.train_network("recurrent", x[: cut - data.horizon], y[: cut - data.horizon], gap=data.horizon)
    ordered = brier_score(predict(x[cut:]), y[cut:])
    mixed = []
    for seed in range(5):
        ctx.check()
        order = np.random.default_rng(seed).permutation(len(x) - cut)
        mixed.append(brier_score(predict(x[cut:][order]), y[cut:][order]))
    matters = ordered < float(np.mean(mixed)) - 2 * float(np.std(mixed, ddof=1))
    order_text = "tells it nothing" if not matters else "helps it" if report["useful"] else "helps it, but not enough"
    chance = neural.predict_latest("recurrent", data, features)
    return AgentOutput(
        f"{_words(report, 'The network')}. The order of past bars {order_text}.",
        {
            "unseen": report, "error_in_order": ordered, "error_shuffled": float(np.mean(mixed)),
            "order_matters": matters, "chance_of_rise": chance,
        },
        **_view({**report, "useful": report["justified"] and matters}, chance),
    )  # fmt: skip


@E.agent(
    "transformer_model",
    "Transformer",
    purpose="Tests the type of network behind modern language models, and whether there is enough data for it.",
    method="Small attention network on unseen bars; its number of weights against independent observations",
    params=LearnParams,
    minimum_bars=450,
    timeout=90,
    heavy=True,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "unseen": "Test on unseen bars",
        "weights": "Numbers the network has to learn",
        "independent_observations": "Outcomes that do not overlap",
        "enough_data": "Whether there are at least ten of them for each weight",
        "bars_needed": "Bars that this rule of thumb would ask for",
        "chance_of_rise": "Probability for the newest bar",
    },
    limits=("With daily bars of one instrument there is never enough data for it.", _PAST_ONLY),
)
def transformer_model(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    features, data, report = _network(ctx, "transformer", params)
    weights, independent = int(report["parameters"]), len(data) // data.horizon
    enough = independent >= 10 * weights
    chance = neural.predict_latest("transformer", data, features)
    return AgentOutput(
        f"{_words(report, 'The transformer')}. It has {weights} weights and only {independent} independent outcomes, "
        f"which is {'enough' if enough else 'far too few'}.",
        {
            "unseen": report, "weights": weights, "independent_observations": independent, "enough_data": enough,
            "bars_needed": 10 * weights * data.horizon, "chance_of_rise": chance,
        },
        **_view({**report, "useful": report["justified"] and enough}, chance),
    )  # fmt: skip


@E.agent(
    "anomaly_detection",
    "Anomaly detection",
    purpose="Points out bars that are unlike anything before, which is when models are least reliable.",
    method="Distance from the usual combination of measurements, taking their links into account",
    minimum_bars=300,
    outputs={
        "unusual_bars": "Unusual bars among the last 20, with the main cause",
        "newest_is_unusual": "Whether the newest bar is one of them",
        "expected": "How many would be flagged by chance",
    },
    limits=("Unusual does not mean wrong, good, or bad.",),
)
def anomaly_detection(ctx: AgentContext, params: AgentParams) -> AgentOutput:
    s = ctx.bars(1000)
    found = ml.find_anomalies(ml.build_features(s))
    rows = [
        {
            "time": s.candles[r["bar"]].timestamp, "cause": r["main_cause"], "deviations": r["deviations"],
            "distance": r["distance"],
        }
        for r in found["bars"] if r["anomalous"]
    ]  # fmt: skip
    return AgentOutput(
        f"{len(rows)} of the last 20 bars are unusual, where {found['expected_by_chance']:.1f} would be by chance. The "
        f"newest bar is {'one of them' if found['latest_is_anomalous'] else 'ordinary'}.",
        {
            "unusual_bars": rows, "newest_is_unusual": found["latest_is_anomalous"],
            "expected": found["expected_by_chance"],
        },
        warnings=["The newest bar is unlike the past; trust models less now."] if found["latest_is_anomalous"] else [],
    )  # fmt: skip


@E.agent(
    "clustering",
    "Market states",
    purpose="Groups past bars into types without being told what to look for, and names the present type.",
    method="K-means on the measurements, with the number of groups chosen by how clearly they separate",
    params=LearnParams,
    minimum_bars=300,
    timeout=30,
    outputs={
        "groups": "Each type: how common, what marks it, and what usually followed",
        "present": "Type of the newest bar",
        "clear": "Whether the types are clearly separate",
    },
    limits=("If the types are not clear, the borders are arbitrary.", _PAST_ONLY),
)
def clustering(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    s = ctx.bars(1200)
    features = ml.build_features(s)
    later = ml.forward_labels(s, params.bars_ahead).returns[features.bars]
    found = ml.cluster_states(features, later)
    present = found["groups"][found["current_state"]]
    marks = [f"{'high' if v > 0 else 'low'} {k.replace('_', ' ')}" for k, v in list(present["traits"].items())[:2]]
    return AgentOutput(
        f"The past splits into {found['states']} types of bars, "
        f"{'clearly' if found['clear'] else 'without clear borders'}. The newest belongs to the type with "
        f"{' and '.join(marks)}, like {percent(present['share'], 0)} of all bars.",
        {"groups": found["groups"], "present": found["current_state"], "clear": found["clear"]},
    )


@E.agent(
    "probability_calibration",
    "Calibration",
    purpose="Checks whether a model's 70% really means 70%, and corrects it when it does not.",
    method="Compares stated with observed frequencies on unseen bars; fits a correction on the first half",
    params=LearnParams,
    minimum_bars=400,
    timeout=30,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "methods": "Error of the raw and the corrected probabilities",
        "best": "Best method on the second half",
        "overconfident": "Whether the raw model exaggerates",
        "useful_after": "Whether the corrected model beats a constant guess",
    },
    limits=("Calibration cannot add knowledge that the model does not have.",),
)
def probability_calibration(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    _, data = _data(ctx.bars(1500), params.bars_ahead)
    found = ml.calibrate(ml.walk_forward(data, ml.model_trainer("logistic")), data.horizon)
    return AgentOutput(
        f"The model {'exaggerates' if found['overconfident'] else 'does not exaggerate'} its probabilities. The best "
        f"version ({str(found['best']).replace('_', ' ')}) "
        f"{'beats' if found['beats_base_rate'] else 'is not clearly better than'} a constant guess.",
        {
            "methods": found["scores"], "best": found["best"], "overconfident": found["overconfident"],
            "useful_after": found["beats_base_rate"],
        },
    )  # fmt: skip


@E.agent(
    "drift_detection",
    "Drift detection",
    purpose="Warns when the market no longer looks like the one a model learned from, or its errors grow.",
    method="Stability index of each measurement against its own history, and a test for growing errors",
    params=LearnParams,
    minimum_bars=450,
    timeout=30,
    outputs={
        "drifted": "Measurements whose recent values left their usual range",
        "share": "Share of all measurements that drifted",
        "errors": "Test of whether the model's errors grew lately",
        "retrain": "Whether the model should be trained again",
    },
    limits=("Drift is seen only after it has happened.",),
)
def drift_detection(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    features, data = _data(ctx.bars(1500), params.bars_ahead)
    moved = ml.feature_drift(features)
    errors = ml.performance_drift(ml.walk_forward(data, ml.model_trainer("logistic")), data.horizon)
    retrain = bool(errors["worse"] or moved["share_drifted"] > 0.4)
    names = ", ".join(str(d).replace("_", " ") for d in moved["drifted"][:3])
    return AgentOutput(
        f"{percent(moved['share_drifted'], 0)} of the measurements drifted{f' ({names})' if names else ''}, and the "
        f"model's errors {'grew' if errors['worse'] else 'did not grow'} by more than chance.",
        {"drifted": moved["drifted"], "share": moved["share_drifted"], "errors": errors, "retrain": retrain},
        warnings=["Train the models again before relying on them."] if retrain else [],
    )


@E.agent(
    "explainability",
    "Explanation of a model",
    purpose="Shows what pushed a model's newest answer up or down.",
    method="Replaces one measurement at a time by its usual values and records how the answer changes",
    params=LearnParams,
    minimum_bars=350,
    evidence=EvidenceLabel.MODEL_OUTPUT,
    outputs={
        "chance_of_rise": "The model's newest answer",
        "usual": "Its average answer",
        "pushed_up": "Measurements that raised the answer, strongest first",
        "pushed_down": "Measurements that lowered it",
    },
    limits=("Explains the model, not the market.", "Effects of related measurements are hard to separate."),
)
def explainability(ctx: AgentContext, params: LearnParams) -> AgentOutput:
    features, data = _data(ctx.bars(1200), params.bars_ahead)
    model = ml.fit_model("logistic", data.features.values, data.outcomes)
    found = ml.explain_prediction(
        lambda x: ml.predict_up(model, x), features.values[-1], data.features.values[-250:], data.features.names
    )
    up = [e for e in found["effects"] if e["effect"] > 0][:5]
    down = [e for e in found["effects"] if e["effect"] < 0][:5]
    main = max(found["effects"], key=lambda e: abs(e["effect"]))
    return AgentOutput(
        f"The model gives a rise {percent(found['prediction'], 0)}, against {percent(found['average_prediction'], 0)} "
        f"normally, mostly because of {str(main['feature']).replace('_', ' ')} ({main['effect'] * 100:+.0f} points).",
        {
            "chance_of_rise": found["prediction"], "usual": found["average_prediction"], "pushed_up": up,
            "pushed_down": down,
        },
    )  # fmt: skip
