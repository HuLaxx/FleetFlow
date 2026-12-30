import pytest

from fleetflow_anomaly.stats import percentile, percentiles


def test_percentiles_match_linear_interpolation():
    data = list(range(1, 101))
    assert percentile(data, 50) == pytest.approx(50.5)
    assert percentile(data, 95) == pytest.approx(95.05)
    assert percentile([7], 99) == 7.0 and percentile([], 50) is None
    assert percentiles([1, 2, 3, 4]) == {"p50": 2.5, "p95": 3.85, "p99": 3.97}
    assert percentiles([]) == {"p50": None, "p95": None, "p99": None}
