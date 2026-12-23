import io
import json
from datetime import datetime, timedelta, timezone

import pyarrow.parquet as pq
import pytest

from fleetflow_aws_lake import synthetic
from fleetflow_aws_lake.events import classify
from fleetflow_aws_lake.sink import LakeSink, RecordIn, manifest_key

ARRIVAL = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)


def records(events, first_seq=1000):
    out = []
    for n, e in enumerate(events):
        payload = e if isinstance(e, str) else json.dumps(e)
        out.append(RecordIn(str(first_seq + n), payload.encode(), ARRIVAL))
    return out


def write(sink, recs, shard="shardId-000000000000"):
    return sink.write_batch(shard, recs, [classify(r.data, shard, r.sequence_number, r.arrival_time) for r in recs])


def keys(lake, prefix=""):
    return sorted(o["Key"] for o in lake.s3.list_objects_v2(Bucket=lake.cfg.bucket, Prefix=prefix).get("Contents", []))


def test_layout_counts_and_parquet_schema(lake):
    sink = LakeSink(lake.s3, lake.cfg.bucket)
    events = synthetic.valid_events(0, 10) + synthetic.valid_events(0, 2) + synthetic.invalid_events(100, 3)
    result = write(sink, records(events))
    assert (result.records, result.clean_rows, result.duplicates_in_batch, result.quarantined) == (15, 10, 2, 3)
    assert result.event_dates == ["2026-11-01"]
    assert not result.replaced_previous_attempt
    assert keys(lake) == sorted(
        [
            "raw/gps_location/shard=shardId-000000000000/1000.jsonl.gz",
            "clean/gps_location/event_date=2026-11-01/shardId-000000000000-1000.parquet",
            "quarantine/gps_location/shard=shardId-000000000000/1000.jsonl",
            manifest_key("shardId-000000000000", "1000"),
        ]
    )
    body = lake.s3.get_object(Bucket=lake.cfg.bucket, Key=result.keys[0])["Body"].read()
    table = pq.read_table(io.BytesIO(body))
    assert table.num_rows == 10
    assert str(table.schema.field("event_time").type) == "timestamp[us, tz=UTC]"
    quarantine = lake.s3.get_object(Bucket=lake.cfg.bucket, Key=result.keys[1])["Body"].read().decode()
    assert [json.loads(line)["reason"] for line in quarantine.splitlines()] == [
        "schema_version",
        "location_out_of_range",
        "timestamp_without_utc_offset",
    ]


def test_replay_overwrites_identical_bytes(lake):
    sink = LakeSink(lake.s3, lake.cfg.bucket)
    recs = records(synthetic.valid_events(0, 20))
    write(sink, recs)
    before = {k: lake.s3.get_object(Bucket=lake.cfg.bucket, Key=k)["Body"].read() for k in keys(lake)}
    again = write(sink, recs)
    after = {k: lake.s3.get_object(Bucket=lake.cfg.bucket, Key=k)["Body"].read() for k in keys(lake)}
    assert again.replaced_previous_attempt and again.orphans_deleted == []
    assert before == after


def test_shorter_replay_deletes_orphaned_partition_objects(lake):
    sink = LakeSink(lake.s3, lake.cfg.bucket)
    day1 = synthetic.valid_events(0, 3)
    day2 = [synthetic.gps_event(10 + i, when=synthetic.T0 + timedelta(days=1, minutes=i)) for i in range(3)]
    first = write(sink, records(day1 + day2))
    assert first.event_dates == ["2026-11-01", "2026-11-02"]
    # The replay after the crash reads a shorter batch: only day-1 events.
    replay = write(sink, records(day1))
    assert replay.orphans_deleted == ["clean/gps_location/event_date=2026-11-02/shardId-000000000000-1000.parquet"]
    assert keys(lake, "clean/") == ["clean/gps_location/event_date=2026-11-01/shardId-000000000000-1000.parquet"]
    manifest = json.loads(
        lake.s3.get_object(Bucket=lake.cfg.bucket, Key=manifest_key("shardId-000000000000", "1000"))["Body"].read()
    )
    assert manifest["last_sequence"] == "1002" and manifest["event_dates"] == ["2026-11-01"]


def test_all_invalid_batch_writes_raw_and_quarantine_only(lake):
    sink = LakeSink(lake.s3, lake.cfg.bucket)
    result = write(sink, records(synthetic.invalid_events(0, 4)))
    assert result.clean_rows == 0 and result.quarantined == 4
    assert keys(lake, "clean/") == []


def test_empty_batch_is_rejected(lake):
    with pytest.raises(ValueError):
        LakeSink(lake.s3, lake.cfg.bucket).write_batch("s", [], [])
