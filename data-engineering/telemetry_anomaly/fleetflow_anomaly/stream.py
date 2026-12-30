"""Stateful Spark Structured Streaming anomaly detection on the GPS stream.

    Kafka gps.location ──parse() (shared GPS v1 contract)──► valid fixes
        └─ withWatermark(event_time, 2 min)
           └─ groupBy(vehicle_id).applyInPandasWithState(detectors, EventTimeTimeout)
              │   state per vehicle (RocksDB state store): last fix, EWMA, flags
              │   timeout at last_seen + 5 min ──► signal_lost while still silent
              └─ foreachBatch ──► alerts/batch_id=N (overwrite: idempotent replay)

Exactly-once output: the sink overwrites the directory of the batch it is given.
After a crash, Spark re-runs the uncommitted batch from the same offsets and the
same state-store version, so the replay rewrites identical rows instead of
appending duplicates. ``sink_mode="append"`` exists only so a test can show the
duplicates that a naive sink produces in the same situation.

The detector functions are the ones in ``detectors.py``; ``reference.py`` runs
them in one pass over the same log, and the tests require identical alerts.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.streaming.state import GroupState, GroupStateTimeout
from pyspark.sql.types import (
    DoubleType,
    IntegerType,
    LongType,
    StringType,
    StructField,
    StructType,
)
from streaming.gps_structured_stream import SPARK_KAFKA_PACKAGE, parse

from .detectors import Alert, DetectorConfig, Event, VehicleState, on_timeout, process_event, timeout_at

WATERMARK = "2 minutes"
ROCKSDB = "org.apache.spark.sql.execution.streaming.state.RocksDBStateStoreProvider"

ALERT_SCHEMA = StructType([
    StructField("alert_id", StringType()),
    StructField("vehicle_id", StringType()),
    StructField("anomaly_type", StringType()),
    StructField("anchor_event_id", StringType()),
    StructField("anchor_event_ms", LongType()),
    StructField("observed_value", DoubleType()),
    StructField("threshold", DoubleType()),
    StructField("score", DoubleType()),
    StructField("detected_via", StringType()),
    StructField("detected_at_ms", LongType()),
])
ALERT_COLUMNS = [f.name for f in ALERT_SCHEMA.fields]

STATE_SCHEMA = StructType([
    StructField("seen_ms", LongType()),
    StructField("seen_event_id", StringType()),
    StructField("anchor_ms", LongType()),
    StructField("anchor_lat", DoubleType()),
    StructField("anchor_lon", DoubleType()),
    StructField("anchor_acc", DoubleType()),
    StructField("ewma_mean", DoubleType()),
    StructField("ewma_var", DoubleType()),
    StructField("n", LongType()),
    StructField("rejects", IntegerType()),
    StructField("lost_alerted_for", LongType()),
    StructField("late", LongType()),
    StructField("processed", LongType()),
    StructField("alerts", LongType()),
])

LOG_SCHEMA = "value string, partition int, offset long"


def spark_session(app: str = "fleetflow-telemetry-anomaly", master: str = "local[2]", *,
                  kafka: bool = False, rocksdb: bool = True) -> SparkSession:
    # Python workers must run the driver's interpreter (pandas UDFs refuse a version mismatch).
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    # ...and must import this package and `streaming` (the GPS contract) the way the driver does.
    roots = [str(Path(__file__).resolve().parents[i]) for i in (1, 2)]
    current = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    os.environ["PYTHONPATH"] = os.pathsep.join(roots + [p for p in current if p not in roots])
    builder = SparkSession.builder.appName(app).master(master)
    if kafka:
        builder = builder.config("spark.jars.packages", SPARK_KAFKA_PACKAGE)
    if rocksdb:
        builder = builder.config("spark.sql.streaming.stateStore.providerClass", ROCKSDB)
    return (
        builder.config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.streaming.noDataMicroBatches.enabled", "true")
        .getOrCreate()
    )


def _alert_frame(alerts: list[Alert]) -> pd.DataFrame:
    return pd.DataFrame(
        [{c: getattr(a, c) for c in ALERT_COLUMNS} for a in alerts], columns=ALERT_COLUMNS
    ).astype({"anchor_event_ms": "int64", "detected_at_ms": "int64",
              "observed_value": "float64", "threshold": "float64", "score": "float64"})


def make_detector(cfg: DetectorConfig):
    """The function Spark calls once per vehicle per micro-batch (and on timeout)."""

    def detect(key: tuple, batches: Iterator[pd.DataFrame], state: GroupState) -> Iterator[pd.DataFrame]:
        vehicle_id = key[0]
        st = VehicleState.from_tuple(state.get) if state.exists else VehicleState()
        if state.hasTimedOut:
            alerts = on_timeout(st, vehicle_id, cfg, state.getCurrentWatermarkMs())
        else:
            frames = [b for b in batches if len(b)]
            alerts = []
            if frames:
                pdf = pd.concat(frames).sort_values(["kafka_partition", "kafka_offset"], kind="stable")
                for row in pdf.itertuples(index=False):
                    alerts += process_event(st, Event(
                        row.event_id, vehicle_id, int(row.event_ms), float(row.latitude), float(row.longitude),
                        None if pd.isna(row.speed_kmh) else float(row.speed_kmh),
                        None if pd.isna(row.accuracy_m) else float(row.accuracy_m),
                    ), cfg)
        state.update(st.to_tuple())
        due = timeout_at(st, cfg)
        if due is not None:
            watermark = state.getCurrentWatermarkMs()
            state.setTimeoutTimestamp(max(due, watermark + 1) if watermark and watermark > 0 else due)
        if alerts:
            yield _alert_frame(alerts)

    return detect


def detect(events: DataFrame, cfg: DetectorConfig, watermark: str = WATERMARK) -> DataFrame:
    """Parsed GPS events (``parse()`` output) -> alerts. Invalid events never reach the detectors."""
    fixes = events.where(F.col("rejection_reason").isNull()).select(
        "vehicle_id", "event_id", "event_time",
        F.expr("unix_millis(event_time)").alias("event_ms"),
        F.col("location.latitude").alias("latitude"),
        F.col("location.longitude").alias("longitude"),
        "speed_kmh", "accuracy_m", "kafka_partition", "kafka_offset",
    )
    return (
        fixes.withWatermark("event_time", watermark)
        .groupBy("vehicle_id")
        .applyInPandasWithState(
            make_detector(cfg), ALERT_SCHEMA, STATE_SCHEMA, "append", GroupStateTimeout.EventTimeTimeout
        )
    )


def kafka_source(spark: SparkSession, bootstrap: str, topic: str, max_offsets: int | None = None) -> DataFrame:
    reader = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", bootstrap)
        .option("subscribe", topic)
        .option("startingOffsets", "earliest")
        .option("failOnDataLoss", "true")
    )
    if max_offsets:
        reader = reader.option("maxOffsetsPerTrigger", str(max_offsets))
    return reader.load()


def file_source(spark: SparkSession, path: Path, max_files: int = 1) -> DataFrame:
    """Kafka-shaped JSON lines (value, partition, offset): lets tests control micro-batches without a broker."""
    return spark.readStream.schema(LOG_SCHEMA).option("maxFilesPerTrigger", str(max_files)).json(str(path))


class InjectedCrash(RuntimeError):
    pass


@dataclass
class RunResult:
    batches: list[dict] = field(default_factory=list)
    crashed: bool = False
    wall_s: float = 0.0


def run(source: DataFrame, out_dir: Path, cfg: DetectorConfig | None = None, *,
        crash_after_batch: int | None = None, sink_mode: str = "overwrite",
        watermark: str = WATERMARK) -> RunResult:
    """Process everything available, then stop. Safe to call again: it resumes from the checkpoint."""
    cfg = cfg or DetectorConfig()
    out_dir = Path(out_dir)
    alerts_dir = out_dir / "alerts"
    crash_marker = out_dir / "_crash_injected"

    def sink(batch: DataFrame, batch_id: int) -> None:
        if sink_mode == "overwrite":
            batch.write.mode("overwrite").parquet(str(alerts_dir / f"batch_id={batch_id}"))
        else:  # naive sink, kept only to demonstrate what replay does to it
            batch.write.mode("append").parquet(str(alerts_dir / "batch_id=0"))
        if crash_after_batch is not None and batch_id == crash_after_batch and not crash_marker.exists():
            crash_marker.write_text(str(batch_id))
            raise InjectedCrash(f"injected crash after writing batch {batch_id}, before its commit")

    alerts = detect(parse(source), cfg, watermark)
    query = (
        alerts.writeStream.foreachBatch(sink)
        .option("checkpointLocation", str(out_dir / "_checkpoint"))
        .outputMode("append")
        .trigger(availableNow=True)
        .start()
    )
    result = RunResult()
    t0 = time.perf_counter()
    try:
        query.awaitTermination()
    except Exception as exc:  # StreamingQueryException wraps the injected crash
        if "injected crash" not in str(exc):
            raise
        result.crashed = True
    result.wall_s = time.perf_counter() - t0
    for p in query.recentProgress:
        state_ops = p.get("stateOperators") or [{}]
        result.batches.append({
            "batch_id": p.get("batchId"),
            "input_rows": p.get("numInputRows", 0),
            "trigger_ms": (p.get("durationMs") or {}).get("triggerExecution"),
            "state_rows": state_ops[0].get("numRowsTotal"),
            "state_memory_bytes": state_ops[0].get("memoryUsedBytes"),
            "watermark": (p.get("eventTime") or {}).get("watermark"),
        })
    return result


def read_alerts(spark: SparkSession, out_dir: Path) -> list[Alert]:
    path = Path(out_dir) / "alerts"
    if not path.exists() or not any(path.rglob("*.parquet")):
        return []
    rows = spark.read.schema(ALERT_SCHEMA).parquet(str(path)).collect()
    return [Alert(**{c: r[c] for c in ALERT_COLUMNS}) for r in rows]


def write_log_files(records, directory: Path, files: int, start_mtime: float | None = None) -> None:
    """Split a log (``reference.LogRecord``s) into ``files`` JSON-lines files with increasing mtimes."""
    directory.mkdir(parents=True, exist_ok=True)
    records = list(records)
    existing = len(list(directory.glob("part-*.json")))
    size = max(1, -(-len(records) // files))
    mtime = start_mtime or time.time() - 10_000
    for k in range(0, len(records), size):
        path = directory / f"part-{existing + k // size:05d}.json"
        with path.open("w", encoding="utf-8") as handle:
            for rec in records[k:k + size]:
                handle.write(json.dumps({"value": rec.value, "partition": rec.partition, "offset": rec.offset}))
                handle.write("\n")
        os.utime(path, (mtime + existing + k // size, mtime + existing + k // size))
