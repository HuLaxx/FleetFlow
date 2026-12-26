"""The CLI parser and the Databricks bundle job that calls it (no Spark needed)."""
from pathlib import Path

import pytest
import yaml

from fleetflow_delta.cli import build_parser

BUNDLE = Path(__file__).resolve().parents[2] / "databricks" / "databricks.yml"


def test_cli_parses_each_command():
    p = build_parser()
    assert p.parse_args(["gold", "--root", "/x", "--full"]).full is True
    a = p.parse_args(["ingest", "--root", "/x", "--bootstrap", "b:9092", "--max-offsets-per-trigger", "10"])
    assert a.max_offsets_per_trigger == 10 and a.topic == "gps.location"
    assert p.parse_args(["maintain", "--root", "/x"]).vacuum_hours == 168.0
    with pytest.raises(SystemExit):
        p.parse_args(["gold"])


def test_bundle_delta_job_runs_existing_scripts_with_valid_arguments():
    bundle = yaml.safe_load(BUNDLE.read_text())
    job = bundle["resources"]["jobs"]["fleetflow_delta_gold"]
    parser = build_parser()
    assert [t["task_key"] for t in job["tasks"]] == ["refresh_gold", "optimize_silver"]
    for task in job["tasks"]:
        spt = task["spark_python_task"]
        assert (BUNDLE.parent / spt["python_file"]).resolve().is_file()
        args = [a.replace("${var.delta_root}", bundle["variables"]["delta_root"]["default"])
                for a in spt["parameters"]]
        parsed = parser.parse_args(args)
        assert parsed.root.startswith("/Volumes/")
    for path in bundle["sync"]["paths"]:
        assert (BUNDLE.parent / path).resolve().is_dir()
