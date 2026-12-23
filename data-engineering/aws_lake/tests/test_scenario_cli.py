import json

import pytest

from fleetflow_aws_lake import cli
from fleetflow_aws_lake.config import LakeConfig
from fleetflow_aws_lake.scenario import latency_summary, percentile, run_benchmark, run_scenario


def test_full_scenario_passes(lake):
    report = run_scenario(lake, valid=600, duplicates=40, invalid=10, late=15)
    failed = [c for c in report.checks if not c.passed]
    assert not failed, failed
    assert len(report.checks) == 12
    assert report.facts["consume"]["replayed_batches"] >= 1
    assert "2026-10-30" in report.facts["clean_partitions"]


def test_benchmark_reports_percentiles(lake):
    out = run_benchmark(lake, events=500)
    assert out["consume_records"] == 500
    assert out["batch_commit_latency_ms"]["count"] >= 10
    assert out["batch_commit_latency_ms"]["p50"] <= out["batch_commit_latency_ms"]["p99"]


def test_percentile_nearest_rank():
    values = list(range(1, 101))
    assert (percentile(values, 50), percentile(values, 95), percentile(values, 99)) == (50, 95, 99)
    assert percentile([], 50) == 0.0
    assert latency_summary([])["count"] == 0


def test_config_from_terraform_outputs(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:5000")
    outputs = {
        "aws_region": {"value": "eu-west-2"},
        "raw_clean_curated_bucket": {"value": "lake"},
        "gps_stream_name": {"value": "gps"},
        "stream_checkpoint_table": {"value": "cp"},
        "glue_catalog_database": {"value": "db"},
    }
    path = tmp_path / "tf.json"
    path.write_text(json.dumps(outputs))
    assert LakeConfig.from_terraform_outputs(path) == LakeConfig(
        "eu-west-2", "lake", "gps", "cp", "db", "http://127.0.0.1:5000"
    )
    outputs["gps_stream_name"]["value"] = ""
    path.write_text(json.dumps(outputs))
    with pytest.raises(ValueError, match="enable_stream_ingest"):
        LakeConfig.from_terraform_outputs(path)
    del outputs["gps_stream_name"]
    path.write_text(json.dumps(outputs))
    with pytest.raises(KeyError):
        LakeConfig.from_terraform_outputs(path)


def test_config_from_env(monkeypatch):
    for k, v in {
        "AWS_REGION": "eu-west-1",
        "FLEETFLOW_LAKE_BUCKET": "b",
        "FLEETFLOW_GPS_STREAM": "s",
        "FLEETFLOW_CHECKPOINT_TABLE": "t",
        "FLEETFLOW_GLUE_DATABASE": "d",
    }.items():
        monkeypatch.setenv(k, v)
    assert LakeConfig.from_env() == LakeConfig("eu-west-1", "b", "s", "t", "d", None)


def _env(monkeypatch, cfg):
    monkeypatch.setenv("FLEETFLOW_LAKE_BUCKET", cfg.bucket)
    monkeypatch.setenv("FLEETFLOW_GPS_STREAM", cfg.stream)
    monkeypatch.setenv("FLEETFLOW_CHECKPOINT_TABLE", cfg.checkpoint_table)
    monkeypatch.setenv("FLEETFLOW_GLUE_DATABASE", cfg.glue_database)
    monkeypatch.setenv("AWS_REGION", cfg.region)


def test_cli_commands(lake, monkeypatch, tmp_path, capsys):
    _env(monkeypatch, lake.cfg)
    assert (
        cli.main(
            [
                "--batch-size",
                "50",
                "scenario",
                "--valid",
                "300",
                "--duplicates",
                "20",
                "--invalid",
                "5",
                "--late",
                "5",
                "--report",
                str(tmp_path / "s.json"),
            ]
        )
        == 0
    )
    assert json.loads((tmp_path / "s.json").read_text())["passed"] is True
    assert cli.main(["bench", "--events", "200", "--report", str(tmp_path / "b.json")]) == 0
    assert json.loads((tmp_path / "b.json").read_text())["consume_records"] == 200
    assert cli.main(["consume"]) == 0
    assert "PASS" in capsys.readouterr().err


def test_cli_bootstrap_refuses_real_aws(lake, monkeypatch):
    _env(monkeypatch, lake.cfg)
    with pytest.raises(SystemExit):
        cli.main(["bootstrap"])
