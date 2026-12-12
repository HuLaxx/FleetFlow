"""Build the PR comment for .github/workflows/mlops-forecast.yml.

Usage: python render_pr_comment.py ARTIFACT_DIR NEEDS_JSON RUN_URL SHA > comment.md
Failed jobs get the tail of their logs, so the result is readable without
access to the Actions log viewer.
"""

import json
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - parsing our own CI output
from pathlib import Path

TAIL = 80
STAGES = [
    ("1-train-v1-gbm", "1. Train gbm on weeks 1-8 (first champion)"),
    ("2-train-v2-mean", "2. Deliberately bad challenger (training-mean model)"),
    ("3-monitor-normal-week", "3. Monitor champion v1 on a normal week"),
    ("4-monitor-shifted-week", "4. Monitor champion v1 after the demand regime shift"),
    ("5-retrain-v3-gbm", "5. Retrain gbm on the 14 post-shift days"),
    ("6-monitor-after-retrain", "6. Monitor champion v3"),
]


def tail(path, n=TAIL):
    return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])


def junit_summary(path):
    if not path.exists():
        return None
    root = ET.parse(path).getroot()  # noqa: S314
    suites = [root] if root.tag == "testsuite" else list(root)
    t = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    passed = t["tests"] - t["failures"] - t["errors"] - t["skipped"]
    return f"{passed} passed, {t['failures']} failed, {t['errors']} errors, {t['skipped']} skipped"


def coverage_total(path):
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith("TOTAL"):
                return line.split()[-1]
    return None


def main():
    art, needs, run_url, sha = Path(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], sys.argv[4]
    ok = all(v.get("result") == "success" for v in needs.values())
    out = [
        "## FleetFlow forecast MLOps CI " + ("✅ passed" if ok else "❌ failed"),
        "",
        f"Commit `{sha[:7]}` · [workflow run]({run_url}) · all data in these checks is **synthetic**.",
        "",
        "| Job | Result |",
        "| --- | --- |",
    ]
    out += [f"| `{job}` | {info.get('result')} |" for job, info in needs.items()]

    unit = art / "unit"
    tests, cov = junit_summary(unit / "junit.xml"), coverage_total(unit / "coverage.txt")
    if tests:
        out += ["", f"**Unit tests:** {tests}" + (f" · line+branch coverage **{cov}**" if cov else "")]
    versions = unit / "versions.txt"
    if versions.exists():
        out += ["", f"**Resolved versions:** `{' '.join(versions.read_text().split())}`"]

    e2e = art / "e2e" / "out"
    audit = e2e / "registry-audit.md"
    if audit.exists():
        out += ["", "### MLflow registry after the scenario", "", audit.read_text()]
    for stage, title in STAGES:
        md = e2e / stage / "summary.md"
        if md.exists():
            out += ["", f"<details><summary>{title}</summary>", "", md.read_text(), "</details>"]
    for name in ("prom-a-rejected-and-healthy", "prom-b-shift", "prom-c-retrained"):
        rep = e2e / f"{name}.json"
        if rep.exists():
            data = json.loads(rep.read_text())
            verdict = "met" if data["ok"] else "UNMET: " + "; ".join(data["failures"])
            alerts = data["alerts"] or ["(no active alerts)"]
            out += ["", f"**Live Prometheus, {name[5:]}:** {verdict}", "```", *alerts, "```"]

    for job, info in needs.items():
        if info.get("result") == "success":
            continue
        logs_dir = art / job / "logs"
        logs = sorted(logs_dir.glob("*.log")) if logs_dir.exists() else []
        out += ["", f"### `{job}` logs (last {TAIL} lines per step)"]
        if not logs:
            out += ["", "_No logs were uploaded (the job failed before writing any)._"]
        for log in logs:
            out += ["", f"<details open><summary>{log.name}</summary>", "", "```", tail(log), "```", "</details>"]
    print("\n".join(out))


if __name__ == "__main__":
    main()
