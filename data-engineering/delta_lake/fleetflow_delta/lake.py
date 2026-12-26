"""Spark session and Delta table definitions for the medallion lake.

Layout under one root (a local path in CI; a Unity Catalog Volume or
``abfss://`` path on Databricks):

    bronze/                 raw Kafka records, append-only, one commit per micro-batch
    quarantine/             contract violations and events beyond allowed lateness
    silver/                 one row per accepted GPS event (MERGE on event_id), CDF on
    gold/vehicle_hourly/    vehicle-hour aggregates, refreshed from silver's change feed
    _state/pipeline/        last silver version each downstream consumer processed
    _checkpoints/ingest/    the Structured Streaming checkpoint

Silver is partitioned by a generated ``event_date`` column, so filters on
``event_time`` prune partitions without callers knowing the layout. CHECK
constraints reject impossible rows even when a writer bypasses the stream code.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from delta import configure_spark_with_delta_pip
from delta.tables import DeltaTable
from pyspark.sql import SparkSession

SPARK_KAFKA_PACKAGE = "org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.3"
TXN_APP_ID = "spark.databricks.delta.write.txnAppId"
TXN_VERSION = "spark.databricks.delta.write.txnVersion"

SILVER_CONSTRAINTS = {
    "valid_latitude": "latitude BETWEEN -90 AND 90",
    "valid_longitude": "longitude BETWEEN -180 AND 180",
    "non_negative_speed": "speed_kmh IS NULL OR speed_kmh >= 0",
}


@dataclass(frozen=True)
class LakePaths:
    root: str

    def _p(self, *parts: str) -> str:
        return str(Path(self.root).joinpath(*parts)) if "://" not in self.root else "/".join(
            [self.root.rstrip("/"), *parts])

    @property
    def bronze(self) -> str:
        return self._p("bronze")

    @property
    def quarantine(self) -> str:
        return self._p("quarantine")

    @property
    def silver(self) -> str:
        return self._p("silver")

    @property
    def gold(self) -> str:
        return self._p("gold", "vehicle_hourly")

    @property
    def state(self) -> str:
        return self._p("_state", "pipeline")

    @property
    def checkpoint(self) -> str:
        return self._p("_checkpoints", "ingest")


def spark_session(app: str = "fleetflow-delta", master: str = "local[2]", *,
                  kafka: bool = False) -> SparkSession:
    """A local Spark session with Delta Lake; on Databricks, the existing session."""
    active = SparkSession.getActiveSession()
    if active is not None:
        return active
    builder = (
        SparkSession.builder.appName(app).master(master)
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.ui.enabled", "false")
        .config("spark.databricks.delta.snapshotPartitions", "2")
    )
    extra = [SPARK_KAFKA_PACKAGE] if kafka else []
    return configure_spark_with_delta_pip(builder, extra_packages=extra).getOrCreate()


@contextmanager
def idempotent_writes(spark: SparkSession, app_id: str, version: int):
    """Make every Delta write in the block idempotent for (app_id, version).

    Delta records the pair in the commit. A later commit with the same app id and a
    version <= the recorded one is skipped, so replaying a micro-batch after a crash
    cannot write it twice. Applies to MERGE as well as appends.
    """
    spark.conf.set(TXN_APP_ID, app_id)
    spark.conf.set(TXN_VERSION, str(version))
    try:
        yield
    finally:
        spark.conf.unset(TXN_APP_ID)
        spark.conf.unset(TXN_VERSION)


def latest_version(spark: SparkSession, path: str) -> int:
    """The table's latest commit version.

    On a local path this reads the ``_delta_log`` listing: commits are files named
    ``%020d.json``, written by atomic rename, and log cleanup never removes the newest.
    Reading the listing avoids a Spark job per call. Other paths use ``DESCRIBE HISTORY``.
    """
    local = path.removeprefix("file:") if path.startswith("file:") or "://" not in path else None
    if local is not None:
        log = Path(local) / "_delta_log"
        commits = [int(p.name[:20]) for p in log.glob("*.json") if p.name[:20].isdigit()] if log.is_dir() else []
        if commits:
            return max(commits)
    return history_version(spark, path)


def history_version(spark: SparkSession, path: str) -> int:
    return DeltaTable.forPath(spark, path).history(1).first()["version"]


def _add_constraints(spark: SparkSession, path: str, constraints: dict[str, str]) -> None:
    existing = DeltaTable.forPath(spark, path).detail().first()["properties"] or {}
    for name, expression in constraints.items():
        if f"delta.constraints.{name}" not in existing:
            spark.sql(f"ALTER TABLE delta.`{path}` ADD CONSTRAINT {name} CHECK ({expression})")


def ensure_tables(spark: SparkSession, paths: LakePaths) -> None:
    """Create every table if it is missing. Safe to call on every run."""
    (
        DeltaTable.createIfNotExists(spark).location(paths.bronze)
        .addColumn("key", "STRING").addColumn("value", "STRING")
        .addColumn("topic", "STRING").addColumn("partition", "INT").addColumn("offset", "BIGINT")
        .addColumn("kafka_timestamp", "TIMESTAMP").addColumn("ingest_batch_id", "BIGINT")
        .comment("Raw Kafka records, exactly once per offset").execute()
    )
    (
        DeltaTable.createIfNotExists(spark).location(paths.quarantine)
        .addColumn("raw_json", "STRING").addColumn("rejection_reason", "STRING", nullable=False)
        .addColumn("kafka_partition", "INT").addColumn("kafka_offset", "BIGINT")
        .addColumn("ingest_batch_id", "BIGINT")
        .comment("Contract violations and events beyond allowed lateness").execute()
    )
    (
        DeltaTable.createIfNotExists(spark).location(paths.silver)
        .addColumn("event_id", "STRING", nullable=False)
        .addColumn("event_time", "TIMESTAMP", nullable=False)
        .addColumn("vehicle_id", "STRING", nullable=False)
        .addColumn("driver_id", "STRING").addColumn("route_id", "STRING")
        .addColumn("latitude", "DOUBLE", nullable=False).addColumn("longitude", "DOUBLE", nullable=False)
        .addColumn("speed_kmh", "DOUBLE").addColumn("heading", "DOUBLE")
        .addColumn("accuracy_m", "DOUBLE").addColumn("is_moving", "BOOLEAN")
        .addColumn("kafka_partition", "INT").addColumn("kafka_offset", "BIGINT")
        .addColumn("ingest_batch_id", "BIGINT")
        .addColumn("event_date", "DATE", generatedAlwaysAs="CAST(event_time AS DATE)")
        .partitionedBy("event_date")
        .property("delta.enableChangeDataFeed", "true")
        .comment("One row per accepted GPS v1 event").execute()
    )
    _add_constraints(spark, paths.silver, SILVER_CONSTRAINTS)
    (
        DeltaTable.createIfNotExists(spark).location(paths.gold)
        .addColumn("vehicle_id", "STRING", nullable=False)
        .addColumn("hour_start", "TIMESTAMP", nullable=False)
        .addColumn("event_date", "DATE")
        .addColumn("pings", "BIGINT").addColumn("avg_speed_kmh", "DOUBLE")
        .addColumn("max_speed_kmh", "DOUBLE").addColumn("moving_pings", "BIGINT")
        .addColumn("first_ping_at", "TIMESTAMP").addColumn("last_ping_at", "TIMESTAMP")
        .addColumn("last_latitude", "DOUBLE").addColumn("last_longitude", "DOUBLE")
        .partitionedBy("event_date")
        .comment("Vehicle-hour aggregates over silver").execute()
    )
    (
        DeltaTable.createIfNotExists(spark).location(paths.state)
        .addColumn("consumer", "STRING", nullable=False)
        .addColumn("source_version", "BIGINT", nullable=False)
        .addColumn("updated_at", "TIMESTAMP").execute()
    )
