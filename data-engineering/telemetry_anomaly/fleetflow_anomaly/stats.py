"""Percentiles with linear interpolation (numpy's default method), stdlib only."""
from __future__ import annotations

from collections.abc import Iterable


def percentile(values: Iterable[float], q: float) -> float | None:
    data = sorted(float(v) for v in values)
    if not data:
        return None
    if len(data) == 1:
        return data[0]
    pos = (len(data) - 1) * q / 100
    lo = int(pos)
    hi = min(lo + 1, len(data) - 1)
    return data[lo] + (data[hi] - data[lo]) * (pos - lo)


def percentiles(values: Iterable[float], qs=(50, 95, 99)) -> dict[str, float | None]:
    data = list(values)
    return {f"p{q}": (None if (v := percentile(data, q)) is None else round(v, 2)) for q in qs}
