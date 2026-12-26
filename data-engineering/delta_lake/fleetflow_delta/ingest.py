"""Kafka -> Delta bronze, quarantine and silver, exactly once per micro-batch.

Structured Streaming hands each micro-batch to ``BronzeSilverWriter`` through
``foreachBatch``. After a crash Spark re-runs the last batch with the same
``batch_id``, so every write in the batch is tagged with (app id, batch id) and Delta
skips a write it has already committed: the ``txnAppId``/``txnVersion`` writer options
for the appends, and the matching session confs for the MERGE (``lake.idempotent_writes``). The silver
write is a MERGE on ``event_id`` that only inserts, which also removes duplicates that
arrive in different batches, however far apart. Spark's own
``dropDuplicatesWithinWatermark`` only removes duplicates while they are still in
its state.

Late data: a new event older than (latest event time in silver - ALLOWED_LATENESS) is
quarantined as ``beyond_allowed_lateness``; a late copy of an event already in silver
is dropped as a duplicate. A late event inside that bound is merged
into silver, and the gold refresh recomputes its vehicle-hour (see ``gold.py``).

Writes happen in a fixed order: bronze (which does not depend on classification), then
quarantine, then silver. Silver is last because it moves the lateness watermark. If a
crash lands between two writes, the replay recomputes the remaining writes against
the same silver snapshot, so they classify events exactly as the first attempt did.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from delta.tables import DeltaTable
from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from fleetflow_delta.contract import ALLOWED_LATENESS, REASON_TOO_LATE
from fleetflow_delta.lake import LakePaths, ensure_tables, idempotent_writes, latest_version
from streaming.gps_structured_stream import TOPIC, parse

SILVER_COLUMNS = (
    "event_id", "event_time", "vehicle_id", "driver_id", "route_id", "latitude", "longitude",
    "speed_kmh", "heading", "accuracy_m", "is_moving", "kafka_partition", "kafka_offset",
    "ingest_batch_id",
)
WRITE_POINTS = ("after_bronze", "after_quarantine", "after_silver")
WRITE_TABLES = ("bronze", "quarantine", "silver")
_UNSET = object()


class InjectedCrash(RuntimeError):
    """Raised by ``FaultInjector`` to simulate a driver crash inside a micro-batch."""


@dataclass
class FaultInjector:
    """Crash once at ``point`` in batch ``batch_id``; a marker file makes it one-shot."""

    point: str
    batch_id: int
    marker: Path

    def __post_init__(self):
        if self.point not in WRITE_POINTS:
            raise ValueError(f"point must be one of {WRITE_POINTS}")

    def maybe_crash(self, point: str, batch_id: int) -> None:
        if point == self.point and batch_id == self.batch_id and not self.marker.exists():
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.write_text(json.dumps({"point": point, "batch_id": batch_id}))
            raise InjectedCrash(f"injected crash {point} in batch {batch_id}")


def stream_app_id(paths: LakePaths) -> str:
    """A stable id for this stream's Delta transactions, kept next to its checkpoint.

    Batch ids restart at 0 if the checkpoint is deleted, so the id must change with
    it. Otherwise Delta would skip the new stream's first batches as already written.
    Delete the checkpoint and this file together.
    """
    id_file = Path(paths.checkpoint + ".appid")
    if id_file.exists():
        return id_file.read_text().strip()
    id_file.parent.mkdir(parents=True, exist_ok=True)
    value = f"fleetflow-ingest-{uuid.uuid4()}"
    id_file.write_text(value)
    return value


@dataclass
class BronzeSilverWriter:
    """The ``foreachBatch`` function. Keeps per-batch metrics on the driver."""

    spark: SparkSession
    paths: LakePaths
    app_id: str
    fault: FaultInjector | None = None
    metrics: list[dict] = field(default_factory=list)
    _latest_us: object = field(default=None, init=False, repr=False)

    def __post_init__(self):
        self._latest_us = _UNSET

    def __call__(self, batch: DataFrame, batch_id: int) -> None:
        started = time.perf_counter()
        batch = batch.persist()
        try:
            input_rows = batch.count()
            if input_rows == 0:
                return
            self.metrics.append(self._process(batch, batch_id, input_rows, started))
        finally:
            batch.unpersist()

    def _latest_event_us(self, spark: SparkSession) -> int | None:
        """Latest event time in silver (epoch microseconds), read once, then kept here.

        After each silver MERGE the value becomes max(previous, batch max). That equals
        silver's max, because every row of the batch is now in silver, inserted or
        already there. A restarted stream builds a new writer and reads it again.
        """
        if self._latest_us is _UNSET:
            self._latest_us = (spark.read.format("delta").load(self.paths.silver)
                               .agg(F.expr("unix_micros(max(event_time))").alias("t")).first()["t"])
        return self._latest_us

    def _process(self, batch: DataFrame, batch_id: int, input_rows: int, started: float) -> dict:
        # The stream hands each batch over on a clone of the query's session. Run every
        # write on that session, so the transaction confs reach the MERGE as well.
        spark, paths = batch.sparkSession, self.paths
        stage: dict[str, float] = {}
        clock = time.perf_counter()

        def lap(name: str) -> None:
            nonlocal clock
            now = time.perf_counter()
            stage[name] = round((now - clock) * 1000, 1)
            clock = now

        before = {name: latest_version(spark, getattr(paths, name)) for name in WRITE_TABLES}
        lap("versions_before")

        bronze = batch.select(
            F.col("key").cast("string").alias("key"), F.col("value").cast("string").alias("value"),
            "topic", "partition", "offset", F.col("timestamp").alias("kafka_timestamp"),
            F.lit(batch_id).cast("bigint").alias("ingest_batch_id"),
        )
        _append_once(bronze, paths.bronze, f"{self.app_id}:bronze", batch_id)
        lap("bronze")
        self._fault("after_bronze", batch_id)

        latest_us = self._latest_event_us(spark)
        events = parse(batch).withColumn("ingest_batch_id", F.lit(batch_id).cast("bigint"))
        late_duplicates = 0
        if latest_us is not None:
            events, late_duplicates = _apply_lateness(spark, paths, events, latest_us)
        events = events.persist()
        try:
            counts = events.agg(
                F.count(F.when(F.col("rejection_reason").isNotNull(), 1)).alias("rejected"),
                F.count(F.when(F.col("rejection_reason").isNull(), 1)).alias("valid"),
            ).first()
            quarantined, valid = counts["rejected"], counts["valid"]
            lap("classify")

            rejected = events.where(F.col("rejection_reason").isNotNull()).select(
                "raw_json", "rejection_reason", "kafka_partition", "kafka_offset", "ingest_batch_id")
            _append_once(rejected, paths.quarantine, f"{self.app_id}:quarantine", batch_id)
            lap("quarantine")
            self._fault("after_quarantine", batch_id)

            first_seen = Window.partitionBy("event_id").orderBy("kafka_partition", "kafka_offset")
            accepted = events.where(F.col("rejection_reason").isNull()).select(
                "event_id", "event_time", "vehicle_id", "driver_id", "route_id",
                F.col("location.latitude").alias("latitude"),
                F.col("location.longitude").alias("longitude"),
                "speed_kmh", "heading", "accuracy_m", "is_moving",
                "kafka_partition", "kafka_offset", "ingest_batch_id")
            unique = (accepted.withColumn("_n", F.row_number().over(first_seen))
                      .where("_n = 1").drop("_n")
                      .withColumn("event_date", F.to_date("event_time"))).persist()
            try:
                span = unique.agg(F.count(F.lit(1)).alias("n"),
                                  F.expr("unix_micros(min(event_time))").alias("lo"),
                                  F.expr("unix_micros(max(event_time))").alias("hi")).first()
                with idempotent_writes(spark, f"{self.app_id}:silver", batch_id):
                    (DeltaTable.forPath(spark, paths.silver).alias("t")
                     .merge(unique.alias("s"), merge_condition(span["lo"], span["hi"]))
                     .whenNotMatchedInsert(values={c: f"s.{c}" for c in SILVER_COLUMNS})
                     .execute())
            finally:
                unique.unpersist()
            if span["hi"] is not None:
                self._latest_us = span["hi"] if latest_us is None else max(latest_us, span["hi"])
            lap("silver_merge")
            self._fault("after_silver", batch_id)
        finally:
            events.unpersist()

        after = {name: latest_version(spark, getattr(paths, name)) for name in WRITE_TABLES}
        merged = _merge_metrics(spark, paths.silver) if after["silver"] > before["silver"] else {}
        inserted = merged.get("inserted", 0)
        lap("versions_after")
        return {
            "batch_id": batch_id,
            "input_rows": input_rows,
            "quarantined": quarantined,
            "valid": valid,
            "duplicates_in_batch": valid - span["n"],
            "late_duplicates_dropped": late_duplicates,
            "inserted": inserted,
            "duplicates_of_existing": span["n"] - inserted if merged else None,
            "merge_execution_ms": merged.get("execution_ms"),
            "merge_scan_ms": merged.get("scan_ms"),
            "versions_before": before,
            "versions_after": after,
            "skipped_as_replay": [n for n in WRITE_TABLES if after[n] == before[n]],
            "stage_ms": stage,
            "commit_ms": round((time.perf_counter() - started) * 1000, 1),
        }

    def _fault(self, point: str, batch_id: int) -> None:
        if self.fault is not None:
            self.fault.maybe_crash(point, batch_id)


def _append_once(df: DataFrame, path: str, app_id: str, version: int) -> None:
    """Append ``df`` unless a commit for (app_id, version) is already in the table."""
    (df.write.format("delta").mode("append")
     .option("txnAppId", app_id).option("txnVersion", str(version)).save(path))


def _apply_lateness(spark: SparkSession, paths: LakePaths, events: DataFrame,
                    latest_us: int) -> tuple[DataFrame, int]:
    """Quarantine new events beyond the lateness bound; drop late copies of known events.

    A late event whose id is already in silver is a duplicate, not new late data, so it
    is dropped like any other duplicate instead of filling the quarantine.
    """
    lateness_us = int(ALLOWED_LATENESS.total_seconds() * 1_000_000)
    bound = F.expr(f"timestamp_micros({latest_us - lateness_us})")
    too_late = F.coalesce(F.col("rejection_reason").isNull() & (F.col("event_time") < bound), F.lit(False))
    if events.where(too_late).limit(1).count() == 0:
        return events, 0  # the usual case: no need to look anything up in silver
    events = events.withColumn("_too_late", too_late)
    candidates = (events.where("_too_late")
                  .select("event_id", F.to_date("event_time").alias("event_date")).distinct())
    known = (spark.read.format("delta").load(paths.silver).select("event_date", "event_id")
             .join(F.broadcast(candidates), ["event_date", "event_id"], "left_semi")
             .select("event_id").distinct().withColumn("_known", F.lit(True)))
    events = events.join(F.broadcast(known), "event_id", "left").withColumn(
        "_known", F.coalesce(F.col("_known"), F.lit(False)))
    late_duplicates = events.where(F.col("_too_late") & F.col("_known")).count()
    events = (
        events.where(~(F.col("_too_late") & F.col("_known")))
        .withColumn("rejection_reason",
                    F.when(F.col("_too_late"), F.lit(REASON_TOO_LATE)).otherwise(F.col("rejection_reason")))
        .drop("_too_late", "_known")
    )
    return events, late_duplicates


def merge_condition(lo_us: int | None, hi_us: int | None) -> str:
    """The silver MERGE condition, with target-only bounds on the batch's time span.

    A duplicate has the same ``event_time`` as the original, so a match can only be in
    the batch's [min, max] event-time range. The bounds are target-only predicates,
    which Delta can use to skip files by their min/max statistics. That benefit is
    not measured here, because OSS Delta does not record MERGE file-skipping counts in
    the commit history.
    """
    key = "t.event_date = s.event_date AND t.event_id = s.event_id"
    if lo_us is None or hi_us is None:
        return key
    return (f"{key} AND t.event_time >= timestamp_micros({int(lo_us)}) "
            f"AND t.event_time <= timestamp_micros({int(hi_us)}) "
            f"AND t.event_date >= to_date(timestamp_micros({int(lo_us)})) "
            f"AND t.event_date <= to_date(timestamp_micros({int(hi_us)}))")


def _merge_metrics(spark: SparkSession, path: str) -> dict:
    """Row and timing metrics Delta recorded for the latest commit (the silver MERGE)."""
    metrics = DeltaTable.forPath(spark, path).history(1).first()["operationMetrics"] or {}

    def as_int(name):
        return int(metrics[name]) if metrics.get(name) not in (None, "") else None

    return {"inserted": as_int("numTargetRowsInserted") or 0,
            "execution_ms": as_int("executionTimeMs"),
            "scan_ms": as_int("scanTimeMs")}


def run_stream(spark: SparkSession, paths: LakePaths, *, bootstrap: str, topic: str = TOPIC,
               max_offsets_per_trigger: int | None = None,
               fault: FaultInjector | None = None) -> list[dict]:
    """Process everything currently in ``topic`` (``availableNow``), then stop.

    Returns per-batch metrics. Calling it again resumes from the checkpoint, and a
    crash leaves the checkpoint ready for that resume.
    """
    ensure_tables(spark, paths)
    writer = BronzeSilverWriter(spark, paths, stream_app_id(paths), fault)
    reader = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", bootstrap)
        .option("subscribe", topic)
        .option("startingOffsets", "earliest")
        .option("failOnDataLoss", "true")
    )
    if max_offsets_per_trigger:
        reader = reader.option("maxOffsetsPerTrigger", str(max_offsets_per_trigger))
    query = (
        reader.load().writeStream.foreachBatch(writer)
        .option("checkpointLocation", paths.checkpoint)
        .trigger(availableNow=True)
        .start()
    )
    query.awaitTermination()
    return writer.metrics
