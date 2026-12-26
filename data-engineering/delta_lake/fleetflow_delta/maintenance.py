"""Table maintenance: compaction with Z-ordering, vacuum, time travel and history.

Streaming micro-batches leave many small files. ``OPTIMIZE ... ZORDER BY
(vehicle_id)`` compacts them and co-locates each vehicle's rows, so per-vehicle reads
skip most files. ``VACUUM`` then deletes files no version newer than the retention
window still needs. After a vacuum, time travel to older versions stops working.
"""
from __future__ import annotations

import time
from pathlib import Path

from delta.tables import DeltaTable
from pyspark.sql import SparkSession


def data_files(path: str) -> int:
    """Parquet data files physically present under a local table path."""
    return sum(1 for p in Path(path).rglob("*.parquet") if "_delta_log" not in p.parts)


def active_files(spark: SparkSession, path: str) -> int:
    return DeltaTable.forPath(spark, path).detail().first()["numFiles"]


def optimize_zorder(spark: SparkSession, path: str, column: str = "vehicle_id") -> dict:
    before = active_files(spark, path)
    started = time.perf_counter()
    metrics = DeltaTable.forPath(spark, path).optimize().executeZOrderBy(column).first()["metrics"]
    return {
        "active_files_before": before,
        "active_files_after": active_files(spark, path),
        "files_added": metrics["numFilesAdded"],
        "files_removed": metrics["numFilesRemoved"],
        "zorder_by": column,
        "seconds": round(time.perf_counter() - started, 3),
    }


def vacuum(spark: SparkSession, path: str, retention_hours: float = 168) -> dict:
    """Vacuum ``path``. A retention under Delta's 7-day safety floor needs the check disabled."""
    check = "spark.databricks.delta.retentionDurationCheck.enabled"
    before = data_files(path)
    if retention_hours < 168:
        spark.conf.set(check, "false")
    try:
        DeltaTable.forPath(spark, path).vacuum(retention_hours)
    finally:
        spark.conf.unset(check)
    return {"retention_hours": retention_hours, "data_files_before": before,
            "data_files_after": data_files(path)}


def history(spark: SparkSession, path: str) -> list[dict]:
    rows = (DeltaTable.forPath(spark, path).history()
            .select("version", "operation", "operationMetrics").orderBy("version").collect())
    return [{"version": r["version"], "operation": r["operation"],
             "metrics": dict(r["operationMetrics"] or {})} for r in rows]


def count_as_of(spark: SparkSession, path: str, version: int) -> int:
    return spark.read.format("delta").option("versionAsOf", version).load(path).count()
