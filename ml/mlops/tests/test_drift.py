import math

import numpy as np
import pytest

from fleetflow_mlops import drift


def test_psi_zero_for_identical_and_hand_computed_value():
    assert drift.psi([0.5, 0.5], [0.5, 0.5]) == 0
    expected = (0.7 - 0.5) * math.log(0.7 / 0.5) + (0.3 - 0.5) * math.log(0.3 / 0.5)
    assert drift.psi([0.5, 0.5], [0.7, 0.3]) == pytest.approx(expected)
    # empty bins are floored at EPS instead of producing inf
    assert math.isfinite(drift.psi([1.0, 0.0], [0.0, 1.0]))


def test_ks_matches_scipy():
    stats = pytest.importorskip("scipy.stats")
    rng = np.random.default_rng(0)
    a, b = rng.normal(0, 1, 400), rng.normal(0.3, 1.2, 300)
    assert drift.ks_statistic(a, b) == pytest.approx(stats.ks_2samp(a, b).statistic)


def test_same_distribution_is_ok_and_shift_alerts():
    rng = np.random.default_rng(1)
    profile = drift.build_profile({"x": rng.poisson(12, 2000)})
    same = drift.drift_report(profile, {"x": rng.poisson(12, 500)})[0]
    moved = drift.drift_report(profile, {"x": rng.poisson(20, 500)})[0]
    assert same["status"] == "ok" and same["psi"] < drift.PSI_WARN
    assert moved["status"] == "alert" and moved["psi"] >= drift.PSI_ALERT and moved["ks"] > 0.3


def test_status_thresholds():
    assert drift.status_for(0.099) == "ok"
    assert drift.status_for(0.10) == "warn"
    assert drift.status_for(0.25) == "alert"


def test_constant_column_collapses_to_one_edge():
    profile = drift.column_profile([3.0] * 50)
    assert profile["edges"] == [3.0] and profile["shares"] == [0.0, 1.0]
    assert drift.compare(profile, [3.0] * 10, "c").psi == 0
    assert drift.compare(profile, [1.0] * 10, "c").status == "alert"


def test_informational_columns_never_alert():
    rng = np.random.default_rng(2)
    cols = {"x": rng.normal(0, 1, 500), "agg": rng.normal(0, 1, 500)}
    profile = drift.build_profile(cols, informational=["agg"])
    rep = {r["column"]: r for r in drift.drift_report(profile, {"x": cols["x"], "agg": cols["agg"] + 5})}
    assert rep["agg"]["status"] == "alert" and rep["agg"]["alerting"] is False
    assert rep["x"]["alerting"] is True


def test_errors():
    profile = drift.build_profile({"x": [1.0, 2.0, 3.0]})
    with pytest.raises(ValueError, match="lacks"):
        drift.drift_report(profile, {})
    with pytest.raises(ValueError, match="not profiled"):
        drift.build_profile({"x": [1.0]}, informational=["y"])
    with pytest.raises(ValueError):
        drift.column_profile([1.0, float("nan")])
    with pytest.raises(ValueError):
        drift.compare(profile["columns"]["x"], [], "x")
