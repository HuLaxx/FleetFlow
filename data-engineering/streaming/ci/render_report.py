"""Render the Stream to lakehouse CI results as Markdown for the PR comment and step summary.

On failure the tail of every log is included, because Actions logs are not
readable from where the PR is reviewed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _last(pattern: str, path: Path) -> str | None:
    if not path.exists():
        return None
    found = re.findall(pattern, ANSI.sub("", path.read_text(errors="replace")))
    return found[-1] if found else None


def render(lake: Path, logs: Path) -> str:
    status = os.environ.get("JOB_STATUS", "unknown")
    commit = os.environ.get("COMMIT", "")[:7]
    run_url = os.environ.get("RUN_URL", "")
    icon = "passed" if status == "success" else "FAILED"
    out = [f"## Stream to lakehouse: {icon}",
           f"Commit `{commit}` · [workflow run]({run_url}) · all data synthetic", ""]

    tests = _last(r"=+ (.*?(?:passed|failed|error).*?) =+", logs / "pytest.log")
    cov = _last(r"streaming/stream_to_lakehouse\.py\s+\d+\s+\d+\s+(\d+%)", logs / "pytest.log")
    out.append(f"**Streaming tests:** {tests or 'did not run'}"
               + (f" · `stream_to_lakehouse.py` coverage {cov}" if cov else ""))

    manifest = _json(lake / "gps_plan" / "manifest.json")
    if manifest:
        w2 = manifest["wave2"]
        out.append(f"**Plan:** {manifest['attempts_in_bronze']:,} bronze delivery attempts; wave 1 publishes "
                   f"{manifest['wave1']['published']:,} events, wave 2 {w2['published']:,} "
                   f"({w2['late_accepted']} late-but-in-watermark, {w2['too_late_dropped']} too late, "
                   f"{w2['replays']} replays).")

    out += ["", "| Wave | Published | Silver rows (total) | Quarantine (total) | Gold pings | Expected | "
                "Late kept | Too-late in gold | Oracle mismatches | Stream s | dbt |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |"]
    for n in (1, 2, 3):
        s, v = _json(lake / f"stream_wave{n}.json"), _json(lake / f"verify_stage{n}.json")
        dbt = _last(r"Done\. (PASS=\d+ WARN=\d+ ERROR=\d+ SKIP=\d+).*?(TOTAL=\d+)", logs / f"wave{n}_dbt.log")
        dbt = " ".join(dbt) if dbt else None
        if not s and not v:
            out.append(f"| {n} | did not run | | | | | | | | | |")
            continue
        out.append(
            f"| {n} | {s.get('published', '')} | {s.get('silver_rows_total', '')} | "
            f"{s.get('quarantine_rows_total', '')} | {v.get('gold_pings', '')} | {v.get('expected_pings', '')} | "
            f"{v.get('late_accepted_in_gold', '')} | {v.get('too_late_in_gold', '')} | "
            f"{v.get('oracle_mismatches', '')} | {s.get('stream_seconds', '')} | {dbt or 'see log'} |")

    v2 = _json(lake / "verify_stage2.json")
    if v2:
        st = v2.get("telematics_status", {})
        out += ["", f"**Telematics (after wave 2):** {v2['delivery_attempts']:,} attempts: "
                    f"{st.get('confirmed_stop', 0):,} confirmed stop, {st.get('gps_no_stop', 0):,} GPS without a stop, "
                    f"{st.get('no_gps', 0):,} no GPS; GPS-confirmed rate {v2['gps_confirmed_rate']:.1%}. "
                    f"{v2['vehicle_days']} vehicle-days, max GPS km difference from the oracle "
                    f"{v2['max_km_error']} km."]
    t1, t2 = _json(logs / "wave1_timing.json"), _json(logs / "wave2_timing.json")
    if t1 or t2:
        out.append(f"**Timings (GitHub-hosted runner, Spark local[2], DuckDB):** dbt full build "
                   f"{t1.get('wave1_dbt_seconds', '?')} s; wave 2 incremental dbt build "
                   f"{t2.get('wave2_dbt_seconds', '?')} s; wave 2 publish -> stream -> gold "
                   f"{t2.get('wave2_publish_to_gold_seconds', '?')} s (includes Spark JVM start-up).")
    fresh = _last(r"(PASS|WARN|ERROR STALE|ERROR) freshness of silver\.gps_events", logs / "freshness.log")
    out.append(f"**Source freshness `silver.gps_events`:** {fresh or 'did not run'}")
    failures = [f for n in (1, 2, 3) for f in _json(lake / f"verify_stage{n}.json").get("failures", [])]
    if failures:
        out += ["", "**Oracle failures:**"] + [f"- {f}" for f in failures]

    if status != "success":
        for f in sorted(logs.glob("*.log")):
            out += ["", f"<details><summary>{f.name} (last 60 lines)</summary>", "", "```",
                    "\n".join(f.read_text(errors="replace").splitlines()[-60:]), "```", "</details>"]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lake", type=Path, default=Path("data/lakehouse"))
    parser.add_argument("--logs", type=Path, default=Path("ci-logs"))
    parser.add_argument("--out", type=Path, default=Path("ci-logs/report.md"))
    args = parser.parse_args(argv)
    args.logs.mkdir(parents=True, exist_ok=True)
    text = render(args.lake, args.logs)
    args.out.write_text(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
