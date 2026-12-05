"""Build the PR comment for the warehouse portability workflow.

Each CI job uploads its logs to ``<logs_dir>/<job>/``; this script reads them, plus the
job results passed as ``JOB_RESULTS`` (``{"unit": "success", ...}``), and writes one
Markdown report. When a job did not succeed, the tail of each of its logs is included,
because the Actions logs themselves are not readable from where the PR is reviewed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

ICON = {"success": "✅", "failure": "❌", "cancelled": "⚪", "skipped": "⏭️"}
TAIL_LINES = 60


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def _json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def pytest_summary(text: str) -> str | None:
    found = re.findall(r"=+ (\d+ (?:passed|failed|error)[^=]*?) =+", text)
    return found[-1].strip() if found else None


def coverage_total(text: str) -> str | None:
    m = re.search(r"^TOTAL\s+.*?(\d+(?:\.\d+)?%)\s*$", text, re.MULTILINE)
    return m.group(1) if m else None


def dbt_summary(text: str) -> str | None:
    # dbt 1.9 adds NO-OP=, dbt 1.10 adds REUSED=; accept any extra counters before TOTAL.
    found = re.findall(r"Done\. PASS=\d+ WARN=\d+ ERROR=\d+ SKIP=\d+(?: [A-Z][A-Z-]*=\d+)* TOTAL=\d+", text)
    return found[-1] if found else None


def tails(job_dir: Path) -> list[str]:
    out: list[str] = []
    for log in sorted(job_dir.glob("*.log")):
        lines = _read(log).splitlines()[-TAIL_LINES:]
        out += [
            "",
            f"<details><summary>{job_dir.name}/{log.name} (last {len(lines)} lines)</summary>",
            "",
            "```",
            *lines,
            "```",
            "</details>",
        ]
    return out


def unit_section(d: Path) -> list[str]:
    out = []
    t = _read(d / "pytest.log")
    out.append(f"- Tests: {pytest_summary(t) or 'did not run'}; coverage {coverage_total(t) or 'n/a'}")
    lint = _json(d / "lint_source.json")
    if lint:
        out.append(
            f"- Source portability lint: {lint['source_files_scanned']} SQL files, "
            f"{lint['source_findings']} findings"
        )
    ruff = _read(d / "ruff.log").strip().splitlines()
    if ruff:
        out.append(f"- ruff / black: {ruff[-1]}")
    return out


def warehouse_section(d: Path, label: str) -> list[str]:
    out = []
    timing = _json(d / "timing.json") or {}
    dataset = _json(d / "dataset.json")
    if dataset:
        out.append(
            f"- Synthetic dataset: {dataset.get('days')} days x {dataset.get('orders_per_day')} orders/day, "
            f"{dataset.get('silver_fact_rows', '?')} silver delivery rows"
        )
    duck = dbt_summary(_read(d / "dbt_duckdb.log"))
    if duck:
        out.append(f"- dbt build on DuckDB: `{duck}`" + _secs(timing, "dbt_duckdb_seconds"))
    load = _json(d / "load.json")
    if load:
        out.append(
            f"- Silver loaded into {label} SILVER schema: {load['rows_total']:,} rows in {load['seconds']} s "
            f"(read-back counts match: {load['all_counts_match']})"
        )
    for name, title in (("dbt_sf_full.log", "full build"), ("dbt_sf_incremental.log", "incremental re-run")):
        s = dbt_summary(_read(d / name))
        if s:
            out.append(f"- dbt-snowflake on {label}, {title}: `{s}`" + _secs(timing, name[:-4] + "_seconds"))
    comp = _json(d / "lint_compiled.json")
    if comp and "compiled_files_parsed" in comp:
        out.append(
            f"- Compiled SQL parsed by sqlglot as {comp['dialect']}: {comp['compiled_files_parsed']} files, "
            f"{comp['compiled_findings']} findings"
        )
    parity = _json(d / "parity.json")
    if parity:
        icon = "✅" if parity["all_equal"] else "❌"
        out.append(
            f"- {icon} DuckDB vs {label} parity: {parity['tables_compared']} gold tables, "
            f"{parity['rows_compared']:,} rows, {parity['cells_compared']:,} cells compared, "
            f"{parity['cells_different']} different"
        )
        out += ["", "| Table | DuckDB rows | Snowflake rows | Cells different |", "| --- | ---: | ---: | ---: |"]
        for t in parity["tables"]:
            out.append(f"| {t['table']} | {t['left_rows']:,} | {t['right_rows']:,} | {t['cells_different']} |")
    versions = [ln.strip() for ln in _read(d / "versions.txt").splitlines() if "==" in ln]
    if versions:
        out.append("- Versions: " + ", ".join(f"`{v}`" for v in versions))
    status = _read(d / "status.txt").strip()
    if status:
        out.append(f"- {status}")
    return out


def _secs(timing: dict, key: str) -> str:
    return f" ({timing[key]} s)" if key in timing else ""


SECTIONS = {
    "unit": ("Unit tests and source lint", unit_section),
    "emulated": ("Snowflake emulator (fakesnow) vs DuckDB", lambda d: warehouse_section(d, "emulator")),
    "live": ("Live Snowflake (runs only when SNOWFLAKE_* secrets exist)", lambda d: warehouse_section(d, "Snowflake")),
}


def build_report(logs_dir: Path, results: dict[str, str]) -> str:
    out = ["### Warehouse portability (DuckDB ⇄ Snowflake)", ""]
    for job, (title, fn) in SECTIONS.items():
        result = results.get(job, "unknown")
        job_dir = logs_dir / job
        shown = result
        if result == "success" and _read(job_dir / "status.txt").startswith("Skipped"):
            shown = "skipped"  # the job ran but had nothing to do (e.g. no credentials)
        out.append(f"**{ICON.get(shown, '❔')} {title}**: {shown}")
        if job_dir.is_dir():
            out += fn(job_dir)
            if result not in ("success", "skipped"):
                out += tails(job_dir)
        out.append("")
    out.append(
        "_All data is synthetic. The emulator runs Snowflake-dialect SQL on DuckDB through fakesnow; "
        "it proves the dbt-snowflake adapter path and SQL dialect, not Snowflake's own engine._"
    )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--logs-dir", type=Path, default=Path("ci-logs"))
    p.add_argument("--out", type=Path, default=Path("ci-logs/report.md"))
    a = p.parse_args(argv)
    results = json.loads(os.environ.get("JOB_RESULTS", "{}"))
    report = build_report(a.logs_dir, results)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(report, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
