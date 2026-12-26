"""End-to-end scenario against a real Kafka broker. All data is synthetic.

    PYTHONPATH=data-engineering:data-engineering/delta_lake \
      python -m fleetflow_delta.scenario --bootstrap 127.0.0.1:9092 --root /tmp/lake

What it checks (each check is printed and written to ``--output``):

* Wave 1 has 3,000 valid events, 300 duplicates and 60 contract violations (all six
  reasons). The run crashes after the silver commit of batch 2. After the restart,
  batch 2 is replayed and every table is exactly once.
* An idle re-run reads nothing and changes no table version.
* Wave 2 has 500 new events, 60 late events inside the lateness bound, 25 events
  beyond it, and 50 replays of wave-1 events. It crashes after the quarantine commit
  of its first batch.
* The gold refresh reads only wave 2 from the change feed, recomputes exactly the
  vehicle-hours that wave 2 touched (including the late hour), and equals a full
  rebuild.
* OPTIMIZE ZORDER compacts silver without a data change, so the next gold refresh does
  no work. Time travel to the wave-1 version returns the wave-1 rows. VACUUM removes
  the compacted files.
* delta-rs re-reads every table and compares it with the oracle after each stage.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from fleetflow_delta.gold import refresh_gold
from fleetflow_delta.ingest import FaultInjector, run_stream
from fleetflow_delta.lake import LakePaths, ensure_tables, latest_version, spark_session
from fleetflow_delta.maintenance import count_as_of, history, optimize_zorder, vacuum
from fleetflow_delta.oracle import expected_outputs, hour_start
from fleetflow_delta.verify import check_lake, gold_mismatches, read_gold
from fleetflow_delta.waves import wave_one, wave_two
from streaming.synthetic_gps import publish

TABLES = ("bronze", "quarantine", "silver", "gold", "state")


class Recorder:
    def __init__(self):
        self.checks: list[dict] = []

    def check(self, stage: str, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"stage": stage, "name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {stage}: {name} {('- ' + detail) if detail else ''}", flush=True)
        return ok

    def extend(self, stage: str, checks: list[dict]) -> None:
        for c in checks:
            self.check(stage, c["name"], c["ok"], c["detail"])


def versions(spark, paths: LakePaths) -> dict:
    return {t: latest_version(spark, getattr(paths, t)) for t in TABLES}


WRITE_ORDER = ("bronze", "quarantine", "silver")


def crash_then_resume(spark, paths, rec: Recorder, stage: str, *, bootstrap: str, topic: str,
                      point: str, batch_id: int, marker: Path, max_offsets: int) -> tuple[list, dict]:
    fault = FaultInjector(point, batch_id, marker)
    crashed = None
    try:
        run_stream(spark, paths, bootstrap=bootstrap, topic=topic,
                   max_offsets_per_trigger=max_offsets, fault=fault)
    except Exception as exc:  # StreamingQueryException wraps the injected crash
        crashed = exc
    rec.check(stage, f"the stream crashed as injected ({point}, batch {batch_id})",
              crashed is not None and marker.exists(),
              f"{type(crashed).__name__}; fault marker written" if crashed else "no crash")
    at_crash = versions(spark, paths)
    metrics = run_stream(spark, paths, bootstrap=bootstrap, topic=topic, max_offsets_per_trigger=max_offsets)
    replay = next((m for m in metrics if m["batch_id"] == batch_id), None)
    done = list(WRITE_ORDER[: WRITE_ORDER.index(point.removeprefix("after_")) + 1])
    rec.check(stage, f"the replay of batch {batch_id} skipped the writes committed before the crash",
              replay is not None and all(t in replay["skipped_as_replay"] for t in done),
              f"committed before crash: {done}; skipped on replay: {replay and replay['skipped_as_replay']}")
    pending = [t for t in WRITE_ORDER if t not in done]
    rec.check(stage, "and committed the writes the crash interrupted",
              replay is not None and not any(t in replay["skipped_as_replay"] for t in pending),
              f"interrupted: {pending or 'none'}; versions at crash {at_crash}")
    return metrics, at_crash


def run(bootstrap: str, root: Path, topic: str, max_offsets: int) -> dict:
    spark = spark_session("fleetflow-delta-scenario", kafka=True)
    paths = LakePaths(str(root))
    ensure_tables(spark, paths)
    rec = Recorder()
    w1, w2 = wave_one(), wave_two()
    report: dict = {"scope": "synthetic GPS events; single-node Spark local[2] with Delta Lake; "
                             "local Kafka broker", "topic": topic, "max_offsets_per_trigger": max_offsets}

    # Wave 1, with a crash after batch 2's silver commit.
    publish(spark, bootstrap, topic, w1)
    m1, _ = crash_then_resume(spark, paths, rec, "wave 1", bootstrap=bootstrap, topic=topic,
                              point="after_silver", batch_id=2, marker=root / "_faults" / "w1", max_offsets=max_offsets)
    g1 = refresh_gold(spark, paths)
    exp1 = expected_outputs([w1])
    rec.check("wave 1", "first gold refresh is a full build", g1.get("mode") == "full", json.dumps(g1))
    rec.extend("wave 1 (delta-rs)", check_lake(root, exp1))
    silver_v1 = latest_version(spark, paths.silver)

    # Idle re-run.
    before = versions(spark, paths)
    idle = run_stream(spark, paths, bootstrap=bootstrap, topic=topic, max_offsets_per_trigger=max_offsets)
    g_idle = refresh_gold(spark, paths)
    rec.check("idle", "a re-run with no new data processes no batch", idle == [], f"{len(idle)} batches")
    rec.check("idle", "and leaves every table version unchanged", versions(spark, paths) == before,
              json.dumps(before))
    rec.check("idle", "gold refresh reports up to date", g_idle["status"] == "up_to_date", g_idle["status"])

    # Wave 2: late, too-late and replayed events, with a crash after the quarantine commit.
    publish(spark, bootstrap, topic, w2)
    first_w2 = max(m["batch_id"] for m in m1) + 1
    m2, _ = crash_then_resume(spark, paths, rec, "wave 2", bootstrap=bootstrap, topic=topic,
                              point="after_quarantine", batch_id=first_w2, marker=root / "_faults" / "w2",
                              max_offsets=max_offsets)
    g2 = refresh_gold(spark, paths)
    exp2 = expected_outputs([w1, w2])
    new_ids = exp2.silver_ids - exp1.silver_ids
    touched = {(exp2.silver[i]["vehicle_id"], hour_start(exp2.silver[i]["event_time"])) for i in new_ids}
    wave1_max = max(r["event_time"] for r in exp1.silver.values())
    late_hours = {(exp2.silver[i]["vehicle_id"], hour_start(exp2.silver[i]["event_time"]))
                  for i in new_ids if exp2.silver[i]["event_time"] < wave1_max}
    rec.check("wave 2", "gold refresh is incremental and reads only wave 2's changes",
              g2.get("mode") == "incremental" and g2["cdf_rows"] == len(new_ids),
              f"{g2.get('mode')}, {g2.get('cdf_rows')} CDF rows, {len(new_ids)} newly accepted events")
    rec.check("wave 2", "it recomputes exactly the vehicle-hours wave 2 touched",
              g2["keys_recomputed"] == len(touched),
              f"{g2['keys_recomputed']} keys, expected {len(touched)} "
              f"({len(late_hours)} existing hours corrected by late data)")
    rec.extend("wave 2 (delta-rs)", check_lake(root, exp2))

    full_path = str(root / "gold_full_rebuild")
    refresh_gold(spark, paths, gold_path=full_path, full=True)
    diff = gold_mismatches(read_gold(paths.gold), read_gold(full_path))
    rec.check("wave 2", "incremental gold equals a full rebuild from silver", not diff,
              "; ".join(diff) or "0 rows differ")

    # Maintenance and time travel.
    rows_before = spark.read.format("delta").load(paths.silver).count()
    opt = optimize_zorder(spark, paths.silver)
    g_opt = refresh_gold(spark, paths)
    rec.check("maintenance", "OPTIMIZE ZORDER BY vehicle_id compacted silver",
              opt["active_files_after"] < opt["active_files_before"],
              f"{opt['active_files_before']} -> {opt['active_files_after']} active files")
    rec.check("maintenance", "with no data change: same row count",
              spark.read.format("delta").load(paths.silver).count() == rows_before, f"{rows_before:,} rows")
    rec.check("maintenance", "and the next gold refresh reads no change rows",
              g_opt["status"] == "no_data_change" and g_opt["cdf_rows"] == 0, g_opt["status"])
    as_of = count_as_of(spark, paths.silver, silver_v1)
    rec.check("maintenance", f"time travel to silver v{silver_v1} returns the wave-1 rows",
              as_of == len(exp1.silver), f"{as_of:,} rows, expected {len(exp1.silver):,}")
    vac = vacuum(spark, paths.silver, retention_hours=0)
    rec.check("maintenance", "VACUUM deleted the files compaction replaced",
              vac["data_files_after"] < vac["data_files_before"],
              f"{vac['data_files_before']} -> {vac['data_files_after']} data files")
    rec.extend("after maintenance (delta-rs)", check_lake(root, exp2))

    report.update({
        "checks": rec.checks,
        "passed": sum(c["ok"] for c in rec.checks),
        "failed": sum(not c["ok"] for c in rec.checks),
        "waves": {
            "wave_1": {"records": len(w1), "accepted": len(exp1.silver), "batches": len(m1),
                       "quarantine": dict(exp1.quarantine_reasons)},
            "wave_2": {"records": len(w2), "accepted": len(new_ids), "batches": len(m2),
                       "late_hours_corrected": len(late_hours),
                       "quarantine_total": dict(exp2.quarantine_reasons)},
        },
        "gold_refreshes": {"wave_1": g1, "wave_2": g2, "after_optimize": g_opt},
        "optimize": opt,
        "vacuum": vac,
        "batches": m1 + m2,
        "silver_history": [{"version": h["version"], "operation": h["operation"]}
                           for h in history(spark, paths.silver)],
    })
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bootstrap", default=os.getenv("KAFKA_BOOTSTRAP", "127.0.0.1:9092"))
    parser.add_argument("--topic", default="fleetflow.delta.scenario")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--max-offsets-per-trigger", type=int, default=500)
    parser.add_argument("--output", type=Path, default=Path("delta_scenario.json"))
    args = parser.parse_args(argv)
    root = args.root or Path(tempfile.mkdtemp(prefix="fleetflow-delta-"))
    if root.exists() and any(root.iterdir()):
        shutil.rmtree(root)
    report = run(args.bootstrap, root, args.topic, args.max_offsets_per_trigger)
    args.output.write_text(json.dumps(report, indent=2, default=str))
    print(f"{report['passed']} passed, {report['failed']} failed")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
