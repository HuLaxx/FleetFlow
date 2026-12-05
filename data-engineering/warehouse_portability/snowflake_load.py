"""Load the Spark silver Parquet into a Snowflake ``SILVER`` schema.

On DuckDB the dbt sources read the silver Parquet in place. On Snowflake they are tables,
so something has to load them first. In production that would be an external stage on the
lake's silver container plus ``COPY INTO``; this module is the dependency-light version
used in CI: it reads each silver table with pandas and inserts it through any DB-API
connection in batches, then checks the row count it reads back.

It works against a real Snowflake account (``--target live``, credentials from the
``SNOWFLAKE_*`` environment variables) and against the fakesnow emulator
(``--target emulator``). The SQL it issues is plain ``DROP``/``CREATE``/``INSERT``, so the
unit tests run it on SQLite.

Usage::

    python -m warehouse_portability.snowflake_load --silver-dir data/lakehouse/silver \\
        --target emulator --json-out ci-logs/load.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import time
from collections.abc import Iterable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

SILVER_TABLES = ("depots", "vehicles", "drivers", "customers", "deliveries")
# Partition columns come back from a hive-partitioned Parquet directory as strings.
DATE_PARTITION_COLUMNS = {"deliveries": ("delivery_date",)}

_PLACEHOLDER = {"qmark": "?", "numeric": ":{i}", "format": "%s", "pyformat": "%s"}


def read_silver(silver_dir: Path, table: str):
    """Read one silver table (a Spark Parquet directory) into a pandas DataFrame."""
    import pandas as pd

    df = pd.read_parquet(silver_dir / table)
    for col in DATE_PARTITION_COLUMNS.get(table, ()):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col].astype(str)).dt.date
    # Stable order makes batches (and any failure) reproducible.
    return df[sorted(df.columns)].sort_values(sorted(df.columns)[0], kind="stable").reset_index(drop=True)


def snowflake_type(dtype: Any, sample: Any) -> str:
    """Map a pandas dtype (plus a sample value for object columns) to a Snowflake type."""
    kind = getattr(dtype, "kind", "O")
    if kind == "b":
        return "BOOLEAN"
    if kind in "iu":
        return "BIGINT"
    if kind == "f":
        return "DOUBLE"
    if kind == "M":
        return "TIMESTAMP_NTZ"
    if isinstance(sample, bool):
        return "BOOLEAN"
    if isinstance(sample, dt.datetime):
        return "TIMESTAMP_NTZ"
    if isinstance(sample, dt.date):
        return "DATE"
    if isinstance(sample, int):
        return "BIGINT"
    if isinstance(sample, float | Decimal):
        return "DOUBLE"
    return "VARCHAR"


def python_value(value: Any) -> Any:
    """Convert numpy/pandas scalars to plain Python values a DB-API driver can bind."""
    if value is None or type(value).__name__ in ("NAType", "NaTType"):
        return None
    if hasattr(value, "to_pydatetime"):  # pandas Timestamp (NaT handled below)
        return value.to_pydatetime().replace(tzinfo=None)
    if hasattr(value, "item") and not isinstance(value, str | bytes):  # numpy scalar
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def first_non_null(values: Iterable[Any]) -> Any:
    for v in values:
        v = python_value(v)
        if v is not None:
            return v
    return None


def column_types(df) -> dict[str, str]:
    return {c: snowflake_type(df[c].dtype, first_non_null(df[c].head(100))) for c in df.columns}


def create_table_sql(qualified: str, types: dict[str, str]) -> str:
    cols = ",\n    ".join(f"{name} {typ}" for name, typ in types.items())
    return f"create table {qualified} (\n    {cols}\n)"


def insert_sql(qualified: str, columns: Sequence[str], paramstyle: str) -> str:
    holder = _PLACEHOLDER[paramstyle]
    marks = ", ".join(holder.format(i=i + 1) for i in range(len(columns)))
    return f"insert into {qualified} ({', '.join(columns)}) values ({marks})"


def batches(rows: Sequence[tuple], size: int) -> Iterable[Sequence[tuple]]:
    if size <= 0:
        raise ValueError("batch size must be positive")
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def load_frame(conn, paramstyle: str, qualified: str, df, batch_size: int = 2000) -> dict:
    """Replace ``qualified`` with the rows of ``df``; return row counts written and read back."""
    types = column_types(df)
    columns = list(types)
    rows = [tuple(python_value(v) for v in r) for r in df[columns].itertuples(index=False, name=None)]
    cur = conn.cursor()
    try:
        cur.execute(f"drop table if exists {qualified}")
        cur.execute(create_table_sql(qualified, types))
        sql = insert_sql(qualified, columns, paramstyle)
        for chunk in batches(rows, batch_size):
            cur.executemany(sql, list(chunk))
        cur.execute(f"select count(*) from {qualified}")
        read_back = int(cur.fetchone()[0])
    finally:
        cur.close()
    commit = getattr(conn, "commit", None)
    if commit:
        commit()
    return {"table": qualified, "rows_written": len(rows), "rows_read_back": read_back, "columns": types}


def connect(target: str):
    """Open a Snowflake connection for ``live`` (env credentials) or ``emulator`` (fakesnow)."""
    import snowflake.connector

    if target == "emulator":
        return snowflake.connector.connect(
            user="fake",
            password="snow",  # fakesnow's documented dummy credentials, not a secret
            account="fakesnow",
            host=os.environ.get("FAKESNOW_HOST", "localhost"),
            port=int(os.environ.get("FAKESNOW_PORT", "64616")),
            protocol="http",
            network_timeout=60,
            session_parameters={"CLIENT_OUT_OF_BAND_TELEMETRY_ENABLED": False},
        )
    if target == "live":
        missing = [v for v in ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD") if not os.environ.get(v)]
        if missing:
            raise SystemExit(f"missing environment variables: {', '.join(missing)}")
        return snowflake.connector.connect(
            account=os.environ["SNOWFLAKE_ACCOUNT"],
            user=os.environ["SNOWFLAKE_USER"],
            password=os.environ["SNOWFLAKE_PASSWORD"],
            role=os.environ.get("SNOWFLAKE_ROLE") or None,
            warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "TRANSFORMING"),
        )
    raise ValueError(f"unknown target {target!r}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Load Spark silver Parquet into a Snowflake SILVER schema.")
    p.add_argument("--silver-dir", type=Path, default=Path("data/lakehouse/silver"))
    p.add_argument("--target", choices=["emulator", "live"], required=True)
    p.add_argument("--database", default=os.environ.get("SNOWFLAKE_DATABASE", "FLEETFLOW"))
    p.add_argument("--schema", default="SILVER")
    p.add_argument("--analytics-schema", default=os.environ.get("SNOWFLAKE_SCHEMA", "ANALYTICS"))
    p.add_argument("--batch-size", type=int, default=2000)
    p.add_argument("--json-out", type=Path)
    a = p.parse_args(argv)

    import snowflake.connector

    t0 = time.perf_counter()
    conn = connect(a.target)
    cur = conn.cursor()
    for stmt in (
        f"create database if not exists {a.database}",
        f"create schema if not exists {a.database}.{a.schema}",
        f"create schema if not exists {a.database}.{a.analytics_schema}",
    ):
        cur.execute(stmt)
    cur.close()

    tables = []
    for name in SILVER_TABLES:
        df = read_silver(a.silver_dir, name)
        result = load_frame(conn, snowflake.connector.paramstyle, f"{a.database}.{a.schema}.{name}", df, a.batch_size)
        print(json.dumps({k: v for k, v in result.items() if k != "columns"}))
        tables.append(result)
    conn.close()

    seconds = round(time.perf_counter() - t0, 2)
    total = sum(t["rows_written"] for t in tables)
    report = {
        "target": a.target,
        "tables": tables,
        "rows_total": total,
        "seconds": seconds,
        "rows_per_second": round(total / seconds, 1) if seconds else None,
        "all_counts_match": all(t["rows_written"] == t["rows_read_back"] for t in tables),
    }
    if a.json_out:
        a.json_out.parent.mkdir(parents=True, exist_ok=True)
        a.json_out.write_text(json.dumps(report, indent=2, default=str))
    return 0 if report["all_counts_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
