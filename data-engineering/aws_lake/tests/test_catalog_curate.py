import io

import pyarrow.parquet as pq
import pytest

from fleetflow_aws_lake import synthetic
from fleetflow_aws_lake.catalog import Catalog, hive_type
from fleetflow_aws_lake.curate import curate, vehicle_hourly_sql
from fleetflow_aws_lake.producer import put_events


def test_tables_are_created_then_updated(lake):
    catalog = Catalog(lake.glue, lake.cfg.glue_database, lake.cfg.bucket)
    assert catalog.ensure_tables() == {"gps_location_clean": "created", "gps_vehicle_hourly": "created"}
    assert catalog.ensure_tables() == {"gps_location_clean": "updated", "gps_vehicle_hourly": "updated"}
    table = lake.glue.get_table(DatabaseName=lake.cfg.glue_database, Name="gps_location_clean")["Table"]
    columns = {c["Name"]: c["Type"] for c in table["StorageDescriptor"]["Columns"]}
    assert columns["event_time"] == "timestamp" and columns["latitude"] == "double"
    assert table["PartitionKeys"] == [{"Name": "event_date", "Type": "string"}]
    assert table["StorageDescriptor"]["Location"] == f"s3://{lake.cfg.bucket}/clean/gps_location/"


def test_partition_registration_is_idempotent_and_batched(lake):
    catalog = Catalog(lake.glue, lake.cfg.glue_database, lake.cfg.bucket)
    catalog.ensure_tables()
    dates = {f"2026-{m:02d}-{d:02d}" for m in (9, 10, 11, 12) for d in range(1, 29)}  # 112 > one batch of 100
    assert len(catalog.register_partitions("gps_location_clean", dates)) == 112
    assert catalog.register_partitions("gps_location_clean", dates) == []
    assert catalog.partitions("gps_location_clean") == dates


def test_unknown_hive_type_is_an_error():
    import pyarrow as pa

    assert hive_type(pa.int64()) == "bigint" and hive_type(pa.int32()) == "int"
    with pytest.raises(TypeError):
        hive_type(pa.list_(pa.int8()))


def test_curated_hourly_dedupes_across_batches(lake):
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 240))
    lake.consumer().consume_all()
    put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(0, 40))  # retried duplicates
    lake.consumer().consume_all()
    (part,) = curate(lake.s3, lake.cfg.bucket, {"2026-11-01"})
    assert (part.clean_rows, part.unique_events, part.duplicates_removed) == (280, 240, 40)
    body = lake.s3.get_object(Bucket=lake.cfg.bucket, Key=part.key)["Body"].read()
    hourly = pq.read_table(io.BytesIO(body)).to_pylist()
    assert sum(r["pings"] for r in hourly) == 240
    assert all(0.0 <= r["moving_share"] <= 1.0 for r in hourly)
    assert all(r["first_seen"] <= r["last_seen"] for r in hourly)
    assert len({r["vehicle_id"] for r in hourly}) == 12


def test_curate_skips_dates_without_clean_data(lake):
    assert curate(lake.s3, lake.cfg.bucket, {"2001-01-01"}) == []


def test_sql_stays_in_the_duckdb_athena_common_subset():
    sql = vehicle_hourly_sql().lower()
    for construct in ("row_number() over", "date_trunc('hour'", "count(*)", "case when"):
        assert construct in sql
    for duckdb_only in ("qualify", "::", "epoch_ms", "strftime"):
        assert duckdb_only not in sql
