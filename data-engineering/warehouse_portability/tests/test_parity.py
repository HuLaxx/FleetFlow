import datetime as dt
import sqlite3
from decimal import Decimal

import pytest

from warehouse_portability import parity


def rec(**kw):
    return kw


def test_normalise_maps_both_drivers_to_the_same_values():
    # Snowflake connector types vs DuckDB/pandas types for the same logical values.
    assert parity.normalise(Decimal("20260101")) == parity.normalise(20260101) == 20260101
    assert parity.normalise(Decimal("0.9412")) == 0.9412
    assert parity.normalise(Decimal("1.0000")) == 1 == parity.normalise(1.0)
    assert parity.normalise(float("nan")) is None
    assert parity.normalise(dt.date(2026, 1, 1)) == "2026-01-01"
    assert parity.normalise(dt.datetime(2026, 1, 1, 8, 30, tzinfo=dt.UTC)) == "2026-01-01T08:30:00.000000"
    assert parity.normalise(True) is True


def test_normalise_numpy_and_pandas():
    pd = pytest.importorskip("pandas")
    np = pytest.importorskip("numpy")
    assert parity.normalise(np.int32(7)) == 7
    assert parity.normalise(np.bool_(False)) is False
    assert parity.normalise(np.float64("nan")) is None
    assert parity.normalise(pd.NaT) is None
    assert parity.normalise(pd.Timestamp("2026-01-01 08:30")) == "2026-01-01T08:30:00.000000"


def test_to_records_lowercases_snowflake_column_names():
    assert parity.to_records(["DATE_KEY", "Month_Name"], [(Decimal("20260101"), "January")]) == [
        {"date_key": 20260101, "month_name": "January"}
    ]


def test_identical_tables_are_equal():
    rows = [rec(k=1, v=0.5, s="a"), rec(k=2, v=1.25, s="b")]
    r = parity.compare_table("t", ("k",), rows, list(reversed(rows)))
    assert r.ok and r.rows_compared == 2 and r.cells_compared == 6 and r.cells_different == 0


def test_float_tolerance_but_exact_strings_and_bools():
    left = [rec(k=1, v=0.1 + 0.2, s="Mon", b=True)]
    assert parity.compare_table("t", ("k",), left, [rec(k=1, v=0.3, s="Mon", b=True)]).ok
    r = parity.compare_table("t", ("k",), left, [rec(k=1, v=0.3, s="Monday", b=1)])
    assert not r.ok and r.cells_different == 2
    assert {e["column"] for e in r.examples} == {"s", "b"}
    assert {"key": [1], "column": "s", "duckdb": "Mon", "snowflake": "Monday"} in r.examples


def test_missing_and_duplicate_keys_and_columns_are_reported():
    left = [rec(k=1, v=1), rec(k=2, v=2), rec(k=2, v=2)]
    right = [rec(k=1, v=1, extra=0), rec(k=3, v=3, extra=0)]
    r = parity.compare_table("t", ("k",), left, right)
    assert not r.ok
    assert (r.keys_only_left, r.keys_only_right) == (1, 1)
    assert r.duplicate_keys_left == 1 and r.duplicate_keys_right == 0
    assert r.columns_only_right == ["extra"]
    assert {"key": [2], "issue": "only in DuckDB"} in r.examples


def test_composite_keys():
    left = [rec(d=1, depot="A", n=5), rec(d=1, depot="B", n=6)]
    right = [rec(d=1, depot="B", n=6), rec(d=1, depot="A", n=5)]
    assert parity.compare_table("kpis", ("d", "depot"), left, right).ok


def test_empty_vs_non_empty_is_not_ok():
    assert not parity.compare_table("t", ("k",), [], [rec(k=1)]).ok
    assert parity.compare_table("t", ("k",), [], []).ok


def test_read_cursor_records_and_summary_with_a_real_connection():
    conn = sqlite3.connect(":memory:")
    conn.execute("create table dim_date (DATE_KEY integer, MONTH_NAME text)")
    conn.executemany("insert into dim_date values (?, ?)", [(20260101, "January"), (20260201, "February")])
    right = parity.read_cursor_records(conn, "dim_date")
    left = [rec(date_key=20260201, month_name="February"), rec(date_key=20260101, month_name="January")]
    summary = parity.summarise([parity.compare_table("dim_date", ("date_key",), left, right)])
    assert summary["all_equal"] is True
    assert summary["rows_compared"] == 2 and summary["cells_compared"] == 4
    assert summary["tables"][0]["ok"] is True
    assert parity.summarise([])["all_equal"] is False


def test_read_parquet_records(tmp_path):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    pd.DataFrame({"date_key": [20260101], "date_day": [dt.date(2026, 1, 1)], "is_weekend": [False]}).to_parquet(
        tmp_path / "dim_date.parquet"
    )
    assert parity.read_parquet_records(tmp_path / "dim_date.parquet") == [
        {"date_key": 20260101, "date_day": "2026-01-01", "is_weekend": False}
    ]


def test_every_gold_model_has_a_key():
    from pathlib import Path

    marts = Path(__file__).resolve().parents[2] / "dbt_warehouse" / "models" / "marts"
    models = {p.stem for p in marts.glob("*.sql")}
    assert set(parity.GOLD_TABLES) == models
