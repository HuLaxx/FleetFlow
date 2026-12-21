"""Candidate models, seasonal-naive baselines, chronological evaluation, latency.

Every prediction is one step ahead: the forecast for hour ``t`` sees only
counts at hours ``< t``. Baselines and candidates are scored on exactly the
same holdout origins, so the gate compares like with like.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from datetime import datetime

import numpy as np
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .features import MIN_HISTORY, feature_matrix, features_at

MODEL_KINDS = ("gbm", "ridge", "mean")
BASELINES = ("last_hour", "same_hour_yesterday", "same_hour_last_week", "trailing_24h_mean")


def make_model(kind: str, seed: int = 42):
    """Return an unfitted scikit-learn estimator.

    ``mean`` predicts the training mean for every hour. It exists so CI can
    prove the gate rejects a bad challenger; it is never meant to ship.
    """
    if kind == "gbm":
        return HistGradientBoostingRegressor(
            loss="poisson", learning_rate=0.05, max_iter=300, max_leaf_nodes=31, min_samples_leaf=20, random_state=seed
        )
    if kind == "ridge":
        return make_pipeline(StandardScaler(), Ridge(alpha=1.0))
    if kind == "mean":
        return DummyRegressor(strategy="mean")
    raise ValueError(f"unknown model kind {kind!r}; choose from {MODEL_KINDS}")


def split_origins(n_hours: int, holdout_hours: int) -> tuple[np.ndarray, np.ndarray]:
    """Chronological split: train origins [168, split), holdout origins [split, n)."""
    if holdout_hours < 24:
        raise ValueError("holdout must be at least 24 hours")
    split = n_hours - holdout_hours
    if split - MIN_HISTORY < 24 * 7:
        raise ValueError("need at least one week of training origins after the 168 h lag window")
    return np.arange(MIN_HISTORY, split), np.arange(split, n_hours)


def baseline_forecasts(counts: Sequence[int], t: int) -> dict[str, float]:
    """Same four rules as ``ml/evaluation/demand_baselines.predict_at``."""
    history = counts[:t]
    return {
        "last_hour": float(history[-1]),
        "same_hour_yesterday": float(history[-24]),
        "same_hour_last_week": float(history[-168]),
        "trailing_24h_mean": sum(history[-24:]) / 24,
    }


def score(actual: Sequence[float], predicted: Sequence[float], lag1_scale: float | None = None) -> dict[str, float]:
    y = np.asarray(actual, dtype=float)
    p = np.asarray(predicted, dtype=float)
    if y.shape != p.shape or y.size == 0:
        raise ValueError("actual and predicted must be non-empty and the same length")
    err = p - y
    mae = float(np.mean(np.abs(err)))
    total = float(y.sum())
    return {
        "n": int(y.size),
        "mae": round(mae, 6),
        "rmse": round(math.sqrt(float(np.mean(err**2))), 6),
        "wape_pct": round(float(np.abs(err).sum()) / total * 100, 6) if total else float("nan"),
        "mase_lag1": round(mae / lag1_scale, 6) if lag1_scale else float("nan"),
        "bias_pct": round(float(err.sum()) / total * 100, 6) if total else float("nan"),
    }


def lag1_scale(counts: Sequence[int], split: int) -> float:
    train = np.asarray(counts[:split], dtype=float)
    return float(np.mean(np.abs(np.diff(train))))


def fit(kind: str, counts: Sequence[int], timestamps: Sequence[datetime], origins: np.ndarray, seed: int = 42):
    model = make_model(kind, seed)
    X = feature_matrix(counts, timestamps, origins)
    y = np.asarray(counts, dtype=float)[origins]
    model.fit(X, y)
    return model, X


def predict(model, counts: Sequence[int], timestamps: Sequence[datetime], origins: np.ndarray) -> np.ndarray:
    pred = np.asarray(model.predict(feature_matrix(counts, timestamps, origins)), dtype=float)
    return np.clip(pred, 0.0, None)


def evaluate_baselines(counts: Sequence[int], origins: np.ndarray, scale: float) -> dict[str, dict[str, float]]:
    preds: dict[str, list[float]] = {name: [] for name in BASELINES}
    for t in origins:
        for name, value in baseline_forecasts(counts, int(t)).items():
            preds[name].append(value)
    actual = np.asarray(counts, dtype=float)[origins]
    return {name: score(actual, values, scale) for name, values in preds.items()}


def latency_benchmark(
    model, counts: Sequence[int], timestamps: Sequence[datetime], origins: np.ndarray, *, calls: int = 1000
) -> dict[str, float]:
    """Single-request latency (feature build + predict for one row) and batch throughput.

    Single requests cycle through the given origins; the timer covers
    :func:`features_at` and ``model.predict`` on a 1-row matrix, which is what a
    serving endpoint would do per request.
    """
    arr = np.asarray(counts, dtype=float)
    for t in origins[:50]:  # warm-up
        model.predict(features_at(arr[:t], timestamps[t]).reshape(1, -1))
    samples = []
    for i in range(calls):
        t = int(origins[i % len(origins)])
        start = time.perf_counter_ns()
        model.predict(features_at(arr[:t], timestamps[t]).reshape(1, -1))
        samples.append((time.perf_counter_ns() - start) / 1e6)
    X = feature_matrix(counts, timestamps, origins)
    start = time.perf_counter()
    rounds = 0
    while rounds < 5 or time.perf_counter() - start < 0.2:
        model.predict(X)
        rounds += 1
    elapsed = time.perf_counter() - start
    q = np.percentile(samples, [50, 95, 99])
    return {
        "single_calls": calls,
        "p50_ms": round(float(q[0]), 4),
        "p95_ms": round(float(q[1]), 4),
        "p99_ms": round(float(q[2]), 4),
        "batch_rows": int(len(origins)),
        "batch_rows_per_s": round(rounds * len(origins) / elapsed, 1),
    }
