"""Lightweight zero-lookahead ML Directional & Regime Classifier (pure NumPy/SciPy L2 Logistic Regression)."""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel, Field
from scipy.optimize import minimize

from core.contracts.schemas import OHLCVCandle
from core.exceptions import InsufficientDataError
from services.quantitative.indicators import candles_to_dataframe, compute_ema, compute_rsi_wilder


class MLRegimePrediction(BaseModel):
    model_name: str = "l2_logistic_walk_forward_v1"
    training_samples: int
    validation_samples: int
    out_of_sample_accuracy: float = Field(ge=0.0, le=1.0)
    out_of_sample_brier_score: float = Field(ge=0.0, le=1.0)
    next_bar_bull_probability: float = Field(ge=0.0, le=1.0)
    signal_bias: str
    feature_weights: dict[str, float] = Field(default_factory=dict)
    caveat: str = (
        "Lightweight walk-forward L2 logistic model trained strictly on past bars; "
        "probabilities are empirical estimates, not guaranteed trading edge."
    )


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return np.asarray(1.0 / (1.0 + np.exp(-np.clip(z, -20.0, 20.0))), dtype=float)


def fit_and_predict_ml_regime(candles: list[OHLCVCandle], l2_reg: float = 1.0) -> MLRegimePrediction:
    """Train regularized logistic regression strictly on past bars (zero lookahead) and score OOS."""
    df = candles_to_dataframe(candles)
    if len(df) < 80:
        raise InsufficientDataError("At least 80 candles are required for walk-forward ML training.")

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
    # Target y[i] = 1 if close[i+1] > close[i] else 0 (strictly shifted forward by 1)
    y_all = (close.shift(-1) > close).astype(float).to_numpy()

    # Drop warm-up first 30 rows and last row (unlabeled current bar)
    X_labeled = X_all[30:-1]
    y_labeled = y_all[30:-1]

    split = int(len(X_labeled) * 0.75)
    X_train, y_train = X_labeled[:split], y_labeled[:split]
    X_val, y_val = X_labeled[split:], y_labeled[split:]

    # Standardize using ONLY training mean/std (zero data leakage!)
    mu = X_train.mean(axis=0)
    sigma = np.where(X_train.std(axis=0) > 1e-12, X_train.std(axis=0), 1.0)
    X_train_s = (X_train - mu) / sigma
    X_val_s = (X_val - mu) / sigma
    X_latest_s = (X_all[-1:] - mu) / sigma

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

    val_probs = _sigmoid(X_val_s @ w_opt + b_opt)
    val_preds = (val_probs >= 0.5).astype(float)
    oos_acc = float(np.mean(val_preds == y_val))
    oos_brier = float(np.mean((val_probs - y_val) ** 2))

    latest_prob = float(_sigmoid(X_latest_s @ w_opt + b_opt)[0])
    if latest_prob >= 0.58:
        bias = "bullish_tilt"
    elif latest_prob <= 0.42:
        bias = "bearish_tilt"
    else:
        bias = "neutral_wait"

    return MLRegimePrediction(
        training_samples=len(X_train),
        validation_samples=len(X_val),
        out_of_sample_accuracy=round(oos_acc, 4),
        out_of_sample_brier_score=round(oos_brier, 4),
        next_bar_bull_probability=round(latest_prob, 4),
        signal_bias=bias,
        feature_weights={name: round(float(w_opt[i]), 4) for i, name in enumerate(feat_names)},
    )
