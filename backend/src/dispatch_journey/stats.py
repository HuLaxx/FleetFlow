"""Latency statistics with an explicit, reproducible percentile definition."""

import math
from collections.abc import Sequence


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile: the smallest sample with at least q% of samples <= it.

    Nearest-rank never interpolates, so every reported percentile is a latency
    that was actually observed. With n samples, p99 equals the maximum whenever
    n < 100; reports always carry n so readers can judge that.
    """
    if not values:
        raise ValueError("percentile of an empty sample")
    if not 0 < q <= 100:
        raise ValueError("q must be in (0, 100]")
    ordered = sorted(values)
    rank = math.ceil(q / 100 * len(ordered))
    return ordered[rank - 1]


def latency_summary(samples_ms: Sequence[float]) -> dict[str, float | int]:
    """n, min, mean, p50, p95, p99 and max of millisecond samples (rounded to 0.01 ms)."""
    if not samples_ms:
        return {"n": 0}
    return {
        "n": len(samples_ms),
        "min_ms": round(min(samples_ms), 2),
        "mean_ms": round(sum(samples_ms) / len(samples_ms), 2),
        "p50_ms": round(percentile(samples_ms, 50), 2),
        "p95_ms": round(percentile(samples_ms, 95), 2),
        "p99_ms": round(percentile(samples_ms, 99), 2),
        "max_ms": round(max(samples_ms), 2),
    }
