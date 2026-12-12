import numpy as np
import pytest

from fleetflow_mlops.features import FEATURES, MIN_HISTORY, feature_matrix, features_at


def test_train_and_serve_paths_agree(normal_series):
    """Train/serve skew check: the batch (pandas) and single-request paths match row for row."""
    counts = [c for _, c in normal_series]
    stamps = [t for t, _ in normal_series]
    origins = np.arange(MIN_HISTORY, len(counts))
    batch = feature_matrix(counts, stamps, origins)
    single = np.vstack([features_at(counts[:t], stamps[t]) for t in origins])
    assert batch.shape == (len(origins), len(FEATURES))
    np.testing.assert_allclose(batch, single, rtol=0, atol=1e-9)


def test_no_future_leakage(normal_series):
    counts = np.array([c for _, c in normal_series], dtype=float)
    stamps = [t for t, _ in normal_series]
    t = 500
    before = feature_matrix(counts, stamps, [t])
    tampered = counts.copy()
    tampered[t:] = 10_000  # change the target hour and everything after it
    after = feature_matrix(tampered, stamps, [t])
    np.testing.assert_array_equal(before, after)


def test_known_values():
    counts = list(range(200))
    from datetime import UTC, datetime, timedelta

    stamps = [datetime(2026, 6, 6, tzinfo=UTC) + timedelta(hours=i) for i in range(200)]  # a Saturday
    row = dict(zip(FEATURES, feature_matrix(counts, stamps, [190])[0], strict=True))
    assert row["lag_1"] == 189 and row["lag_2"] == 188 and row["lag_24"] == 166
    assert row["lag_48"] == 142 and row["lag_168"] == 22
    assert row["mean_24"] == pytest.approx(np.mean(range(166, 190)))
    assert row["mean_168"] == pytest.approx(np.mean(range(22, 190)))
    assert row["hour"] == stamps[190].hour and row["dow"] == stamps[190].weekday()
    assert row["is_weekend"] == float(stamps[190].weekday() >= 5)


def test_rejects_short_history_and_bad_origins(normal_series):
    counts = [c for _, c in normal_series]
    stamps = [t for t, _ in normal_series]
    with pytest.raises(ValueError):
        features_at(counts[:100], stamps[100])
    with pytest.raises(ValueError):
        feature_matrix(counts, stamps, [10])
    with pytest.raises(ValueError):
        feature_matrix(counts, stamps, [len(counts)])
