"""Render the Delta lakehouse CI results as a PR comment (Markdown on stdout).

    python render_pr_comment.py ARTIFACTS_DIR NEEDS_JSON RUN_URL SHA

ARTIFACTS_DIR holds the downloaded artifacts: ``delta-unit/`` (junit.xml,
coverage.json, ruff.txt, unit.log) and ``delta-kafka/`` (delta_scenario.json,
delta_bench.json, scenario.log, bench.log, kafka.log). Any file may be missing,
for example when a job failed early. A failed job's log tails are included, since
reviewers cannot always open the Actions logs.
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

MARKER = "<!-- fleetflow-delta-lakehouse -->"
TAIL_LINES = 60


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def junit_summary(path: Path) -> dict | None:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    total["passed"] = total["tests"] - total["failures"] - total["errors"] - total["skipped"]
    total["failed_names"] = [
        f"{case.get('classname', '')}.{case.get('name', '')}"
        for case in root.iter("testcase")
        if case.find("failure") is not None or case.find("error") is not None
    ]
    return total


def coverage_percent(path: Path) -> float | None:
    data = _read_json(path)
    try:
        return round(float(data["totals"]["percent_covered"]), 1)
    except (TypeError, KeyError, ValueError):
        return None


def tail(path: Path, lines: int = TAIL_LINES) -> str | None:
    try:
        text = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    return "\n".join(text[-lines:])


def _icon(result: str) -> str:
    return {"success": "✅", "failure": "❌", "cancelled": "⚪", "skipped": "⏭️"}.get(result, "❔")


def render(artifacts: Path, needs: dict, run_url: str, sha: str) -> str:
    unit_dir, kafka_dir = artifacts / "delta-unit", artifacts / "delta-kafka"
    out = [MARKER, "## Delta Lake medallion (Kafka → bronze/silver/gold)", ""]
    out.append(f"Commit `{sha[:7]}` · [workflow run]({run_url}) · all data synthetic")
    out.append("")
    out.append("| Job | Result |")
    out.append("| :-- | :-- |")
    for name, info in needs.items():
        result = (info or {}).get("result", "unknown")
        out.append(f"| `{name}` | {_icon(result)} {result} |")
    out.append("")

    junit = junit_summary(unit_dir / "junit.xml")
    if junit:
        cov = coverage_percent(unit_dir / "coverage.json")
        combined = coverage_percent(artifacts / "coverage-combined.json")
        out.append(
            f"**Tests:** {junit['passed']} passed, {junit['failures'] + junit['errors']} failed, "
            f"{junit['skipped']} skipped"
            + (f" · **coverage** of `fleetflow_delta`: {cov}% from the tests" if cov is not None else "")
            + (f", {combined}% with the Kafka scenario and benchmark" if combined is not None else ""))
        for name in junit["failed_names"][:15]:
            out.append(f"- ❌ `{name}`")
        out.append("")
    ruff = tail(unit_dir / "ruff.txt", 20)
    if ruff is not None:
        out.append(f"**ruff:** {'clean' if not ruff.strip() or 'All checks passed' in ruff else 'findings below'}")
        if ruff.strip() and "All checks passed" not in ruff:
            out += ["```", ruff, "```"]
        out.append("")

    scenario = _read_json(kafka_dir / "delta_scenario.json")
    if scenario:
        out.append(f"### Scenario against a real Kafka broker: "
                   f"{scenario['passed']} passed, {scenario['failed']} failed")
        out.append("")
        out.append("| Stage | Check | Detail |")
        out.append("| :-- | :-- | :-- |")
        for c in scenario["checks"]:
            detail = str(c.get("detail", "")).replace("|", "\\|")[:180]
            out.append(f"| {c['stage']} | {'✅' if c['ok'] else '❌'} {c['name']} | {detail} |")
        out.append("")

    bench = _read_json(kafka_dir / "delta_bench.json")
    if bench:
        c = bench["batch_commit_ms"]
        gi = bench["late_wave"]["gold_incremental"]
        out.append("### Benchmark (synthetic, shared CI runner; not cluster or Databricks performance)")
        out.append("")
        out.append("| Metric | Value |")
        out.append("| :-- | --: |")
        rows = [
            ("Events (Kafka → bronze + quarantine + silver MERGE)", f"{bench['events']:,}"),
            ("Ingest throughput", f"{bench['ingest_events_per_second']:,} events/s"),
            ("Micro-batches (max offsets per trigger)",
             f"{bench['micro_batches']} ({bench['max_offsets_per_trigger']:,})"),
            ("Batch commit p50 / p95 / p99", f"{c['p50']} / {c['p95']} / {c['p99']} ms"),
            ("Median ms per stage", ", ".join(f"{k} {v}" for k, v in (bench.get("stage_ms_p50") or {}).items())
             or "n/a"),
            *[(f"Same data, {r['max_offsets_per_trigger']:,} offsets per trigger",
               f"{r['records_per_second']:,} records/s, commit p50 {r['batch_commit_ms'].get('p50')} ms")
              for r in bench.get("batch_size_sweep", [])],
            ("Gold full build", f"{bench['gold_full_build']['keys_recomputed']:,} keys in "
                                f"{bench['gold_full_build']['seconds']} s"),
            ("Late wave → incremental gold", f"{gi['cdf_rows']:,} CDF rows, {gi['keys_recomputed']:,} keys "
                                             f"in {gi['seconds']} s"),
            ("OPTIMIZE ZORDER files", f"{bench['optimize_zorder']['active_files_before']} → "
                                      f"{bench['optimize_zorder']['active_files_after']}"),
        ]
        out += [f"| {k} | {v} |" for k, v in rows]
        out.append("")
        out.append(f"_{bench['scope']}_")
        out.append("")

    failed_jobs = [n for n, i in needs.items() if (i or {}).get("result") not in ("success", "skipped")]
    logs = {"unit": [unit_dir / "unit.log"],
            "kafka": [kafka_dir / "kafka.log", kafka_dir / "scenario.log", kafka_dir / "bench.log"]}
    for job in failed_jobs:
        for path in logs.get(job, []):
            text = tail(path)
            if text:
                out += [f"<details><summary>Last {TAIL_LINES} lines of <code>{path.name}</code> ({job})</summary>",
                        "", "```", text, "```", "</details>", ""]
    if failed_jobs and not any(tail(p) for j in failed_jobs for p in logs.get(j, [])):
        out.append("No log files were uploaded by the failed jobs; the failure happened before the tests ran.")
    return "\n".join(out).rstrip() + "\n"


def main(argv: list[str]) -> int:
    artifacts, needs, run_url, sha = argv
    sys.stdout.write(render(Path(artifacts), json.loads(needs), run_url, sha))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
