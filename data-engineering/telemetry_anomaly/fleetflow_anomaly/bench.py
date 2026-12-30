"""Throughput and micro-batch latency of the stateful detector against a real Kafka broker.

SYNTHETIC data; single-node Spark ``local[2]`` on a shared CI runner, so the
numbers describe this setup, not a cluster. Also re-checks exact parity with the
reference at this scale and times the single-threaded Python reference for scale.

    PYTHONPATH=data-engineering:data-engineering/telemetry_anomaly \\
      python -m fleetflow_anomaly.bench --bootstrap 127.0.0.1:9092 --events 200000 --output bench.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from . import stream
from .detectors import DetectorConfig
from .evaluate import score
from .reference import diff, run_reference
from .scenario import FileBackend, KafkaBackend, detection_delays
from .stats import percentiles
from .synthetic import generate


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backend", choices=["kafka", "file"], default="kafka")
    parser.add_argument("--bootstrap", default="127.0.0.1:9092")
    parser.add_argument("--topic", default="gps.anomaly.bench")
    parser.add_argument("--events", type=int, default=200_000)
    parser.add_argument("--vehicles", type=int, default=200)
    parser.add_argument("--max-offsets", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--output", type=Path, default=Path("anomaly_bench.json"))
    args = parser.parse_args(argv)

    minutes = args.events / args.vehicles / 2  # one fix every ~30 s
    t = time.perf_counter()
    ds = generate(vehicles=args.vehicles, minutes=minutes, seed=args.seed)
    generate_s = time.perf_counter() - t
    spark = stream.spark_session("fleetflow-anomaly-bench", kafka=args.backend == "kafka")
    spark.sparkContext.setLogLevel("ERROR")
    cfg = DetectorConfig()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        backend = (KafkaBackend(spark, args.bootstrap, args.topic, args.max_offsets) if args.backend == "kafka"
                   else FileBackend(spark, root, args.max_offsets))
        t = time.perf_counter()
        backend.publish(ds.records)
        produce_s = time.perf_counter() - t
        result = stream.run(backend.source(), root / "out", cfg)
        alerts = stream.read_alerts(spark, root / "out")
        log = backend.log()
    t = time.perf_counter()
    reference = run_reference(log, cfg)
    reference_s = time.perf_counter() - t

    busy = [b for b in result.batches if b["input_rows"]]
    records = sum(b["input_rows"] for b in result.batches)
    d = diff(reference.alerts, alerts)
    report = {
        "scope": "SYNTHETIC telemetry; single-node Spark local[2], RocksDB state store, on a GitHub Actions "
                 "runner; not cluster or production performance",
        "backend": args.backend,
        "records": len(log),
        "records_read_by_stream": records,
        "valid_fixes": reference.valid,
        "vehicles": args.vehicles,
        "max_offsets_per_trigger": args.max_offsets,
        "micro_batches_with_data": len(busy),
        "generate_s": round(generate_s, 2),
        "produce_s": round(produce_s, 2),
        "stream_wall_s": round(result.wall_s, 2),
        "records_per_s_end_to_end": round(records / result.wall_s) if result.wall_s else None,
        "micro_batch_ms": percentiles(b["trigger_ms"] for b in busy),
        "micro_batch_ms_each": [b["trigger_ms"] for b in busy],
        "records_per_batch": round(records / len(busy)) if busy else 0,
        "state_rows_peak": max((b["state_rows"] or 0 for b in result.batches), default=0),
        "state_memory_bytes_peak": max((b["state_memory_bytes"] or 0 for b in result.batches), default=0),
        "python_reference_records_per_s": round(len(log) / reference_s) if reference_s else None,
        "parity": {k: d[k] for k in ("expected", "actual", "equal")},
        "scores": {k: s.as_dict() for k, s in score(alerts, ds.labels).items()},
        "timeout_detection": detection_delays(alerts),
        "dataset": ds.counts,
    }
    args.output.write_text(json.dumps(report, indent=2))
    mb = report["micro_batch_ms"]
    kind = "Kafka" if args.backend == "kafka" else "file-source"
    text = (
        "### Telemetry anomaly benchmark (synthetic)\n\n"
        f"{records:,} {kind} records → stateful detection over {args.vehicles} vehicles in "
        f"{report['stream_wall_s']} s: **{report['records_per_s_end_to_end']:,} records/s** end to end; "
        f"micro-batch p50 {mb['p50']} / p95 {mb['p95']} / p99 {mb['p99']} ms "
        f"({len(busy)} batches of ~{report['records_per_batch']:,}). "
        f"Alerts equal the reference: {d['equal']} ({d['actual']}). {report['scope']}.\n"
    )
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0 if d["equal"] and records == len(log) else 1


if __name__ == "__main__":
    sys.exit(main())
