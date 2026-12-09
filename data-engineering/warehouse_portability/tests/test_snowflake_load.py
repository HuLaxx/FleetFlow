import datetime as dt
import sqlite3
from decimal import Decimal

import pytest

from warehouse_portability import snowflake_load as sl

pd = pytest.importorskip("pandas")
np = pytest.importorskip("numpy")


@pytest.fixture
def frame():
    return pd.DataFrame(
        {
            "event_id": ["e2", "e1", "e3"],
            "priority": np.array([2, 1, 3], dtype="int64"),
            "value_gbp": [10.5, float("nan"), 7.25],
            "is_delivered": [True, False, True],
            "attempted_at": pd.to_datetime(["2026-01-02 10:00:00", "2026-01-01 09:30:00", None]),
            "delivery_date": [dt.date(2026, 1, 2), dt.date(2026, 1, 1), dt.date(2026, 1, 3)],
        }
    )


def test_types_map_to_snowflake(frame):
    assert sl.column_types(frame) == {
        "event_id": "VARCHAR",
        "priority": "BIGINT",
        "value_gbp": "DOUBLE",
        "is_delivered": "BOOLEAN",
        "attempted_at": "TIMESTAMP_NTZ",
        "delivery_date": "DATE",
    }


@pytest.mark.parametrize(
    "sample, expected",
    [
        (True, "BOOLEAN"),
        (dt.datetime(2026, 1, 1, 1), "TIMESTAMP_NTZ"),
        (dt.date(2026, 1, 1), "DATE"),
        (5, "BIGINT"),
        (Decimal("1.5"), "DOUBLE"),
        ("x", "VARCHAR"),
        (None, "VARCHAR"),
    ],
)
def test_object_columns_use_the_sample(sample, expected):
    assert sl.snowflake_type(np.dtype("O"), sample) == expected


def test_python_value_strips_numpy_and_pandas_types():
    assert sl.python_value(np.int64(3)) == 3 and type(sl.python_value(np.int64(3))) is int
    assert sl.python_value(np.bool_(True)) is True
    assert sl.python_value(float("nan")) is None
    assert sl.python_value(pd.NaT) is None
    assert sl.python_value(pd.NA) is None
    ts = sl.python_value(pd.Timestamp("2026-01-01 08:00", tz="UTC"))
    assert ts == dt.datetime(2026, 1, 1, 8) and ts.tzinfo is None
    assert sl.python_value("x") == "x"


def test_sql_generation():
    assert sl.create_table_sql("DB.S.t", {"a": "BIGINT", "b": "VARCHAR"}) == (
        "create table DB.S.t (\n    a BIGINT,\n    b VARCHAR\n)"
    )
    assert sl.insert_sql("t", ["a", "b"], "pyformat") == "insert into t (a, b) values (%s, %s)"
    assert sl.insert_sql("t", ["a", "b"], "qmark") == "insert into t (a, b) values (?, ?)"
    assert sl.insert_sql("t", ["a", "b"], "numeric") == "insert into t (a, b) values (:1, :2)"


def test_batches_cover_every_row_once():
    rows = [(i,) for i in range(7)]
    chunks = list(sl.batches(rows, 3))
    assert [len(c) for c in chunks] == [3, 3, 1]
    assert [r for c in chunks for r in c] == rows
    with pytest.raises(ValueError):
        list(sl.batches(rows, 0))


def test_load_frame_round_trips_through_a_dbapi_connection(frame):
    conn = sqlite3.connect(":memory:")
    result = sl.load_frame(conn, "qmark", "deliveries", frame, batch_size=2)
    assert result["rows_written"] == result["rows_read_back"] == 3
    rows = conn.execute(
        "select event_id, priority, value_gbp, is_delivered from deliveries order by event_id"
    ).fetchall()
    assert rows == [("e1", 1, None, 0), ("e2", 2, 10.5, 1), ("e3", 3, 7.25, 1)]

    # Re-loading replaces the table instead of appending (idempotent).
    sl.load_frame(conn, "qmark", "deliveries", frame.head(1))
    assert conn.execute("select count(*) from deliveries").fetchone()[0] == 1


def test_read_silver_handles_spark_style_partitioned_directories(tmp_path):
    pytest.importorskip("pyarrow")
    df = pd.DataFrame(
        {"event_id": ["b", "a", "c"], "delivery_date": ["2026-01-02", "2026-01-01", "2026-01-02"], "x": [1, 2, 3]}
    )
    df.to_parquet(tmp_path / "deliveries", partition_cols=["delivery_date"])
    (tmp_path / "deliveries" / "_SUCCESS").write_text("")  # Spark marker file must be ignored
    out = sl.read_silver(tmp_path, "deliveries")
    assert list(out.columns) == ["delivery_date", "event_id", "x"]
    assert list(out["event_id"]) == ["a", "b", "c"]
    assert out["delivery_date"].iloc[0] == dt.date(2026, 1, 1)
    assert sl.column_types(out)["delivery_date"] == "DATE"


def test_connect_live_requires_credentials(monkeypatch):
    pytest.importorskip("snowflake.connector")
    for var in ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(SystemExit, match="SNOWFLAKE_ACCOUNT"):
        sl.connect("live")


def test_connect_rejects_unknown_target():
    pytest.importorskip("snowflake.connector")
    with pytest.raises(ValueError):
        sl.connect("prod")
