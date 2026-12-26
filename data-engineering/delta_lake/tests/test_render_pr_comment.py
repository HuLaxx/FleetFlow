import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))

import render_pr_comment as r  # noqa: E402

JUNIT = """<?xml version="1.0"?><testsuites><testsuite tests="3" failures="1" errors="0" skipped="1">
<testcase classname="tests.test_a" name="ok"/><testcase classname="tests.test_a" name="bad"><failure/></testcase>
<testcase classname="tests.test_a" name="skip"><skipped/></testcase></testsuite></testsuites>"""


def _artifacts(tmp_path, *, with_logs=True):
    unit, kafka = tmp_path / "delta-unit", tmp_path / "delta-kafka"
    unit.mkdir()
    kafka.mkdir()
    (unit / "junit.xml").write_text(JUNIT)
    (unit / "coverage.json").write_text(json.dumps({"totals": {"percent_covered": 91.234}}))
    (unit / "ruff.txt").write_text("All checks passed!\n")
    (tmp_path / "coverage-combined.json").write_text(json.dumps({"totals": {"percent_covered": 95.0}}))
    (kafka / "delta_scenario.json").write_text(json.dumps({
        "passed": 1, "failed": 1,
        "checks": [{"stage": "wave 1", "name": "a", "ok": True, "detail": "x|y"},
                   {"stage": "wave 2", "name": "b", "ok": False, "detail": "z"}]}))
    (kafka / "delta_bench.json").write_text(json.dumps({
        "events": 200000, "ingest_events_per_second": 1234, "micro_batches": 40,
        "max_offsets_per_trigger": 5000, "batch_commit_ms": {"p50": 1.0, "p95": 2.0, "p99": 3.0},
        "stage_ms_p50": {"bronze": 400.0, "silver_merge": 900.0},
        "batch_size_sweep": [{"max_offsets_per_trigger": 20000, "records_per_second": 4321,
                              "batch_commit_ms": {"p50": 4.5}}],
        "gold_full_build": {"keys_recomputed": 10, "seconds": 1.5},
        "late_wave": {"gold_incremental": {"cdf_rows": 5000, "keys_recomputed": 50, "seconds": 0.9}},
        "optimize_zorder": {"active_files_before": 80, "active_files_after": 2}, "scope": "synthetic"}))
    if with_logs:
        (kafka / "scenario.log").write_text("\n".join(f"line {i}" for i in range(200)))
    return tmp_path


def test_render_success_and_failure_sections(tmp_path):
    needs = {"unit": {"result": "success"}, "kafka": {"result": "failure"}}
    text = r.render(_artifacts(tmp_path), needs, "https://run", "abcdef1234")
    assert text.startswith(r.MARKER)
    assert "1 passed, 1 failed, 1 skipped" in text and "91.2% from the tests" in text
    assert "95.0% with the Kafka scenario" in text and "bronze 400.0, silver_merge 900.0" in text
    assert "Same data, 20,000 offsets per trigger | 4,321 records/s, commit p50 4.5 ms" in text
    assert "`tests.test_a.bad`" in text
    assert "**ruff:** clean" in text
    assert "1 passed, 1 failed" in text and "x\\|y" in text
    assert "1,234 events/s" in text and "1.0 / 2.0 / 3.0 ms" in text and "80 → 2" in text
    assert "line 199" in text and "line 139" not in text  # last 60 lines only
    assert "`abcdef1`" in text


def test_render_with_nothing_uploaded(tmp_path):
    needs = {"unit": {"result": "failure"}, "kafka": {"result": "skipped"}}
    text = r.render(tmp_path, needs, "https://run", "0" * 40)
    assert "❌ failure" in text and "⏭️ skipped" in text
    assert "before the tests ran" in text


def test_helpers_tolerate_bad_input(tmp_path):
    (tmp_path / "bad.xml").write_text("<not xml")
    (tmp_path / "bad.json").write_text("{")
    assert r.junit_summary(tmp_path / "bad.xml") is None
    assert r.coverage_percent(tmp_path / "bad.json") is None
    assert r.tail(tmp_path / "missing.log") is None


def test_main_writes_markdown(tmp_path, capsys):
    assert r.main([str(_artifacts(tmp_path)), json.dumps({"unit": {"result": "success"}}), "u", "s" * 8]) == 0
    assert "Delta Lake medallion" in capsys.readouterr().out


def test_ruff_findings_are_shown(tmp_path):
    root = _artifacts(tmp_path)
    (root / "delta-unit" / "ruff.txt").write_text("x.py:1:1: F401 unused\n")
    text = r.render(root, {"unit": {"result": "failure"}}, "u", "s" * 8)
    assert "findings below" in text and "F401" in text
