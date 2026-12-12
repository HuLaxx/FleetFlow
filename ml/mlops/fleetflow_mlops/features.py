"""Past-only features for one-step-ahead hourly demand forecasting.

There are two implementations on purpose:

* :func:`features_at` builds the vector for a single forecast origin from a
  plain history array. This is the serving path (one request, one row).
* :func:`feature_matrix` builds many rows at once with pandas. This is the
  training path.

``tests/test_features.py`` asserts the two agree row for row, which is the
train/serve skew check, and that no feature at origin ``t`` changes when any
count at an index ``>= t`` changes, which is the leakage check.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime

import numpy as np
import pandas as pd

FEATURES: tuple[str, ...] = (
    "lag_1",
    "lag_2",
    "lag_24",
    "lag_48",
    "lag_168",
    "mean_24",
    "mean_168",
    "std_24",
    "hour",
    "hour_sin",
    "hour_cos",
    "dow",
    "is_weekend",
)
MIN_HISTORY = 168


def _calendar(ts: datetime) -> tuple[float, float, float, float, float]:
    hour, dow = ts.hour, ts.weekday()
    angle = 2 * math.pi * hour / 24
    return float(hour), math.sin(angle), math.cos(angle), float(dow), float(dow >= 5)


def features_at(history: Sequence[float] | np.ndarray, target_ts: datetime) -> np.ndarray:
    """Feature vector for forecasting the hour ``target_ts``.

    ``history`` holds the observed counts for the hours strictly before
    ``target_ts`` (oldest first); only its last 168 values are read.
    """
    h = np.asarray(history, dtype=float)
    if h.ndim != 1 or len(h) < MIN_HISTORY:
        raise ValueError(f"need at least {MIN_HISTORY} hours of history")
    last24, last168 = h[-24:], h[-168:]
    return np.array(
        [
            h[-1],
            h[-2],
            h[-24],
            h[-48],
            h[-168],
            last24.mean(),
            last168.mean(),
            last24.std(),
            *_calendar(target_ts),
        ],
        dtype=float,
    )


def feature_matrix(
    counts: Sequence[int] | np.ndarray, timestamps: Sequence[datetime], origins: Sequence[int] | np.ndarray
) -> np.ndarray:
    """Rows of :data:`FEATURES` for each origin index ``t`` (uses counts[:t] only)."""
    origins = np.asarray(origins, dtype=int)
    if len(origins) and (origins.min() < MIN_HISTORY or origins.max() >= len(counts)):
        raise ValueError(f"origins must lie in [{MIN_HISTORY}, {len(counts)})")
    past = pd.Series(np.asarray(counts, dtype=float)).shift(1)  # past[t] = counts[t-1]
    frame = pd.DataFrame(
        {
            "lag_1": past,
            "lag_2": past.shift(1),
            "lag_24": past.shift(23),
            "lag_48": past.shift(47),
            "lag_168": past.shift(167),
            "mean_24": past.rolling(24).mean(),
            "mean_168": past.rolling(168).mean(),
            "std_24": past.rolling(24).std(ddof=0),
        }
    )
    lagged = frame.to_numpy()[origins]
    calendar = np.array([_calendar(timestamps[t]) for t in origins], dtype=float).reshape(len(origins), 5)
    return np.hstack([lagged, calendar])
