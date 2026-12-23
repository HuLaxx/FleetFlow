"""Glue Data Catalog tables and idempotent partition registration.

Tables are declared explicitly (no crawler), so the schema is reviewed in code
and a crawler cannot silently widen it. Registering the same partitions twice
creates nothing the second time.
"""

from __future__ import annotations

from dataclasses import dataclass

import pyarrow as pa
from botocore.exceptions import ClientError

from .curate import CURATED_PREFIX, CURATED_SCHEMA
from .sink import CLEAN_PREFIX, CLEAN_SCHEMA

PARQUET_FORMAT = {
    "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
    "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
    "SerdeInfo": {"SerializationLibrary": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"},
}


def hive_type(arrow_type: pa.DataType) -> str:
    if pa.types.is_string(arrow_type):
        return "string"
    if pa.types.is_timestamp(arrow_type):
        return "timestamp"
    if pa.types.is_float64(arrow_type):
        return "double"
    if pa.types.is_boolean(arrow_type):
        return "boolean"
    if pa.types.is_int64(arrow_type):
        return "bigint"
    if pa.types.is_int32(arrow_type):
        return "int"
    raise TypeError(f"no Hive type mapping for {arrow_type}")


@dataclass(frozen=True)
class TableSpec:
    name: str
    prefix: str
    schema: pa.Schema
    description: str


TABLES = (
    TableSpec(
        "gps_location_clean", CLEAN_PREFIX, CLEAN_SCHEMA, "Validated, batch-deduplicated GPS v1 events from Kinesis"
    ),
    TableSpec(
        "gps_vehicle_hourly",
        CURATED_PREFIX,
        CURATED_SCHEMA,
        "Hourly per-vehicle GPS aggregates, deduplicated on event_id",
    ),
)


def _table_input(spec: TableSpec, bucket: str) -> dict:
    return {
        "Name": spec.name,
        "Description": spec.description,
        "TableType": "EXTERNAL_TABLE",
        "Parameters": {"classification": "parquet", "EXTERNAL": "TRUE"},
        "PartitionKeys": [{"Name": "event_date", "Type": "string"}],
        "StorageDescriptor": {
            "Columns": [{"Name": f.name, "Type": hive_type(f.type)} for f in spec.schema],
            "Location": f"s3://{bucket}/{spec.prefix}/",
            **PARQUET_FORMAT,
        },
    }


class Catalog:
    def __init__(self, glue_client, database: str, bucket: str):
        self._glue = glue_client
        self._database = database
        self._bucket = bucket

    def ensure_tables(self) -> dict[str, str]:
        """Create missing tables and update existing ones to the declared schema."""
        actions = {}
        for spec in TABLES:
            table_input = _table_input(spec, self._bucket)
            try:
                self._glue.get_table(DatabaseName=self._database, Name=spec.name)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "EntityNotFoundException":
                    raise
                self._glue.create_table(DatabaseName=self._database, TableInput=table_input)
                actions[spec.name] = "created"
            else:
                self._glue.update_table(DatabaseName=self._database, TableInput=table_input)
                actions[spec.name] = "updated"
        return actions

    def partitions(self, table: str) -> set[str]:
        values, token = set(), None
        while True:
            kwargs = {"DatabaseName": self._database, "TableName": table}
            if token:
                kwargs["NextToken"] = token
            page = self._glue.get_partitions(**kwargs)
            values |= {p["Values"][0] for p in page["Partitions"]}
            token = page.get("NextToken")
            if not token:
                return values

    def register_partitions(self, table: str, event_dates: set[str]) -> list[str]:
        """Add partitions that are not registered yet; returns the ones created."""
        spec = next(s for s in TABLES if s.name == table)
        missing = sorted(set(event_dates) - self.partitions(table))
        for offset in range(0, len(missing), 100):  # BatchCreatePartition accepts 100 per call
            chunk = missing[offset : offset + 100]
            response = self._glue.batch_create_partition(
                DatabaseName=self._database,
                TableName=table,
                PartitionInputList=[
                    {
                        "Values": [d],
                        "StorageDescriptor": {
                            "Columns": [{"Name": f.name, "Type": hive_type(f.type)} for f in spec.schema],
                            "Location": f"s3://{self._bucket}/{spec.prefix}/event_date={d}/",
                            **PARQUET_FORMAT,
                        },
                    }
                    for d in chunk
                ],
            )
            errors = [
                e for e in response.get("Errors", []) if e["ErrorDetail"]["ErrorCode"] != "AlreadyExistsException"
            ]
            if errors:
                raise RuntimeError(f"Glue BatchCreatePartition failed: {errors}")
        return missing
