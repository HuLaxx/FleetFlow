"""Curated layer: rebuild the hourly vehicle aggregates for the event dates a run touched.

Rebuilding per partition (rather than appending) keeps the step idempotent and
handles late data: an event that arrives days late lands in its own
``event_date`` partition of the clean layer, and that partition's curated
aggregate is recomputed in full the next time ``curate`` runs for it.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from importlib import resources

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

CURATED_PREFIX = "curated/gps_vehicle_hourly"

CURATED_SCHEMA = pa.schema(
    [
        ("vehicle_id", pa.string()),
        ("event_hour", pa.timestamp("us", tz="UTC")),
        ("pings", pa.int64()),
        ("avg_speed_kmh", pa.float64()),
        ("max_speed_kmh", pa.float64()),
        ("moving_share", pa.float64()),
        ("first_seen", pa.timestamp("us", tz="UTC")),
        ("last_seen", pa.timestamp("us", tz="UTC")),
    ]
)


def vehicle_hourly_sql() -> str:
    return resources.files("fleetflow_aws_lake").joinpath("sql/vehicle_hourly.sql").read_text()


@dataclass
class CuratedPartition:
    event_date: str
    clean_objects: int
    clean_rows: int
    unique_events: int
    duplicates_removed: int
    hourly_rows: int
    key: str


def _list_keys(s3, bucket: str, prefix: str) -> list[str]:
    keys, token = [], None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        page = s3.list_objects_v2(**kwargs)
        keys += [o["Key"] for o in page.get("Contents", [])]
        token = page.get("NextContinuationToken")
        if not token:
            return sorted(keys)


def read_clean_partition(s3, bucket: str, event_date: str, clean_prefix: str) -> tuple[pa.Table | None, int]:
    keys = [k for k in _list_keys(s3, bucket, f"{clean_prefix}/event_date={event_date}/") if k.endswith(".parquet")]
    tables = [pq.read_table(io.BytesIO(s3.get_object(Bucket=bucket, Key=k)["Body"].read())) for k in keys]
    return (pa.concat_tables(tables) if tables else None), len(keys)


def curate_partition(s3, bucket: str, event_date: str, clean_prefix: str) -> CuratedPartition | None:
    clean, objects = read_clean_partition(s3, bucket, event_date, clean_prefix)
    key = f"{CURATED_PREFIX}/event_date={event_date}/part-00000.parquet"
    if clean is None or clean.num_rows == 0:
        return None
    con = duckdb.connect()
    try:
        # One thread: floating-point sums are then summed in a fixed order, so a
        # rebuild of the same input is byte-identical.
        con.execute("SET TimeZone = 'UTC'")
        con.execute("SET threads = 1")
        con.register("clean_events", clean)
        hourly = con.sql(vehicle_hourly_sql()).to_arrow_table().cast(CURATED_SCHEMA)
        unique = con.execute("SELECT count(DISTINCT event_id) FROM clean_events").fetchall()[0][0]
    finally:
        con.close()
    buffer = io.BytesIO()
    pq.write_table(hourly, buffer, compression="zstd")
    s3.put_object(Bucket=bucket, Key=key, Body=buffer.getvalue(), ContentType="application/vnd.apache.parquet")
    return CuratedPartition(
        event_date=event_date,
        clean_objects=objects,
        clean_rows=clean.num_rows,
        unique_events=int(unique),
        duplicates_removed=clean.num_rows - int(unique),
        hourly_rows=hourly.num_rows,
        key=key,
    )


def curate(s3, bucket: str, event_dates: set[str], clean_prefix: str = "clean/gps_location") -> list[CuratedPartition]:
    out = []
    for event_date in sorted(event_dates):
        part = curate_partition(s3, bucket, event_date, clean_prefix)
        if part is not None:
            out.append(part)
    return out
