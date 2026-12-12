"""Seeded SYNTHETIC hourly order counts, with an optional demand regime shift.

No real customers or orders are involved. The series has daily and weekly
seasonality, a slow trend and Poisson noise, so a learned model has something
to learn and the seasonal-naive baselines are not trivially perfect (unlike the
noise-free fixture in ``ml/data/generate_demand_fixture.py``).

The optional shift models a business change that a deployed model has never
seen: from ``shift_from_day`` overall demand is multiplied by ``shift_level``
and a new late-evening peak appears. It is what the drift monitor and the
retraining gate are exercised against in CI.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

START = datetime(2026, 6, 1, tzinfo=UTC)  # a Monday


@dataclass(frozen=True)
class ShiftSpec:
    from_day: int
    level: float = 1.35
    late_peak: float = 14.0  # extra expected orders/hour, 20:00-23:59 UTC


def expected_rate(hour_index: int, shift: ShiftSpec | None = None) -> float:
    """Expected orders in hour ``hour_index`` (the Poisson mean)."""
    ts = START + timedelta(hours=hour_index)
    hour, weekday = ts.hour, ts.weekday()
    workday = weekday < 5
    base = 6.0 + 4.0 * workday
    morning = 9.0 * math.exp(-((hour - 8.5) ** 2) / 4.0)
    evening = (12.0 if workday else 7.0) * math.exp(-((hour - 17.5) ** 2) / 5.0)
    night = -4.0 if hour < 5 else 0.0
    saturday = 5.0 * math.exp(-((hour - 12.0) ** 2) / 8.0) if weekday == 5 else 0.0
    trend = 1.0 + 0.002 * (hour_index / 24.0)
    rate = max(0.5, (base + morning + evening + night + saturday) * trend)
    if shift is not None and hour_index >= shift.from_day * 24:
        rate = rate * shift.level + (shift.late_peak if hour >= 20 else 0.0)
    return rate


def generate(days: int, *, seed: int = 7, shift: ShiftSpec | None = None) -> list[tuple[datetime, int]]:
    """Return ``days * 24`` consecutive UTC hours of synthetic counts.

    Noise is drawn per hour from one seeded generator, so a longer series with
    the same seed and shift starts with exactly the shorter one.
    """
    if days < 9:
        raise ValueError("need at least 9 days (168 h of lags plus a holdout)")
    rng = np.random.default_rng(seed)
    out = []
    for i in range(days * 24):
        lam = expected_rate(i, shift)
        out.append((START + timedelta(hours=i), int(rng.poisson(lam))))
    return out


def write_jsonl(series: list[tuple[datetime, int]], path: str | Path) -> Path:
    """Write rows in the schema ``ml/evaluation/demand_baselines.py`` accepts."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as fh:
        for ts, count in series:
            fh.write(json.dumps({"hour_utc": ts.isoformat(), "order_count": count}, sort_keys=True) + "\n")
    return target


def read_jsonl(path: str | Path) -> list[tuple[datetime, int]]:
    """Read and validate gapless UTC hourly counts."""
    rows: list[tuple[datetime, int]] = []
    with Path(path).open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            item = json.loads(line)
            if set(item) != {"hour_utc", "order_count"}:
                raise ValueError(f"line {n}: expected exactly hour_utc and order_count")
            ts = datetime.fromisoformat(str(item["hour_utc"]).replace("Z", "+00:00"))
            if ts.tzinfo is None or ts.utcoffset() != timedelta(0):
                raise ValueError(f"line {n}: hour_utc must be UTC")
            count = item["order_count"]
            if type(count) is not int or count < 0:
                raise ValueError(f"line {n}: order_count must be a non-negative integer")
            if rows and ts != rows[-1][0] + timedelta(hours=1):
                raise ValueError(f"line {n}: hours must be consecutive and unique")
            rows.append((ts, count))
    if not rows:
        raise ValueError("no rows")
    return rows
