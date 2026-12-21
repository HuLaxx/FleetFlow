"""Data and prediction drift: Population Stability Index and two-sample KS.

At promotion time a *reference profile* is stored with the model version: for
each feature (and for the target and the model's predictions) the quantile
bin edges of the training data and the share of rows in each bin. Monitoring
later bins the live window with the same edges and compares shares, which is
how PSI is computed in production without keeping the raw training data.

Thresholds follow the common PSI rule of thumb: < 0.10 stable, 0.10-0.25
moderate shift (warn), >= 0.25 significant shift (alert).

Some columns are *informational*: their PSI is computed and exported but
never raises an alert. Rolling aggregates of the target (``mean_24``,
``mean_168``, ``std_24``) are the case here: within a one-week window they
are almost constant and strongly autocorrelated, so a normal week with a
slight upward trend already lands outside the training deciles (PSI > 7 on a
week with no regime change, measured while building this). Alerting on them
would page on noise; the raw lags, the target and the predictions carry the
same shift without that artefact.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass

import numpy as np

PSI_WARN = 0.10
PSI_ALERT = 0.25
EPS = 1e-4
STATUS_CODE = {"ok": 0, "warn": 1, "alert": 2}


def _edges(reference: np.ndarray, bins: int) -> np.ndarray:
    qs = np.quantile(reference, np.linspace(0, 1, bins + 1)[1:-1])
    return np.unique(qs)


def _shares(values: np.ndarray, edges: np.ndarray) -> np.ndarray:
    idx = np.searchsorted(edges, values, side="right")
    counts = np.bincount(idx, minlength=len(edges) + 1).astype(float)
    return counts / counts.sum()


def column_profile(values: Sequence[float], bins: int = 10, sample_size: int = 500) -> dict:
    """Bin edges, bin shares and an evenly spaced sorted sample (for KS)."""
    arr = np.asarray(values, dtype=float)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ValueError("profile needs a non-empty, finite column")
    edges = _edges(arr, bins)
    srt = np.sort(arr)
    take = np.linspace(0, srt.size - 1, min(sample_size, srt.size)).round().astype(int)
    return {
        "edges": edges.tolist(),
        "shares": _shares(arr, edges).tolist(),
        "n": int(arr.size),
        "mean": float(arr.mean()),
        "sample": srt[take].tolist(),
    }


def psi(reference_shares: Sequence[float], current_shares: Sequence[float]) -> float:
    r = np.clip(np.asarray(reference_shares, dtype=float), EPS, None)
    c = np.clip(np.asarray(current_shares, dtype=float), EPS, None)
    return float(np.sum((c - r) * np.log(c / r)))


def ks_statistic(a: Sequence[float], b: Sequence[float]) -> float:
    """Two-sample Kolmogorov-Smirnov D (max distance between empirical CDFs)."""
    x, y = np.sort(np.asarray(a, dtype=float)), np.sort(np.asarray(b, dtype=float))
    grid = np.concatenate([x, y])
    cdf_x = np.searchsorted(x, grid, side="right") / x.size
    cdf_y = np.searchsorted(y, grid, side="right") / y.size
    return float(np.max(np.abs(cdf_x - cdf_y)))


def status_for(value: float, warn: float = PSI_WARN, alert: float = PSI_ALERT) -> str:
    return "alert" if value >= alert else "warn" if value >= warn else "ok"


@dataclass
class ColumnDrift:
    column: str
    psi: float
    ks: float
    reference_mean: float
    current_mean: float
    status: str
    alerting: bool = True


def compare(profile: dict, current: Sequence[float], column: str, alerting: bool = True) -> ColumnDrift:
    arr = np.asarray(current, dtype=float)
    if arr.size == 0:
        raise ValueError(f"no current values for {column}")
    edges = np.asarray(profile["edges"], dtype=float)
    value = psi(profile["shares"], _shares(arr, edges))
    return ColumnDrift(
        column=column,
        psi=round(value, 6),
        ks=round(ks_statistic(profile["sample"], arr), 6),
        reference_mean=round(profile["mean"], 6),
        current_mean=round(float(arr.mean()), 6),
        status=status_for(value),
        alerting=alerting,
    )


def build_profile(columns: dict[str, Sequence[float]], bins: int = 10, informational: Sequence[str] = ()) -> dict:
    unknown = set(informational) - set(columns)
    if unknown:
        raise ValueError(f"informational columns not profiled: {sorted(unknown)}")
    return {
        "bins": bins,
        "psi_warn": PSI_WARN,
        "psi_alert": PSI_ALERT,
        "informational": sorted(informational),
        "columns": {name: column_profile(vals, bins) for name, vals in columns.items()},
    }


def drift_report(profile: dict, current: dict[str, Sequence[float]]) -> list[dict]:
    missing = set(profile["columns"]) - set(current)
    if missing:
        raise ValueError(f"current window lacks profiled columns: {sorted(missing)}")
    quiet = set(profile.get("informational", ()))
    return [
        asdict(compare(profile["columns"][name], current[name], name, alerting=name not in quiet))
        for name in profile["columns"]
    ]
