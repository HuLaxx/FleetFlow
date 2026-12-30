"""Build the PR comment for .github/workflows/telemetry-anomaly.yml.

Usage: python render_pr_comment.py ARTIFACT_DIR NEEDS_JSON RUN_URL SHA > comment.md

Every job uploads its JSON results and logs; failed jobs get the tail of their
logs here, so a failure can be read without the Actions log viewer.
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - parsing our own CI output
from pathlib import Path

MARKER = "<!-- fleetflow-telemetry-anomaly -->"
TAIL = 80


def load(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def tail(path: Path, n: int = TAIL) -> str | None:
    if not path.exists():
        return None
    return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])


def junit(path: Path) -> str | None:
    if not path.exists():
        return None
    root = ET.parse(path).getroot()  # noqa: S314
    suites = [root] if root.tag == "testsuite" else list(root)
    t = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    passed = t["tests"] - t["failures"] - t["errors"] - t["skipped"]
    return f"{passed} passed, {t['failures']} failed, {t['errors']} errors, {t['skipped']} skipped"


def pct(cov) -> str | None:
    try:
        return f"{cov['totals']['percent_covered']:.1f}%"
    except (TypeError, KeyError):
        return None


def score_table(scores: dict) -> list[str]:
    rows = ["| type | TP | FP | FN | precision | recall | F1 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for s in scores.values():
        rows.append(f"| {s['type']} | {s['tp']} | {s['fp']} | {s['fn']} | {s['precision']:.3f} | "
                    f"{s['recall']:.3f} | {s['f1']:.3f} |")
    return rows


def bench_line(b: dict, label: str) -> str:
    mb = b["micro_batch_ms"]
    batches = f"{b['micro_batches_with_data']} × ~{b['records_per_batch']:,}"
    return (f"| {label} | {b['records_read_by_stream']:,} | {batches} | "
            f"**{b['records_per_s_end_to_end']:,}** | {mb['p50']} / {mb['p95']} / {mb['p99']} | "
            f"{b['state_rows_peak']} | {'yes' if b['parity']['equal'] else '**NO**'} |")


def main() -> int:
    art, needs, run_url, sha = Path(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], sys.argv[4]
    ok = all(v.get("result") == "success" for v in needs.values())
    out = [MARKER, "## FleetFlow telemetry anomaly detection " + ("✅ passed" if ok else "❌ failed"), "",
           f"Commit `{sha[:7]}` · [workflow run]({run_url}) · all data is **synthetic** (injected, labelled "
           "anomalies); single-node Spark on a GitHub runner.", "",
           "| Job | Result |", "| --- | --- |"]
    out += [f"| `{job}` | {info.get('result')} |" for job, info in needs.items()]

    unit = art / "anomaly-unit"
    tests = junit(unit / "junit.xml")
    cov_unit = pct(load(unit / "coverage.json"))
    cov_all = pct(load(art / "coverage-combined.json"))
    if tests:
        line = f"**Tests:** {tests}"
        if cov_unit:
            line += f" · line+branch coverage {cov_unit} from the tests"
        if cov_all:
            line += f", **{cov_all}** with the Kafka scenario and benchmark"
        out += ["", line]
    ruff = tail(unit / "ruff.txt", 5)
    if ruff is not None:
        out += ["", f"**ruff:** {'clean' if 'All checks passed' in ruff else 'findings, see below'}"]

    kafka = art / "anomaly-kafka"
    scen = load(kafka / "anomaly_scenario.json")
    if scen:
        out += ["", "### Real Kafka broker scenario", ""]
        out += [f"- {'✅' if v else '❌'} {k}" for k, v in scen["checks"].items()]
        lg, p = scen["log"], scen["parity"]
        out += ["", f"{lg['records']:,} records over {lg['partitions']} partitions: {lg['valid']:,} valid, "
                f"{lg['quarantined']} quarantined, {lg['late_or_duplicate']} late or duplicate (skipped). "
                f"Alerts: {p['actual']} from Spark vs {p['expected']} from the reference; "
                "detected via " + ", ".join(f"{k} {v}" for k, v in scen["alerts_by"]["detected_via"].items())
                + ".", ""]
        out += score_table(scen["scores"])
        td = scen["timeout_detection"]
        if td["n"]:
            s = td["seconds_after_last_fix"]
            out += ["", f"`signal_lost` raised by the event-time timeout {td['n']} times, while the vehicle was "
                    f"still silent: p50 {s['p50']} s / p95 {s['p95']} s after its last fix (rule: 300 s; "
                    "plus the 2 min watermark and the batch interval)."]
        if scen["gate"]["failures"]:
            out += ["", "**Gate failures:** " + "; ".join(scen["gate"]["failures"])]

    benches = [(load(kafka / "anomaly_bench.json"), "throughput"), (load(kafka / "anomaly_bench_small.json"),
                                                                    "latency")]
    benches = [(b, lbl) for b, lbl in benches if b]
    if benches:
        out += ["", "### Benchmark (Kafka → stateful detection → idempotent sink)", "",
                "| run | records | batches | records/s | micro-batch p50 / p95 / p99 ms | state rows | parity |",
                "|---|---:|---|---:|---|---:|---|"]
        out += [bench_line(b, lbl) for b, lbl in benches]
        b = benches[0][0]
        out += ["", f"Single-threaded Python reference over the same log: {b['python_reference_records_per_s']:,} "
                f"records/s (no Kafka, no state store, no checkpoint). {b['scope']}."]

    failed = [job for job, info in needs.items() if info.get("result") != "success"]
    logs = {"anomaly-unit": ["unit.log", "ruff.txt"], "anomaly-kafka": ["scenario.log", "bench.log", "kafka.log"]}
    for job in failed:
        art_name = "anomaly-unit" if job == "unit" else "anomaly-kafka"
        for name in logs.get(art_name, []):
            text = tail(art / art_name / name)
            if text:
                out += ["", f"<details open><summary>{job}: last {TAIL} lines of <code>{name}</code></summary>",
                        "", "```text", text, "```", "</details>"]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
