import numpy as np
import pytest

from fleetflow_mlops import modeling


def test_baselines_match_repo_implementation(normal_series, repo_baselines):
    counts = [c for _, c in normal_series]
    ref = repo_baselines
    for t in (168, 400, len(counts) - 1):
        assert modeling.baseline_forecasts(counts, t) == ref.predict_at(counts, t)


def test_score_hand_computed():
    m = modeling.score([10, 20, 30, 40], [12, 18, 33, 40], lag1_scale=10.0)
    assert m["n"] == 4
    assert m["mae"] == pytest.approx(7 / 4)
    assert m["rmse"] == pytest.approx(np.sqrt((4 + 4 + 9) / 4))
    assert m["wape_pct"] == pytest.approx(7 / 100 * 100)
    assert m["bias_pct"] == pytest.approx(3 / 100 * 100)
    assert m["mase_lag1"] == pytest.approx(0.175)
    with pytest.raises(ValueError):
        modeling.score([], [])
    with pytest.raises(ValueError):
        modeling.score([1, 2], [1])


def test_split_is_chronological_and_validated():
    train, hold = modeling.split_origins(56 * 24, 168)
    assert train[0] == 168 and train[-1] + 1 == hold[0] and hold[-1] == 56 * 24 - 1
    assert len(hold) == 168
    with pytest.raises(ValueError):
        modeling.split_origins(56 * 24, 12)
    with pytest.raises(ValueError):
        modeling.split_origins(14 * 24, 168)


@pytest.mark.parametrize("kind", modeling.MODEL_KINDS)
def test_models_fit_and_predict_non_negative(normal_series, kind):
    counts = [c for _, c in normal_series]
    stamps = [t for t, _ in normal_series]
    train, hold = modeling.split_origins(len(counts), 168)
    model, X = modeling.fit(kind, counts, stamps, train)
    pred = modeling.predict(model, counts, stamps, hold)
    assert X.shape[0] == len(train) and pred.shape == (168,)
    assert np.all(np.isfinite(pred)) and np.all(pred >= 0)


def test_unknown_kind():
    with pytest.raises(ValueError, match="unknown model kind"):
        modeling.make_model("prophet")


def test_latency_benchmark_shape(normal_series):
    counts = [c for _, c in normal_series]
    stamps = [t for t, _ in normal_series]
    train, hold = modeling.split_origins(len(counts), 168)
    model, _ = modeling.fit("ridge", counts, stamps, train)
    lat = modeling.latency_benchmark(model, counts, stamps, hold, calls=200)
    assert lat["single_calls"] == 200 and lat["batch_rows"] == 168
    assert 0 < lat["p50_ms"] <= lat["p95_ms"] <= lat["p99_ms"]
    assert lat["batch_rows_per_s"] > 0
