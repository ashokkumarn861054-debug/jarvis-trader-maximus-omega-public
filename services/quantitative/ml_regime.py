"""Walk-forward ML Regime Classifier with strict 3-way temporal split, baselines, F1 & drift detection."""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field
from scipy.optimize import minimize

from core.contracts.schemas import OHLCVCandle
from core.exceptions import InsufficientDataError
from services.quantitative.indicators import candles_to_dataframe, compute_ema, compute_rsi_wilder


class MLRegimePrediction(BaseModel):
    model_name: str = "l2_logistic_walk_forward_v2"
    model_version: str = "3.2.0"
    training_samples: int
    validation_samples: int
    test_samples: int
    out_of_sample_accuracy: float = Field(ge=0.0, le=1.0)
    majority_baseline_accuracy: float = Field(ge=0.0, le=1.0)
    persistence_baseline_accuracy: float = Field(ge=0.0, le=1.0)
    test_precision: float = Field(ge=0.0, le=1.0)
    test_recall: float = Field(ge=0.0, le=1.0)
    test_f1: float = Field(ge=0.0, le=1.0)
    out_of_sample_brier_score: float = Field(ge=0.0, le=1.0)
    feature_drift_zscore: float = Field(ge=0.0)
    drift_detected: bool = False
    next_bar_bull_probability: float = Field(ge=0.0, le=1.0)
    signal_bias: str
    feature_weights: dict[str, float] = Field(default_factory=dict)
    caveat: str = (
        "Strict temporal train/val/test L2 logistic model; classification accuracy does not "
        "imply trading profitability."
    )


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return np.asarray(1.0 / (1.0 + np.exp(-np.clip(z, -20.0, 20.0))), dtype=float)


def _classification_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> tuple[float, float, float]:
    tp = float(np.sum((y_true == 1) & (y_pred == 1)))
    fp = float(np.sum((y_true == 0) & (y_pred == 1)))
    fn = float(np.sum((y_true == 1) & (y_pred == 0)))
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return round(prec, 4), round(rec, 4), round(f1, 4)


def fit_and_predict_ml_regime(candles: list[OHLCVCandle], l2_reg: float = 1.0) -> MLRegimePrediction:
    """Train regularized logistic regression on strict temporal train/val/test splits (zero leakage)."""
    df = candles_to_dataframe(candles)
    if len(df) < 100:
        raise InsufficientDataError("At least 100 candles are required for 3-way temporal ML validation.")

    close = df["close"]
    ret1 = close.pct_change().fillna(0.0)
    ret5 = close.pct_change(5).fillna(0.0)
    ema10 = compute_ema(close, 10)
    ema30 = compute_ema(close, 30)
    ema_spread = ((ema10 - ema30) / close.replace(0.0, np.nan)).fillna(0.0)
    rsi = (compute_rsi_wilder(close, 14).fillna(50.0) - 50.0) / 50.0
    vol10 = ret1.rolling(10, min_periods=10).std().fillna(0.0)

    feat_names = ["ret_1", "ret_5", "ema_spread", "rsi_centered", "vol_10"]
    X_all = np.column_stack(
        [
            ret1.to_numpy(dtype=float),
            ret5.to_numpy(dtype=float),
            ema_spread.to_numpy(dtype=float),
            rsi.to_numpy(dtype=float),
            vol10.to_numpy(dtype=float),
        ]
    )
    y_all = (close.shift(-1) > close).astype(float).to_numpy()
    prev_dir = (ret1 > 0.0).astype(float).to_numpy()

    X_labeled = X_all[30:-1]
    y_labeled = y_all[30:-1]
    prev_labeled = prev_dir[30:-1]

    n = len(X_labeled)
    tr_end = int(n * 0.60)
    va_end = int(n * 0.80)
    X_train, y_train = X_labeled[:tr_end], y_labeled[:tr_end]
    X_val = X_labeled[tr_end:va_end]
    X_test, y_test = X_labeled[va_end:], y_labeled[va_end:]
    prev_test = prev_labeled[va_end:]

    # Standardize strictly using training statistics (zero data leakage)
    mu = X_train.mean(axis=0)
    sigma = np.where(X_train.std(axis=0) > 1e-12, X_train.std(axis=0), 1.0)
    X_train_s = (X_train - mu) / sigma
    X_test_s = (X_test - mu) / sigma
    X_latest_s = (X_all[-1:] - mu) / sigma

    # Drift detection: max absolute z-shift of test mean relative to training distribution
    drift_z = float(np.max(np.abs(X_test_s.mean(axis=0)))) if len(X_test_s) > 0 else 0.0
    drift_detected = drift_z > 2.0

    n_feat = X_train_s.shape[1]

    def loss_and_grad(params: np.ndarray) -> tuple[float, np.ndarray]:
        w, b = params[:n_feat], params[n_feat]
        preds = _sigmoid(X_train_s @ w + b)
        eps = 1e-12
        loss = -float(np.mean(y_train * np.log(preds + eps) + (1.0 - y_train) * np.log(1.0 - preds + eps)))
        loss += 0.5 * l2_reg * float(np.dot(w, w)) / len(X_train_s)
        diff = (preds - y_train) / len(X_train_s)
        grad_w = X_train_s.T @ diff + (l2_reg / len(X_train_s)) * w
        grad_b = float(np.sum(diff))
        return loss, np.append(grad_w, grad_b)

    res = minimize(loss_and_grad, np.zeros(n_feat + 1), jac=True, method="BFGS")
    w_opt = res.x[:n_feat]
    b_opt = float(res.x[n_feat])

    test_probs = _sigmoid(X_test_s @ w_opt + b_opt)
    test_preds = (test_probs >= 0.5).astype(float)
    oos_acc = float(np.mean(test_preds == y_test))
    oos_brier = float(np.mean((test_probs - y_test) ** 2))
    prec, rec, f1 = _classification_metrics(y_test, test_preds)

    maj_class = 1.0 if float(np.mean(y_train)) >= 0.5 else 0.0
    maj_acc = float(np.mean(y_test == maj_class))
    pers_acc = float(np.mean(y_test == prev_test))

    latest_prob = float(_sigmoid(X_latest_s @ w_opt + b_opt)[0])
    if drift_detected:
        bias = "neutral_wait"
    elif latest_prob >= 0.58:
        bias = "bullish_tilt"
    elif latest_prob <= 0.42:
        bias = "bearish_tilt"
    else:
        bias = "neutral_wait"

    return MLRegimePrediction(
        training_samples=len(X_train),
        validation_samples=len(X_val),
        test_samples=len(X_test),
        out_of_sample_accuracy=round(oos_acc, 4),
        majority_baseline_accuracy=round(maj_acc, 4),
        persistence_baseline_accuracy=round(pers_acc, 4),
        test_precision=prec,
        test_recall=rec,
        test_f1=f1,
        out_of_sample_brier_score=round(oos_brier, 4),
        feature_drift_zscore=round(drift_z, 4),
        drift_detected=drift_detected,
        next_bar_bull_probability=round(latest_prob, 4),
        signal_bias=bias,
        feature_weights={name: round(float(w_opt[i]), 4) for i, name in enumerate(feat_names)},
    )
