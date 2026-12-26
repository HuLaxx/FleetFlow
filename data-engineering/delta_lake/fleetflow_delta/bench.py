"""Benchmark: Kafka -> Delta bronze/silver micro-batches, gold refreshes, compaction.

All events are synthetic. The numbers describe single-node Spark ``local[2]`` with
Delta Lake on whatever machine runs this (in CI, a shared GitHub-hosted runner).
They are not a cluster or Databricks measurement.

    PYTHONPATH=data-engineering:data-engineering/delta_lake \
      python -m fleetflow_delta.bench --bootstrap 127.0.0.1:9092 --events 200000 --batch 5000
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

from fleetflow_delta.gold import refresh_gold
from fleetflow_delta.ingest import run_stream
from fleetflow_delta.lake import LakePaths, spark_session
from fleetflow_delta.maintenance import optimize_zorder
from fleetflow_delta.stats import summarise
from streaming.synthetic_gps import gps_event, publish


def run(bootstrap: str, topic: str, events: int, batch: int, late: int) -> dict:
    spark = spark_session("fleetflow-delta-bench", kafka=True)
    paths = LakePaths(tempfile.mkdtemp(prefix="fleetflow-delta-bench-"))
    # 0.0005 min apart keeps 200,000 events inside 100 minutes, within the lateness bound.
    produced = [gps_event(i, i * 0.0005, vehicles=50) for i in range(events)]
    t0 = time.perf_counter()
    publish(spark, bootstrap, topic, produced)
    produce_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    metrics = run_stream(spark, paths, bootstrap=bootstrap, topic=topic, max_offsets_per_trigger=batch)
    ingest_s = time.perf_counter() - t1
    silver_rows = spark.read.format("delta").load(paths.silver).count()

    full = refresh_gold(spark, paths)

    # A late wave: events 30-60 minutes behind the newest event, spread over all vehicles.
    newest = (events - 1) * 0.0005
    late_events = [gps_event(events + k, newest - 60 + k * (30 / late), vehicles=50) for k in range(late)]
    publish(spark, bootstrap, topic, late_events)
    t2 = time.perf_counter()
    late_metrics = run_stream(spark, paths, bootstrap=bootstrap, topic=topic, max_offsets_per_trigger=batch)
    late_ingest_s = time.perf_counter() - t2
    incremental = refresh_gold(spark, paths)
    optimize = optimize_zorder(spark, paths.silver)

    commit_ms = [m["commit_ms"] for m in metrics]
    last = metrics[-1] if metrics else {}
    return {
        "scope": "synthetic GPS events; single-node Spark local[2] + Delta Lake on "
                 f"{platform.system()} {platform.machine()}; local Kafka broker (3 partitions)",
        "events": events,
        "max_offsets_per_trigger": batch,
        "silver_rows": silver_rows,
        "produce_seconds": round(produce_s, 2),
        "ingest_seconds": round(ingest_s, 2),
        "ingest_events_per_second": round(events / ingest_s),
        "micro_batches": len(metrics),
        "batch_commit_ms": summarise(commit_ms),
        "batch_commit_ms_excluding_first": summarise(commit_ms[1:]),
        "merge_files_last_batch": {"before_skipping": last.get("merge_target_files_before_skipping"),
                                   "after_skipping": last.get("merge_target_files_after_skipping")},
        "gold_full_build": full,
        "late_wave": {
            "events": late,
            "ingest_seconds": round(late_ingest_s, 2),
            "batches": len(late_metrics),
            "gold_incremental": incremental,
        },
        "optimize_zorder": optimize,
    }


def markdown(report: dict) -> str:
    c = report["batch_commit_ms"]
    g, gi = report["gold_full_build"], report["late_wave"]["gold_incremental"]
    o = report["optimize_zorder"]
    return (
        "### Delta Lake medallion benchmark (synthetic)\n\n"
        f"{report['events']:,} events from Kafka → Delta bronze + quarantine + silver MERGE in "
        f"{report['micro_batches']} micro-batches of up to {report['max_offsets_per_trigger']:,}: "
        f"**{report['ingest_events_per_second']:,} events/s** "
        f"({report['ingest_seconds']} s, {report['silver_rows']:,} silver rows).\n\n"
        f"Per-batch commit (all three tables): p50 **{c['p50']} ms**, p95 **{c['p95']} ms**, "
        f"p99 **{c['p99']} ms** (n={c['n']}). Last batch's MERGE read "
        f"{report['merge_files_last_batch']['after_skipping']} of "
        f"{report['merge_files_last_batch']['before_skipping']} silver files after data skipping.\n\n"
        f"Gold full build: {g['keys_recomputed']:,} vehicle-hours in {g['seconds']} s. "
        f"Late wave of {report['late_wave']['events']:,} events: incremental gold recomputed "
        f"{gi['keys_recomputed']:,} vehicle-hours from {gi['cdf_rows']:,} change rows in {gi['seconds']} s.\n\n"
        f"OPTIMIZE ZORDER BY vehicle_id: {o['active_files_before']} → {o['active_files_after']} files "
        f"in {o['seconds']} s.\n\n_{report['scope']}._\n"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bootstrap", default=os.getenv("KAFKA_BOOTSTRAP", "127.0.0.1:9092"))
    parser.add_argument("--topic", default="fleetflow.delta.bench")
    parser.add_argument("--events", type=int, default=200_000)
    parser.add_argument("--batch", type=int, default=5_000)
    parser.add_argument("--late", type=int, default=5_000)
    parser.add_argument("--output", type=Path, default=Path("delta_bench.json"))
    args = parser.parse_args(argv)
    report = run(args.bootstrap, args.topic, args.events, args.batch, args.late)
    args.output.write_text(json.dumps(report, indent=2, default=str))
    text = markdown(report)
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text)
    ok = report["silver_rows"] == args.events and report["late_wave"]["gold_incremental"]["status"] == "refreshed"
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
