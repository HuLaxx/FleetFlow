"""Gold vehicle-hour aggregates, refreshed incrementally from silver's change data feed.

Each refresh:
1. reads the silver versions committed since the last refresh, from the change data
   feed (CDF);
2. collects the (vehicle, hour) keys those changes touch. A late event lands in an
   old hour, so that hour is recomputed;
3. recomputes those keys from a fixed silver snapshot (``versionAsOf``) and MERGEs
   them into gold;
4. records the silver version it reached in the state table.

The gold MERGE is tagged with (consumer, silver version), so a crash between step 3
and step 4 only repeats step 4. Recomputing a key from silver gives the same row
whatever order the events arrived in, so incremental and full rebuilds agree; the
tests and the CI scenario check this.

``OPTIMIZE`` and ``VACUUM`` commits have ``dataChange=false`` and produce no CDF
rows, so maintenance never triggers gold work.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from delta.tables import DeltaTable
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from fleetflow_delta.lake import LakePaths, ensure_tables, idempotent_writes, latest_version

CONSUMER = "gold.vehicle_hourly"
KEY = ("vehicle_id", "hour_start")
CHANGE_TYPES = ("insert", "update_postimage", "delete")


def aggregate(silver: DataFrame) -> DataFrame:
    """Vehicle-hour aggregates. ``oracle.gold_rows`` is the pure-Python twin."""
    last = F.max(F.struct("event_time", "event_id", "latitude", "longitude"))
    return (
        silver.withColumn("hour_start", F.date_trunc("hour", "event_time"))
        .groupBy(*KEY)
        .agg(
            F.count(F.lit(1)).alias("pings"),
            F.round(F.avg("speed_kmh"), 6).alias("avg_speed_kmh"),
            F.max("speed_kmh").alias("max_speed_kmh"),
            F.sum(F.when(F.col("is_moving"), 1).otherwise(0)).cast("bigint").alias("moving_pings"),
            F.min("event_time").alias("first_ping_at"),
            last.alias("_last"),
        )
        .select(
            *KEY, F.to_date("hour_start").alias("event_date"), "pings", "avg_speed_kmh",
            "max_speed_kmh", "moving_pings", "first_ping_at",
            F.col("_last.event_time").alias("last_ping_at"),
            F.col("_last.latitude").alias("last_latitude"),
            F.col("_last.longitude").alias("last_longitude"),
        )
    )


def processed_version(spark: SparkSession, paths: LakePaths, consumer: str = CONSUMER) -> int:
    rows = (spark.read.format("delta").load(paths.state)
            .where(F.col("consumer") == consumer).select("source_version").collect())
    return rows[0]["source_version"] if rows else -1


def _record_version(spark: SparkSession, paths: LakePaths, consumer: str, version: int) -> None:
    update = spark.createDataFrame(
        [(consumer, version, datetime.now(timezone.utc))],
        "consumer string, source_version bigint, updated_at timestamp")
    (DeltaTable.forPath(spark, paths.state).alias("t")
     .merge(update.alias("s"), "t.consumer = s.consumer")
     .whenMatchedUpdateAll().whenNotMatchedInsertAll().execute())


def changed_keys(spark: SparkSession, paths: LakePaths, start: int, end: int) -> tuple[DataFrame, int]:
    """Distinct gold keys touched by silver versions ``start``..``end``, and the CDF row count."""
    changes = (
        spark.read.format("delta").option("readChangeFeed", "true")
        .option("startingVersion", start).option("endingVersion", end).load(paths.silver)
        .where(F.col("_change_type").isin(*CHANGE_TYPES))
    ).persist()
    try:
        rows = changes.count()
        keys = (changes.select("vehicle_id", F.date_trunc("hour", "event_time").alias("hour_start"))
                .distinct().persist())
        keys.count()
    finally:
        changes.unpersist()
    return keys, rows


def refresh_gold(spark: SparkSession, paths: LakePaths, *, gold_path: str | None = None,
                 full: bool = False) -> dict:
    """Bring gold up to the latest silver version. Returns what it did."""
    started = time.perf_counter()
    ensure_tables(spark, paths)
    target = gold_path or paths.gold
    consumer = CONSUMER if gold_path is None else f"{CONSUMER}@{target}"
    if gold_path is not None:
        DeltaTable.createIfNotExists(spark).location(target).addColumns(
            spark.read.format("delta").load(paths.gold).schema).partitionedBy("event_date").execute()
    current = latest_version(spark, paths.silver)
    done = -1 if full else processed_version(spark, paths, consumer)
    if done >= current:
        return {"status": "up_to_date", "silver_version": current, "cdf_rows": 0,
                "keys_recomputed": 0, "seconds": round(time.perf_counter() - started, 3)}

    snapshot = spark.read.format("delta").option("versionAsOf", current).load(paths.silver)
    if done < 0:
        recomputed, cdf_rows, mode = aggregate(snapshot), None, "full"
    else:
        keys, cdf_rows = changed_keys(spark, paths, done + 1, current)
        if cdf_rows == 0:
            _record_version(spark, paths, consumer, current)
            return {"status": "no_data_change", "silver_version": current, "cdf_rows": 0,
                    "keys_recomputed": 0, "seconds": round(time.perf_counter() - started, 3)}
        dates = [r["d"] for r in keys.select(F.to_date("hour_start").alias("d")).distinct().collect()]
        touched = (snapshot.where(F.col("event_date").isin(dates))
                   .withColumn("hour_start", F.date_trunc("hour", "event_time"))
                   .join(F.broadcast(keys), list(KEY)).drop("hour_start"))
        recomputed, mode = aggregate(touched), "incremental"

    recomputed = recomputed.persist()
    try:
        n_keys = recomputed.count()
        condition = "t.event_date = s.event_date AND t.vehicle_id = s.vehicle_id AND t.hour_start = s.hour_start"
        with idempotent_writes(spark, consumer, current):
            (DeltaTable.forPath(spark, target).alias("t").merge(recomputed.alias("s"), condition)
             .whenMatchedUpdateAll().whenNotMatchedInsertAll().execute())
    finally:
        recomputed.unpersist()
    _record_version(spark, paths, consumer, current)
    return {"status": "refreshed", "mode": mode, "from_version": done + 1, "silver_version": current,
            "cdf_rows": cdf_rows, "keys_recomputed": n_keys,
            "seconds": round(time.perf_counter() - started, 3)}
