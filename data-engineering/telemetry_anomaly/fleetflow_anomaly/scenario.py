"""End-to-end scenario: real Kafka broker -> stateful Spark detection -> alerts, checked three ways.

1. Exactly once: a crash is injected after the sink wrote batch N but before Spark
   committed it; the restart must replay batch N onto the same rows.
2. Correctness: alerts must equal the single-pass reference over the log as Kafka
   actually stored it (read back with partition and offset), after both waves.
3. Quality: precision / recall / F1 against the injected labels must clear
   ``gate.json``; threshold sweeps show the trade-off.

All data is SYNTHETIC. ``--backend file`` runs the same steps on a file source
(no broker), which is how it is exercised on a machine without Kafka.

    PYTHONPATH=data-engineering:data-engineering/telemetry_anomaly \\
      python -m fleetflow_anomaly.scenario --bootstrap 127.0.0.1:9092 --root /tmp/anomaly --output scenario.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from . import stream
from .detectors import SIGNAL_LOST, DetectorConfig
from .evaluate import check_gate, load_gate, missed, score, sweep
from .reference import LogRecord, diff, file_log, run_reference
from .stats import percentiles
from .synthetic import generate

GATE = Path(__file__).resolve().parents[1] / "gate.json"


class KafkaBackend:
    def __init__(self, spark, bootstrap: str, topic: str, max_offsets: int):
        self.spark, self.bootstrap, self.topic, self.max_offsets = spark, bootstrap, topic, max_offsets

    def publish(self, records: list[dict]) -> None:
        rows = [(r.get("vehicle_id"), json.dumps(r)) for r in records]
        # One writer task keeps the publish order, so each vehicle's partition gets its fixes in order.
        (
            self.spark.createDataFrame(rows, "key string, value string").coalesce(1)
            .write.format("kafka")
            .option("kafka.bootstrap.servers", self.bootstrap)
            .option("topic", self.topic)
            .save()
        )

    def source(self):
        return stream.kafka_source(self.spark, self.bootstrap, self.topic, self.max_offsets)

    def log(self) -> list[LogRecord]:
        rows = (
            self.spark.read.format("kafka")
            .option("kafka.bootstrap.servers", self.bootstrap)
            .option("subscribe", self.topic)
            .option("startingOffsets", "earliest")
            .option("endingOffsets", "latest")
            .load()
            .selectExpr("CAST(value AS STRING) AS value", "partition", "offset")
            .collect()
        )
        return [LogRecord(r["partition"], r["offset"], r["value"]) for r in rows]


class FileBackend:
    def __init__(self, spark, root: Path, records_per_file: int):
        self.spark, self.dir, self.per_file = spark, root / "input", records_per_file
        self._log: list[LogRecord] = []

    def publish(self, records: list[dict]) -> None:
        start = {}
        for rec in self._log:
            start[rec.partition] = rec.offset + 1
        new = file_log(records, start=start)
        stream.write_log_files(new, self.dir, max(1, -(-len(new) // self.per_file)))
        self._log += new

    def source(self):
        return stream.file_source(self.spark, self.dir)

    def log(self) -> list[LogRecord]:
        return list(self._log)


def detection_delays(alerts) -> dict:
    delays = [(a.detected_at_ms - a.anchor_event_ms) / 1000 for a in alerts
              if a.anomaly_type == SIGNAL_LOST and a.detected_via == "timeout"]
    return {"n": len(delays), "seconds_after_last_fix": percentiles(delays)}


def run_scenario(backend, root: Path, cfg: DetectorConfig, vehicles: int, minutes: float, split: float,
                 seed: int, crash_after_batch: int, gate: dict) -> dict:
    ds = generate(vehicles=vehicles, minutes=minutes, seed=seed)
    wave1, wave2 = ds.split(split)
    out = root / "out"
    checks: dict[str, bool] = {}
    report: dict = {"dataset": {**ds.counts, "wave1_records": len(wave1), "wave2_records": len(wave2),
                                "minutes": minutes, "seed": seed}, "config": asdict(cfg)}

    backend.publish(wave1)
    t0 = time.perf_counter()
    crashed = stream.run(backend.source(), out, cfg, crash_after_batch=crash_after_batch)
    resumed = stream.run(backend.source(), out, cfg)
    report["wave1"] = {"crashed_batches": crashed.batches, "resumed_batches": resumed.batches,
                       "wall_s": round(time.perf_counter() - t0, 2)}
    checks[f"crash injected after the sink write of batch {crash_after_batch}"] = crashed.crashed
    checks["restart re-ran the uncommitted batch"] = bool(resumed.batches) and \
        resumed.batches[0]["batch_id"] == crash_after_batch
    log1 = backend.log()
    spark = backend.spark
    alerts1 = stream.read_alerts(spark, out)
    d1 = diff(run_reference(log1, cfg).alerts, alerts1)
    report["wave1"]["parity"] = {k: v for k, v in d1.items() if k in ("expected", "actual", "equal")}
    checks["wave 1: alerts == reference (after crash and replay)"] = d1["equal"]
    checks["wave 1: no alert id written twice"] = max(Counter(a.alert_id for a in alerts1).values(), default=1) == 1

    idle = stream.run(backend.source(), out, cfg)
    checks["idle re-run read 0 rows"] = sum(b["input_rows"] for b in idle.batches) == 0
    checks["idle re-run changed no alerts"] = diff(alerts1, stream.read_alerts(spark, out))["equal"]

    backend.publish(wave2)
    wave2_run = stream.run(backend.source(), out, cfg)
    report["wave2"] = {"batches": wave2_run.batches, "wall_s": round(wave2_run.wall_s, 2)}
    log = backend.log()
    reference = run_reference(log, cfg)
    alerts = stream.read_alerts(spark, out)
    d = diff(reference.alerts, alerts)
    report["parity"] = {k: v for k, v in d.items() if k in ("expected", "actual", "equal")}
    report["parity"]["missing_sample"], report["parity"]["extra_sample"] = d["missing"][:5], d["extra"][:5]
    checks["both waves: alerts == reference over the full log"] = d["equal"]
    checks["state carried across runs (wave 2 resumed from wave 1 state)"] = d["equal"] and bool(wave2_run.batches)

    report["log"] = {"records": len(log), "partitions": len({r.partition for r in log}),
                     "valid": reference.valid, "quarantined": reference.invalid, "late_or_duplicate": reference.late}
    checks["every injected invalid record quarantined"] = reference.invalid == ds.counts["invalid"]

    scores = score(alerts, ds.labels)
    report["scores"] = {k: s.as_dict() for k, s in scores.items()}
    report["missed"] = missed(alerts, ds.labels)
    failures = check_gate(scores, gate)
    report["gate"] = {"floors": {k: v for k, v in gate.items() if not k.startswith("_")}, "failures": failures}
    checks["quality gate (precision / recall floors)"] = not failures
    report["alerts_by"] = {
        "type": dict(Counter(a.anomaly_type for a in alerts)),
        "detected_via": dict(Counter(a.detected_via for a in alerts)),
    }
    report["timeout_detection"] = detection_delays(alerts)
    checks["signal_lost detected by the event-time timeout at least once"] = report["timeout_detection"]["n"] > 0
    report["sweeps"] = sweep(log, ds.labels, cfg)
    report["checks"] = checks
    report["passed"] = all(checks.values())
    return report


def markdown(report: dict) -> str:
    lines = ["### Telemetry anomaly scenario (synthetic data)", ""]
    for name, ok in report["checks"].items():
        lines.append(f"- {'✅' if ok else '❌'} {name}")
    lines += ["", "| type | TP | FP | FN | precision | recall | F1 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for s in report["scores"].values():
        lines.append(f"| {s['type']} | {s['tp']} | {s['fp']} | {s['fn']} | {s['precision']:.3f} | "
                     f"{s['recall']:.3f} | {s['f1']:.3f} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backend", choices=["kafka", "file"], default="kafka")
    parser.add_argument("--bootstrap", default="127.0.0.1:9092")
    parser.add_argument("--topic", default="gps.anomaly.scenario")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("anomaly_scenario.json"))
    parser.add_argument("--vehicles", type=int, default=60)
    parser.add_argument("--minutes", type=float, default=180)
    parser.add_argument("--split-minute", type=float, default=120)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--max-offsets", type=int, default=500, help="Kafka records per micro-batch")
    parser.add_argument("--crash-after-batch", type=int, default=3)
    parser.add_argument("--gate", type=Path, default=GATE)
    args = parser.parse_args(argv)

    spark = stream.spark_session("fleetflow-anomaly-scenario", kafka=args.backend == "kafka")
    spark.sparkContext.setLogLevel("ERROR")
    backend = (KafkaBackend(spark, args.bootstrap, args.topic, args.max_offsets) if args.backend == "kafka"
               else FileBackend(spark, args.root, args.max_offsets))
    report = run_scenario(backend, args.root, DetectorConfig(), args.vehicles, args.minutes, args.split_minute,
                          args.seed, args.crash_after_batch, load_gate(args.gate))
    report["backend"] = args.backend
    args.output.write_text(json.dumps(report, indent=2, default=str))
    text = markdown(report)
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
