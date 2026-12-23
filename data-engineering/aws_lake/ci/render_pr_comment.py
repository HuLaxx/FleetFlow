"""Render the AWS lake emulator workflow results as a PR comment (markdown on stdout).

Usage: python render_pr_comment.py ARTIFACT_DIR NEEDS_JSON RUN_URL SHA
On a failed job, the tail of every log that job saved is included, because
Actions logs are not readable from where the PR is reviewed.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - parsing our own CI output
from pathlib import Path

TAIL_LINES = 60


def _json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _junit(path: Path) -> str:
    try:
        root = ET.parse(path).getroot()  # noqa: S314
    except (OSError, ET.ParseError):
        return "no JUnit report"
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    tests, failures = int(suite.get("tests", 0)), int(suite.get("failures", 0))
    errors, skipped = int(suite.get("errors", 0)), int(suite.get("skipped", 0))
    passed = tests - failures - errors - skipped
    return f"{passed} passed, {failures + errors} failed, {skipped} skipped ({float(suite.get('time', 0)):.1f}s)"


def _checks_table(report: dict | None, title: str) -> list[str]:
    if not report:
        return [f"**{title}:** no report produced", ""]
    verdict = "all passed" if report.get("passed") else "FAILED"
    rows = [f"**{title}:** {verdict}", "", "| Check | Result | Detail |", "|---|---|---|"]
    for c in report.get("checks", []):
        detail = str(c["detail"]).replace("|", "\\|")[:160]
        rows.append(f"| {c['name']} | {'pass' if c['passed'] else '**FAIL**'} | {detail} |")
    return rows + [""]


def _tails(job_dir: Path) -> list[str]:
    out = []
    for log in sorted(job_dir.glob("logs/*.log")):
        lines = log.read_text(errors="replace").splitlines()[-TAIL_LINES:]
        summary = f"<details><summary>{log.name} (last {len(lines)} lines)</summary>"
        out += [summary, "", "```", *lines, "```", "</details>", ""]
    return out or ["_no logs were saved_", ""]


def render(artifacts: Path, needs: dict, run_url: str, sha: str) -> str:
    lines = [
        "<!-- fleetflow-aws-lake-emulator -->",
        "## AWS lake on an emulator: Terraform apply, Kinesis -> S3 -> Glue",
        "",
        f"Commit `{sha[:7]}` · [workflow run]({run_url}) · all data **synthetic**; AWS APIs served by a local "
        "**moto server**, not AWS (no account, no cost).",
        "",
        "| Job | Result |",
        "|---|---|",
    ]
    lines += [f"| {job} | {info.get('result')} |" for job, info in needs.items()]
    lines.append("")

    unit = artifacts / "unit"
    cov = _json(unit / "coverage.json")
    coverage = f"{cov['totals']['percent_covered']:.1f}% line+branch" if cov else "n/a"
    lines += [f"**Unit tests (moto in-process):** {_junit(unit / 'junit.xml')}; coverage {coverage}", ""]

    e2e = artifacts / "e2e"
    versions = (e2e / "versions.txt").read_text().strip() if (e2e / "versions.txt").exists() else "n/a"
    plan = (e2e / "plan-exitcode.txt").read_text().strip() if (e2e / "plan-exitcode.txt").exists() else "n/a"
    meanings = {"0": "no changes: applied state converged", "2": "drift: plan wants changes"}
    meaning = meanings.get(plan, "error or not run")
    lines += [f"**Versions:** {versions}", "", f"**Terraform re-plan after apply:** exit {plan} ({meaning})", ""]
    first_file = e2e / "first-replan-exitcode.txt"
    first = first_file.read_text().strip() if first_file.exists() else ""
    drift = _json(e2e / "first-replan-drift.json")
    if first == "2" and drift is not None:
        lines += [
            f"The first re-plan wanted {len(drift)} change(s); they were applied once more before the final re-plan:",
            "",
        ]
        lines += [f"- `{d['address']}` {'/'.join(d['actions'])}: {', '.join(d['attributes'])}" for d in drift]
        lines.append("")
    lines += _checks_table(_json(e2e / "infra.json"), "Applied infrastructure read back with boto3")
    adjustments = e2e / "emulator-adjustments.txt"
    if adjustments.exists():
        lines += [f"**Emulator adjustment:** {adjustments.read_text().strip()}", ""]
    lines += _checks_table(_json(e2e / "scenario.json"), "End-to-end scenario")

    bench = _json(e2e / "bench.json")
    if bench:
        lat, lag = bench["batch_commit_latency_ms"], bench["arrival_to_commit_ms"]
        lines += [
            f"**Benchmark** ({bench['events']:,} synthetic events, {bench['shards']} shards, batch size "
            f"{bench['batch_size']}, one worker thread per shard, GitHub-hosted runner, moto server). Emulator-bound "
            "numbers, not AWS performance:",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Producer (PutRecords) | {bench['produce_records_per_second']:,.0f} records/s |",
            "| Consumer (read, validate, S3 write, checkpoint) | "
            f"{bench['consume_records_per_second']:,.0f} records/s |",
            f"| Batch commit latency p50 / p95 / p99 | {lat['p50']} / {lat['p95']} / {lat['p99']} ms "
            f"({lat['count']} batches) |",
            f"| Arrival to commit p50 / p95 (includes backlog) | {lag['p50']} / {lag['p95']} ms |",
            "",
        ]

    for job, info in needs.items():
        if info.get("result") not in ("success", "skipped"):
            lines += [f"### Log tails: {job}", ""] + _tails(artifacts / job)
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    artifact_dir, needs_json, run_url, sha = sys.argv[1:5]
    sys.stdout.write(render(Path(artifact_dir), json.loads(needs_json), run_url, sha))
