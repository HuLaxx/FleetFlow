import json

from warehouse_portability import ci_report


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_parsers():
    assert ci_report.pytest_summary("==== 3 failed, 40 passed in 2.1s ====") == "3 failed, 40 passed in 2.1s"
    assert ci_report.pytest_summary("nothing") is None
    assert ci_report.coverage_total("Name Stmts Miss Cover\nTOTAL  300  12  96%\n") == "96%"
    log = "x\nDone. PASS=40 WARN=0 ERROR=0 SKIP=0 NO-OP=0 TOTAL=40\n"
    assert ci_report.dbt_summary(log) == "Done. PASS=40 WARN=0 ERROR=0 SKIP=0 NO-OP=0 TOTAL=40"
    assert (
        ci_report.dbt_summary("Done. PASS=3 WARN=0 ERROR=1 SKIP=2 TOTAL=6")
        == "Done. PASS=3 WARN=0 ERROR=1 SKIP=2 TOTAL=6"
    )


def test_dbt_summary_accepts_newer_counters_and_colour_codes():
    log = "\x1b[0m20:49:50  Done. PASS=44 WARN=0 ERROR=0 SKIP=0 NO-OP=0 REUSED=0 TOTAL=44\n"
    assert ci_report.dbt_summary(log) == "Done. PASS=44 WARN=0 ERROR=0 SKIP=0 NO-OP=0 REUSED=0 TOTAL=44"


def test_report_on_success_has_numbers_and_no_log_tails(tmp_path):
    write(tmp_path / "unit/pytest.log", "TOTAL 100 2 98%\n===== 50 passed in 1s =====\n")
    write(tmp_path / "unit/lint_source.json", json.dumps({"source_files_scanned": 17, "source_findings": 0}))
    write(tmp_path / "emulated/dbt_sf_full.log", "Done. PASS=45 WARN=0 ERROR=0 SKIP=0 TOTAL=45\n")
    write(tmp_path / "emulated/timing.json", json.dumps({"dbt_sf_full_seconds": 12.5}))
    write(
        tmp_path / "emulated/load.json",
        json.dumps({"rows_total": 5000, "seconds": 3.2, "all_counts_match": True}),
    )
    write(
        tmp_path / "emulated/parity.json",
        json.dumps(
            {
                "all_equal": True,
                "tables_compared": 1,
                "rows_compared": 10,
                "cells_compared": 40,
                "cells_different": 0,
                "tables": [{"table": "dim_date", "left_rows": 10, "right_rows": 10, "cells_different": 0}],
            }
        ),
    )
    write(tmp_path / "emulated/versions.txt", "## .venv-sf\nfakesnow==0.13.2\ndbt-snowflake==1.10.1\n")
    write(tmp_path / "live/status.txt", "Skipped: no SNOWFLAKE_ACCOUNT secret")
    report = ci_report.build_report(tmp_path, {"unit": "success", "emulated": "success", "live": "success"})
    assert "50 passed" in report and "coverage 98%" in report and "17 SQL files, 0 findings" in report
    assert "full build: `Done. PASS=45 WARN=0 ERROR=0 SKIP=0 TOTAL=45` (12.5 s)" in report
    assert "5,000 rows in 3.2 s" in report
    assert "✅ DuckDB vs emulator parity: 1 gold tables, 10 rows, 40 cells compared, 0 different" in report
    assert "| dim_date | 10 | 10 | 0 |" in report
    assert "- Versions: `fakesnow==0.13.2`, `dbt-snowflake==1.10.1`" in report
    assert "Skipped: no SNOWFLAKE_ACCOUNT secret" in report
    assert "**⏭️ Live Snowflake (runs only when SNOWFLAKE_* secrets exist)**: skipped" in report
    assert "<details>" not in report
    assert "synthetic" in report


def test_report_on_failure_includes_log_tails(tmp_path):
    write(tmp_path / "emulated/dbt_sf_full.log", "\n".join(f"line {i}" for i in range(100)) + "\nERROR boom\n")
    report = ci_report.build_report(tmp_path, {"unit": "success", "emulated": "failure"})
    assert "❌ Snowflake emulator (fakesnow) vs DuckDB**: failure" in report
    assert "<details><summary>emulated/dbt_sf_full.log (last 60 lines)" in report
    assert "ERROR boom" in report and "line 10\n" not in report
    assert "Live Snowflake" in report and "unknown" in report


def test_main_writes_report_and_step_summary(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("JOB_RESULTS", json.dumps({"unit": "success"}))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    out = tmp_path / "out/report.md"
    assert ci_report.main(["--logs-dir", str(tmp_path / "none"), "--out", str(out)]) == 0
    assert out.read_text().startswith("### Warehouse portability")
    assert summary.read_text().startswith("### Warehouse portability")
