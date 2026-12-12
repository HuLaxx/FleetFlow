"""In-process version of ci/scenario.sh plus CLI and metrics checks (LocalRegistry, SYNTHETIC data)."""

import json
import re

import pytest

from fleetflow_mlops import cli, pipeline, report, synthetic
from fleetflow_mlops.registry import CHAMPION, LocalRegistry

PROM_LINE = re.compile(r'^[a-z_:]+(\{([a-z_]+="[^"]*",?)*\})? -?[0-9.e+-]+$|^# (HELP|TYPE) ')


@pytest.fixture(scope="module")
def scenario(shifted_series, tmp_path_factory):
    reg = LocalRegistry(tmp_path_factory.mktemp("reg"), "demand")
    out = {"reg": reg}
    out["v1"] = pipeline.train_and_gate(shifted_series[: 56 * 24], reg, kind="gbm", latency_calls=100)
    out["v2"] = pipeline.train_and_gate(shifted_series[: 56 * 24], reg, kind="mean", latency_calls=100)
    out["m_normal"] = pipeline.monitor(shifted_series[: 63 * 24], reg)
    out["m_shift"] = pipeline.monitor(shifted_series[: 70 * 24], reg)
    out["v3"] = pipeline.train_and_gate(
        shifted_series[: 91 * 24], reg, kind="gbm", latency_calls=100, train_window_days=14
    )
    out["m_after"] = pipeline.monitor(shifted_series[: 98 * 24], reg)
    return out


def test_first_gbm_promoted_and_beats_every_baseline(scenario):
    v1 = scenario["v1"]
    assert v1["gate"]["promote"] and v1["registered_version"] == "1" and v1["champion_after"] == "1"
    assert all(v1["candidate"]["mae"] < b["mae"] for b in v1["baselines"].values())
    assert v1["data"] == "synthetic" and v1["window"]["holdout_rows"] == 168


def test_bad_challenger_rejected_and_kept_for_audit(scenario):
    v2, reg = scenario["v2"], scenario["reg"]
    assert not v2["gate"]["promote"]
    assert {"beats_best_baseline", "beats_champion"} <= set(v2["gate"]["failed"])
    assert v2["registered_version"] == "2" and v2["champion_after"] == "1"
    assert v2["champion_before"]["version"] == "1"
    assert {v["version"]: v["tags"]["gate"] for v in reg.versions()}["2"] == "rejected"


def test_normal_week_is_healthy(scenario):
    m = scenario["m_normal"]
    assert m["champion_version"] == "1" and m["performance"] == "ok" and m["drift_alerts"] == []
    assert m["mae_degradation_ratio"] < 1.1


def test_regime_shift_detected(scenario):
    m = scenario["m_shift"]
    assert m["performance"] == "degraded" and m["mae_degradation_ratio"] > pipeline.DEGRADATION_LIMIT
    assert "target" in m["drift_alerts"] and "lag_1" in m["drift_alerts"]
    informational = {c["column"] for c in m["drift"] if not c["alerting"]}
    assert informational == set(pipeline.INFORMATIONAL_DRIFT)
    assert not informational & set(m["drift_alerts"])


def test_retrain_on_recent_data_replaces_degraded_champion(scenario):
    v3, reg = scenario["v3"], scenario["reg"]
    assert v3["gate"]["promote"] and v3["champion_after"] == "3"
    assert v3["candidate"]["mae"] < v3["champion_before"]["mae"] * 0.98
    assert v3["window"]["train_rows"] == 14 * 24
    assert reg.alias(CHAMPION) == "3" and reg.alias("previous_champion") == "1"
    m = scenario["m_after"]
    assert m["champion_version"] == "3" and m["performance"] == "ok" and m["drift_alerts"] == []


def test_prometheus_text_is_well_formed(scenario):
    gate = report.gate_metrics(scenario["v2"])
    mon = report.monitor_metrics(scenario["m_shift"])
    for text in (gate, mon):
        assert text.endswith("\n")
        for line in text.splitlines():
            assert PROM_LINE.match(line), line
    assert 'fleetflow_model_gate_passed{model="demand",model_kind="mean"} 0' in gate
    assert 'fleetflow_model_inference_latency_seconds{model="demand",quantile="0.99"}' in gate
    assert 'column="target",model="demand",version="1"} 2' in mon
    assert 'fleetflow_model_drift_status_code{alerting="false",column="mean_168"' in mon


def test_markdown_summaries(scenario):
    assert "REJECTED" in report.gate_markdown(scenario["v2"])
    assert "PROMOTED" in report.gate_markdown(scenario["v3"]) and "champion v1" in report.gate_markdown(scenario["v3"])
    md = report.monitor_markdown(scenario["m_shift"])
    assert "DEGRADED" in md and "(informational)" in md


def test_monitor_without_champion_and_short_window(tmp_path, shifted_series):
    reg = LocalRegistry(tmp_path, "empty")
    with pytest.raises(RuntimeError, match="no champion"):
        pipeline.monitor(shifted_series[: 20 * 24], reg)


def test_train_window_too_small(tmp_path, shifted_series):
    with pytest.raises(ValueError, match="at least 7 days"):
        pipeline.train_and_gate(
            shifted_series[: 30 * 24], LocalRegistry(tmp_path, "m"), train_window_days=3, latency_calls=10
        )


def test_cli_end_to_end_with_expectations(tmp_path):
    data, reg = tmp_path / "d.jsonl", str(tmp_path / "reg")
    assert cli.main(["generate", "--out", str(data), "--days", "70", "--shift-from-day", "63"]) == 0
    common = ["--data", str(data), "--registry", reg, "--name", "m"]
    args = common + ["--use-days", "56", "--latency-calls", "50"]
    rep, prom, md = tmp_path / "r.json", tmp_path / "t.prom", tmp_path / "s.md"
    extra = ["--report", str(rep), "--metrics-out", str(prom), "--summary-md", str(md)]
    assert cli.main(["train", *args, "--model", "gbm", "--expect", "promote", "--expect-champion", "1", *extra]) == 0
    assert json.loads(rep.read_text())["champion_after"] == "1"
    assert "fleetflow_model_gate_passed" in prom.read_text() and "PROMOTED" in md.read_text()
    # a wrong expectation turns into a non-zero exit
    assert cli.main(["train", *args, "--model", "mean", "--expect", "promote"]) == 1
    assert cli.main(["train", *args, "--model", "mean", "--expect-champion", "2"]) == 1
    assert cli.main(["monitor", *common, "--use-days", "63", "--expect-performance", "ok",
                     "--expect-no-drift-alerts"]) == 0  # fmt: skip
    assert cli.main(["monitor", *common, "--use-days", "70", "--expect-performance", "degraded",
                     "--expect-drift-alert", "target"]) == 0  # fmt: skip
    assert cli.main(["monitor", *common, "--use-days", "70", "--expect-performance", "ok",
                     "--expect-no-drift-alerts", "--expect-drift-alert", "hour"]) == 1  # fmt: skip
    with pytest.raises(SystemExit):
        cli.main(["monitor", *common, "--use-days", "71"])


def test_generated_file_is_synthetic_and_valid(tmp_path):
    path = tmp_path / "x.jsonl"
    cli.main(["generate", "--out", str(path), "--days", "9"])
    assert len(synthetic.read_jsonl(path)) == 9 * 24
