"""Latency summaries for the benchmark (no NumPy needed)."""
from __future__ import annotations

import math
from collections.abc import Sequence


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile (NumPy's default method). ``q`` is in [0, 100]."""
    if not values:
        raise ValueError("percentile of an empty sample")
    if not 0 <= q <= 100:
        raise ValueError(f"q must be in [0, 100], got {q}")
    ordered = sorted(values)
    rank = (len(ordered) - 1) * q / 100
    low, high = math.floor(rank), math.ceil(rank)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def summarise(values: Sequence[float], digits: int = 1) -> dict:
    """n, mean, p50, p95, p99 and max, rounded for reporting."""
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "mean": round(sum(values) / len(values), digits),
        "p50": round(percentile(values, 50), digits),
        "p95": round(percentile(values, 95), digits),
        "p99": round(percentile(values, 99), digits),
        "max": round(max(values), digits),
    }


def stage_p50(batches: Sequence[dict]) -> dict:
    """Median of each ``stage_ms`` entry across micro-batches, in first-seen order."""
    names: list[str] = []
    for b in batches:
        names += [n for n in b.get("stage_ms", {}) if n not in names]
    return {n: round(percentile([b["stage_ms"][n] for b in batches if n in b.get("stage_ms", {})], 50), 1)
            for n in names}
