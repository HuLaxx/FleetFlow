"""Train -> evaluate -> gate -> register/promote, and champion monitoring."""

from __future__ import annotations

import platform
import time
from datetime import datetime

import numpy as np
import sklearn

from . import drift
from .features import FEATURES, MIN_HISTORY, feature_matrix
from .gate import GatePolicy, decide
from .modeling import (
    evaluate_baselines,
    fit,
    lag1_scale,
    latency_benchmark,
    predict,
    score,
    split_origins,
)
from .registry import CHAMPION, Registry

DEGRADATION_LIMIT = 1.25  # live MAE more than 25% above the MAE the model was promoted with
INFORMATIONAL_DRIFT = ("mean_24", "mean_168", "std_24")  # exported, never alerted (see drift.py)


def _unpack(series: list[tuple[datetime, int]]) -> tuple[list[int], list[datetime]]:
    return [c for _, c in series], [t for t, _ in series]


def train_and_gate(
    series: list[tuple[datetime, int]],
    registry: Registry,
    *,
    kind: str = "gbm",
    holdout_hours: int = 168,
    seed: int = 42,
    policy: GatePolicy | None = None,
    latency_calls: int = 1000,
    train_window_days: int = 0,
) -> dict:
    """Fit ``kind`` on the training window, score it against the baselines and
    the current champion on the same chronological holdout, register it, and
    move the ``champion`` alias only if the gate passes.

    ``train_window_days`` > 0 restricts training *origins* to the most recent
    N days before the holdout (lags may still reach further back). That is
    how the model is retrained on post-change data after a regime shift."""
    started = time.time()
    counts, stamps = _unpack(series)
    train_o, hold_o = split_origins(len(counts), holdout_hours)
    split = int(hold_o[0])
    if train_window_days:
        train_o = train_o[train_o >= split - train_window_days * 24]
        if len(train_o) < 24 * 7:
            raise ValueError("training window must cover at least 7 days of origins")
    scale = lag1_scale(counts, split)
    actual = np.asarray(counts, dtype=float)[hold_o]

    model, X_train = fit(kind, counts, stamps, train_o, seed)
    cand_pred = np.asarray(model.predict(feature_matrix(counts, stamps, hold_o)), dtype=float)
    valid = bool(np.all(np.isfinite(cand_pred)) and np.all(cand_pred >= -1e-9))
    candidate = score(actual, np.clip(cand_pred, 0, None), scale)
    baselines = evaluate_baselines(counts, hold_o, scale)

    champ = registry.champion()
    champion_eval = None
    if champ is not None:
        champion_eval = score(actual, predict(champ.model, counts, stamps, hold_o), scale)
        champion_eval["version"] = champ.version

    latency = latency_benchmark(model, counts, stamps, hold_o, calls=latency_calls)
    decision = decide(candidate, baselines, champion_eval, latency, predictions_valid=valid, policy=policy)

    y_train = np.asarray(counts, dtype=float)[train_o]
    profile_cols = {name: X_train[:, i] for i, name in enumerate(FEATURES)}
    profile_cols["target"] = y_train
    profile_cols["prediction"] = np.clip(np.asarray(model.predict(X_train), dtype=float), 0, None)
    profile = drift.build_profile(profile_cols, informational=INFORMATIONAL_DRIFT)

    best_name = min(baselines, key=lambda k: baselines[k]["mae"])
    window = {
        "train_start_utc": stamps[int(train_o[0])].isoformat(),
        "train_end_utc": stamps[int(train_o[-1])].isoformat(),
        "holdout_start_utc": stamps[split].isoformat(),
        "holdout_end_utc": stamps[-1].isoformat(),
        "train_rows": int(len(train_o)),
        "holdout_rows": int(len(hold_o)),
    }
    report = {
        "model_name": registry.name,
        "model_kind": kind,
        "seed": seed,
        "data": "synthetic",  # this repo only ever feeds the pipeline generated data
        "window": window,
        "candidate": candidate,
        "baselines": baselines,
        "best_baseline": best_name,
        "champion_before": champion_eval,
        "latency": latency,
        "gate": decision.to_dict(),
        "environment": {"python": platform.python_version(), "scikit_learn": sklearn.__version__},
    }
    metrics = {
        "holdout_mae": candidate["mae"],
        "holdout_rmse": candidate["rmse"],
        "holdout_wape_pct": candidate["wape_pct"],
        "holdout_bias_pct": candidate["bias_pct"],
        "best_baseline_mae": baselines[best_name]["mae"],
        "latency_p50_ms": latency["p50_ms"],
        "latency_p95_ms": latency["p95_ms"],
        "latency_p99_ms": latency["p99_ms"],
        "batch_rows_per_s": latency["batch_rows_per_s"],
    }
    tags = {
        "model_kind": kind,
        "gate": "passed" if decision.promote else "rejected",
        "data": "synthetic",
        "train_end_utc": window["train_end_utc"],
    }
    params = {
        "model_kind": kind,
        "seed": seed,
        "holdout_hours": holdout_hours,
        "train_window_days": train_window_days,
        "features": ",".join(FEATURES),
    }
    version = registry.register(model, params=params, metrics=metrics, tags=tags, profile=profile, report=report)
    if decision.promote:
        registry.promote(version)
    report["registered_version"] = version
    report["champion_after"] = registry.alias(CHAMPION)
    report["finished_at_unix"] = time.time()
    report["duration_s"] = round(report["finished_at_unix"] - started, 3)
    return report


def monitor(series: list[tuple[datetime, int]], registry: Registry, *, window_hours: int = 168) -> dict:
    """Score the champion on the most recent ``window_hours`` of labelled data
    and compare the window's feature/target/prediction distributions with the
    reference profile stored at promotion."""
    champ = registry.champion()
    if champ is None:
        raise RuntimeError(f"registry {registry.name!r} has no champion to monitor")
    counts, stamps = _unpack(series)
    if len(counts) - window_hours < MIN_HISTORY + 2:
        raise ValueError("not enough history before the monitoring window")
    origins = np.arange(len(counts) - window_hours, len(counts))
    X = feature_matrix(counts, stamps, origins)
    y = np.asarray(counts, dtype=float)[origins]
    pred = np.clip(np.asarray(champ.model.predict(X), dtype=float), 0, None)
    live = score(y, pred, lag1_scale(counts, int(origins[0])))
    promotion_mae = float(champ.metrics["holdout_mae"])
    ratio = live["mae"] / promotion_mae if promotion_mae else float("inf")

    current = {name: X[:, i] for i, name in enumerate(FEATURES)}
    current["target"], current["prediction"] = y, pred
    columns = drift.drift_report(champ.profile, current)
    return {
        "model_name": registry.name,
        "champion_version": champ.version,
        "data": "synthetic",
        "window": {"start_utc": stamps[int(origins[0])].isoformat(), "end_utc": stamps[-1].isoformat(),
                   "hours": window_hours},  # fmt: skip
        "live": live,
        "promotion_mae": promotion_mae,
        "mae_degradation_ratio": round(ratio, 6),
        "degradation_limit": DEGRADATION_LIMIT,
        "performance": "degraded" if ratio > DEGRADATION_LIMIT else "ok",
        "drift": columns,
        "drift_alerts": [c["column"] for c in columns if c["alerting"] and c["status"] == "alert"],
        "drift_warnings": [c["column"] for c in columns if c["alerting"] and c["status"] == "warn"],
        "finished_at_unix": time.time(),
    }
