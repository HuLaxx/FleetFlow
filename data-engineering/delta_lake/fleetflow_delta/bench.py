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
from fleetflow_delta.stats import stage_p50, summarise
from streaming.synthetic_gps import gps_event, publish


def ingest_run(spark, bootstrap: str, topic: str, batch: int) -> dict:
    """Ingest everything in ``topic`` into a fresh lake with ``batch`` offsets per trigger."""
    paths = LakePaths(tempfile.mkdtemp(prefix=f"fleetflow-delta-sweep-{batch}-"))
    t = time.perf_counter()
    metrics = run_stream(spark, paths, bootstrap=bootstrap, topic=topic, max_offsets_per_trigger=batch)
    seconds = time.perf_counter() - t
    rows = sum(m["input_rows"] for m in metrics)
    return {"max_offsets_per_trigger": batch, "records": rows, "micro_batches": len(metrics),
            "seconds": round(seconds, 2), "records_per_second": round(rows / seconds),
            "batch_commit_ms": summarise([m["commit_ms"] for m in metrics])}


def run(bootstrap: str, topic: str, events: int, batch: int, late: int, sweep: list[int]) -> dict:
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
    # Same topic (main + late events) into fresh lakes: how batch size trades latency for throughput.
    sweeps = [ingest_run(spark, bootstrap, topic, size) for size in sweep]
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
        "stage_ms_p50": stage_p50(metrics),
        "merge_ms_p50": summarise([m["merge_execution_ms"] for m in metrics if m["merge_execution_ms"]]).get("p50"),
        "gold_full_build": full,
        "late_wave": {
            "events": late,
            "ingest_seconds": round(late_ingest_s, 2),
            "batches": len(late_metrics),
            "gold_incremental": incremental,
        },
        "optimize_zorder": optimize,
        "batch_size_sweep": sweeps,
    }


def markdown(report: dict) -> str:
    c = report["batch_commit_ms"]
    g, gi = report["gold_full_build"], report["late_wave"]["gold_incremental"]
    o = report["optimize_zorder"]
    stages = ", ".join(f"{k} {v}" for k, v in report["stage_ms_p50"].items())
    sweep = "".join(
        f"With {r['max_offsets_per_trigger']:,} offsets per trigger: {r['records_per_second']:,} records/s, "
        f"commit p50 {r['batch_commit_ms'].get('p50')} ms ({r['micro_batches']} batches).\n\n"
        for r in report["batch_size_sweep"])
    return (
        "### Delta Lake medallion benchmark (synthetic)\n\n"
        f"{report['events']:,} events from Kafka → Delta bronze + quarantine + silver MERGE in "
        f"{report['micro_batches']} micro-batches of up to {report['max_offsets_per_trigger']:,}: "
        f"**{report['ingest_events_per_second']:,} events/s** "
        f"({report['ingest_seconds']} s, {report['silver_rows']:,} silver rows).\n\n"
        f"Per-batch commit (all three tables): p50 **{c['p50']} ms**, p95 **{c['p95']} ms**, "
        f"p99 **{c['p99']} ms** (n={c['n']}). Median time per stage (ms): {stages}.\n\n"
        f"{sweep}"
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
    parser.add_argument("--sweep", type=int, nargs="*", default=[20_000],
                        help="extra batch sizes to measure on fresh lakes (ingest only)")
    parser.add_argument("--output", type=Path, default=Path("delta_bench.json"))
    args = parser.parse_args(argv)
    report = run(args.bootstrap, args.topic, args.events, args.batch, args.late, args.sweep)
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
