"""Idempotent S3 sink for one Kinesis batch.

Every object key is derived from the shard and the batch's *first* sequence
number, which is fixed by the committed checkpoint. A batch that is replayed
after a crash (written, but its checkpoint never committed) therefore
overwrites the same keys instead of adding new ones. A per-batch manifest lists
the keys an attempt wrote; a replay deletes keys from the previous attempt that
it no longer produces (for example when the replayed batch is shorter and
covers fewer event dates), so no orphaned rows survive.

Layout (Hive-style partitions so Glue/Athena and DuckDB read the same paths):
    raw/gps_location/shard=<id>/<first_seq>.jsonl.gz          exact payloads
    clean/gps_location/event_date=<d>/<id>-<first_seq>.parquet valid rows
    quarantine/gps_location/shard=<id>/<first_seq>.jsonl      rejects + reason
    _manifests/gps_location/shard=<id>/<first_seq>.json       written last
"""

from __future__ import annotations

import gzip
import io
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import pyarrow as pa
import pyarrow.parquet as pq
from botocore.exceptions import ClientError

from .events import Rejected

CLEAN_PREFIX = "clean/gps_location"
RAW_PREFIX = "raw/gps_location"
QUARANTINE_PREFIX = "quarantine/gps_location"
MANIFEST_PREFIX = "_manifests/gps_location"

CLEAN_SCHEMA = pa.schema(
    [
        ("event_id", pa.string()),
        ("event_time", pa.timestamp("us", tz="UTC")),
        ("vehicle_id", pa.string()),
        ("driver_id", pa.string()),
        ("route_id", pa.string()),
        ("latitude", pa.float64()),
        ("longitude", pa.float64()),
        ("speed_kmh", pa.float64()),
        ("heading", pa.float64()),
        ("accuracy_m", pa.float64()),
        ("is_moving", pa.bool_()),
        ("shard_id", pa.string()),
        ("sequence_number", pa.string()),
        ("arrival_time", pa.timestamp("us", tz="UTC")),
    ]
)


@dataclass
class RecordIn:
    sequence_number: str
    data: bytes
    arrival_time: datetime


@dataclass
class BatchResult:
    first_sequence: str
    last_sequence: str
    records: int
    clean_rows: int
    quarantined: int
    duplicates_in_batch: int
    keys: list[str]
    event_dates: list[str]
    replaced_previous_attempt: bool
    orphans_deleted: list[str] = field(default_factory=list)


def _parquet_bytes(rows: list[dict]) -> bytes:
    table = pa.Table.from_pylist(rows, schema=CLEAN_SCHEMA)
    buffer = io.BytesIO()
    pq.write_table(table, buffer, compression="zstd")
    return buffer.getvalue()


def _gzip_bytes(text: str) -> bytes:
    # mtime=0 keeps the bytes identical across replays of the same batch.
    return gzip.compress(text.encode("utf-8"), mtime=0)


def manifest_key(shard_id: str, first_sequence: str) -> str:
    return f"{MANIFEST_PREFIX}/shard={shard_id}/{first_sequence}.json"


class LakeSink:
    def __init__(self, s3_client, bucket: str):
        self._s3 = s3_client
        self._bucket = bucket

    def _previous_manifest(self, key: str) -> dict | None:
        try:
            body = self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return None
            raise
        return json.loads(body)

    def write_batch(self, shard_id: str, records: list[RecordIn], classified: list[dict | Rejected]) -> BatchResult:
        if not records:
            raise ValueError("write_batch needs at least one record")
        first, last = records[0].sequence_number, records[-1].sequence_number

        seen: set[str] = set()
        duplicates = 0
        clean_by_date: dict[str, list[dict]] = defaultdict(list)
        rejects: list[Rejected] = []
        for item in classified:
            if isinstance(item, Rejected):
                rejects.append(item)
                continue
            if item["event_id"] in seen:
                duplicates += 1
                continue
            seen.add(item["event_id"])
            clean_by_date[item["event_time"].date().isoformat()].append(item)

        objects: dict[str, tuple[bytes, str]] = {}
        raw_lines = "".join(
            json.dumps(
                {
                    "sequence_number": r.sequence_number,
                    "arrival_time": r.arrival_time.isoformat(),
                    "data": r.data.decode("utf-8", errors="replace"),
                },
                sort_keys=True,
            )
            + "\n"
            for r in records
        )
        objects[f"{RAW_PREFIX}/shard={shard_id}/{first}.jsonl.gz"] = (_gzip_bytes(raw_lines), "application/gzip")
        for event_date, rows in sorted(clean_by_date.items()):
            key = f"{CLEAN_PREFIX}/event_date={event_date}/{shard_id}-{first}.parquet"
            objects[key] = (_parquet_bytes(rows), "application/vnd.apache.parquet")
        if rejects:
            lines = "".join(
                json.dumps({"reason": r.reason, "sequence_number": r.sequence_number, "raw": r.raw}, sort_keys=True)
                + "\n"
                for r in rejects
            )
            objects[f"{QUARANTINE_PREFIX}/shard={shard_id}/{first}.jsonl"] = (
                lines.encode("utf-8"),
                "application/x-ndjson",
            )

        mkey = manifest_key(shard_id, first)
        previous = self._previous_manifest(mkey)
        for key, (body, content_type) in objects.items():
            self._s3.put_object(Bucket=self._bucket, Key=key, Body=body, ContentType=content_type)

        orphans: list[str] = []
        if previous:
            orphans = sorted(set(previous.get("keys", [])) - set(objects))
            for key in orphans:
                self._s3.delete_object(Bucket=self._bucket, Key=key)

        result = BatchResult(
            first_sequence=first,
            last_sequence=last,
            records=len(records),
            clean_rows=sum(len(v) for v in clean_by_date.values()),
            quarantined=len(rejects),
            duplicates_in_batch=duplicates,
            keys=sorted(objects),
            event_dates=sorted(clean_by_date),
            replaced_previous_attempt=previous is not None,
            orphans_deleted=orphans,
        )
        manifest = {
            "shard_id": shard_id,
            "first_sequence": first,
            "last_sequence": last,
            "records": result.records,
            "clean_rows": result.clean_rows,
            "quarantined": result.quarantined,
            "keys": result.keys,
            "event_dates": result.event_dates,
        }
        self._s3.put_object(
            Bucket=self._bucket,
            Key=mkey,
            Body=json.dumps(manifest, sort_keys=True).encode("utf-8"),
            ContentType="application/json",
        )
        return result
