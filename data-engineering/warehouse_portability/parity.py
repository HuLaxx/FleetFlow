"""Row-by-row parity between the gold tables built on DuckDB and on Snowflake.

Both builds run the same dbt models over the same silver data. This module fetches every
gold table from both sides, normalises driver-specific types (Decimal, numpy scalars,
pandas timestamps, upper-case Snowflake column names) and compares the rows by primary
key. Floats are compared with a tolerance; everything else must be equal.

The DuckDB side is read from Parquet exports of the DuckDB warehouse (written in CI with
``COPY ... TO ... (FORMAT parquet)``), so this step does not need the DuckDB version that
built the warehouse.

Usage::

    python -m warehouse_portability.parity --duckdb-dir data/lakehouse/gold_duckdb \\
        --target emulator --json-out ci-logs/parity.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

# Gold table -> primary key columns (lower case).
GOLD_TABLES: dict[str, tuple[str, ...]] = {
    "dim_date": ("date_key",),
    "dim_depot": ("depot_key",),
    "dim_vehicle": ("vehicle_key",),
    "dim_driver": ("driver_key",),
    "dim_customer": ("customer_key",),
    "fct_deliveries": ("event_id",),
    "fct_daily_depot_kpis": ("date_key", "depot_id"),
}

MAX_EXAMPLES = 10


def normalise(value: Any) -> Any:
    """Map a value from either driver to a comparable plain Python value."""
    if value is None or type(value).__name__ in ("NAType", "NaTType"):
        return None
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    elif hasattr(value, "item") and not isinstance(value, str | bytes):
        value = value.item()
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None).isoformat(timespec="microseconds")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, float):
        if math.isnan(value):
            return None
        return int(value) if value.is_integer() and abs(value) < 2**53 else value
    return value


def values_equal(left: Any, right: Any, rel_tol: float, abs_tol: float) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, int | float) and isinstance(right, int | float):
        return math.isclose(left, right, rel_tol=rel_tol, abs_tol=abs_tol)
    return left == right


@dataclass
class TableParity:
    table: str
    left_rows: int
    right_rows: int
    columns_only_left: list[str] = field(default_factory=list)
    columns_only_right: list[str] = field(default_factory=list)
    duplicate_keys_left: int = 0
    duplicate_keys_right: int = 0
    keys_only_left: int = 0
    keys_only_right: int = 0
    rows_compared: int = 0
    cells_compared: int = 0
    cells_different: int = 0
    examples: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (
            self.columns_only_left
            or self.columns_only_right
            or self.duplicate_keys_left
            or self.duplicate_keys_right
            or self.keys_only_left
            or self.keys_only_right
            or self.cells_different
            or self.left_rows != self.right_rows
        )


def to_records(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[dict[str, Any]]:
    names = [c.lower() for c in columns]
    return [{n: normalise(v) for n, v in zip(names, row, strict=True)} for row in rows]


def _index(records: list[dict], key: Sequence[str]) -> tuple[dict[tuple, dict], int]:
    index: dict[tuple, dict] = {}
    duplicates = 0
    for r in records:
        k = tuple(r.get(c) for c in key)
        if k in index:
            duplicates += 1
        index[k] = r
    return index, duplicates


def compare_table(
    table: str,
    key: Sequence[str],
    left: list[dict],
    right: list[dict],
    rel_tol: float = 1e-9,
    abs_tol: float = 1e-6,
) -> TableParity:
    """Compare two lists of normalised records by ``key``."""
    result = TableParity(table, len(left), len(right))
    left_cols = set(left[0]) if left else set()
    right_cols = set(right[0]) if right else set()
    if left and right:
        result.columns_only_left = sorted(left_cols - right_cols)
        result.columns_only_right = sorted(right_cols - left_cols)
    common = sorted(left_cols & right_cols)

    li, result.duplicate_keys_left = _index(left, key)
    ri, result.duplicate_keys_right = _index(right, key)
    only_left = li.keys() - ri.keys()
    only_right = ri.keys() - li.keys()
    result.keys_only_left, result.keys_only_right = len(only_left), len(only_right)
    for k in sorted(only_left, key=repr)[:3]:
        result.examples.append({"key": list(k), "issue": "only in DuckDB"})
    for k in sorted(only_right, key=repr)[:3]:
        result.examples.append({"key": list(k), "issue": "only in Snowflake"})

    for k in sorted(li.keys() & ri.keys(), key=repr):
        lrow, rrow = li[k], ri[k]
        result.rows_compared += 1
        for col in common:
            result.cells_compared += 1
            if not values_equal(lrow[col], rrow[col], rel_tol, abs_tol):
                result.cells_different += 1
                if len(result.examples) < MAX_EXAMPLES:
                    result.examples.append({"key": list(k), "column": col, "duckdb": lrow[col], "snowflake": rrow[col]})
    return result


def read_parquet_records(path: Path) -> list[dict]:
    import pandas as pd

    df = pd.read_parquet(path)
    return to_records(list(df.columns), df.itertuples(index=False, name=None))


def read_cursor_records(conn, qualified: str) -> list[dict]:
    cur = conn.cursor()
    try:
        cur.execute(f"select * from {qualified}")
        columns = [d[0] for d in cur.description]
        return to_records(columns, cur.fetchall())
    finally:
        cur.close()


def summarise(results: list[TableParity]) -> dict:
    return {
        "tables": [asdict(r) | {"ok": r.ok} for r in results],
        "tables_compared": len(results),
        "rows_compared": sum(r.rows_compared for r in results),
        "cells_compared": sum(r.cells_compared for r in results),
        "cells_different": sum(r.cells_different for r in results),
        "all_equal": bool(results) and all(r.ok for r in results),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Compare DuckDB and Snowflake gold tables row by row.")
    p.add_argument("--duckdb-dir", type=Path, required=True, help="directory of <table>.parquet exports")
    p.add_argument("--target", choices=["emulator", "live"], required=True)
    p.add_argument("--database", default=os.environ.get("SNOWFLAKE_DATABASE", "FLEETFLOW"))
    p.add_argument("--schema", default=os.environ.get("SNOWFLAKE_SCHEMA", "ANALYTICS"))
    p.add_argument("--json-out", type=Path)
    a = p.parse_args(argv)

    from warehouse_portability.snowflake_load import connect

    conn = connect(a.target)
    results = []
    for table, key in GOLD_TABLES.items():
        left = read_parquet_records(a.duckdb_dir / f"{table}.parquet")
        right = read_cursor_records(conn, f"{a.database}.{a.schema}.{table}")
        r = compare_table(table, key, left, right)
        print(
            f"{table}: duckdb={r.left_rows} snowflake={r.right_rows} "
            f"cells={r.cells_compared} different={r.cells_different} ok={r.ok}"
        )
        results.append(r)
    conn.close()

    report = summarise(results) | {"target": a.target}
    if a.json_out:
        a.json_out.parent.mkdir(parents=True, exist_ok=True)
        a.json_out.write_text(json.dumps(report, indent=2, default=str))
    if not report["all_equal"]:
        print(json.dumps([t for t in report["tables"] if not t["ok"]], indent=2, default=str), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
