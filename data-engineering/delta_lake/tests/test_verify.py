"""The delta-rs verifier, tested on tables delta-rs writes itself (no Spark needed).

The Spark tests and the CI scenario then point the same verifier at tables Spark
wrote. These tests show it passes a correct lake and fails each kind of wrong one.
"""
from dataclasses import asdict
from datetime import datetime, timezone

import pyarrow as pa
import pytest
from deltalake import write_deltalake

from fleetflow_delta.oracle import expected_outputs
from fleetflow_delta.verify import check_lake, gold_mismatches, read_gold
from fleetflow_delta.waves import wave_one, wave_two

TS = pa.timestamp("us", tz="UTC")


def _write(path, rows, schema, mode="overwrite"):
    write_deltalake(str(path), pa.Table.from_pylist(rows, schema=schema), mode=mode)


def build_lake(root, expected, *, silver_extra=(), gold_override=None):
    bronze = [{"topic": "t", "partition": 0, "offset": i, "value": "{}"} for i in range(expected.bronze_rows)]
    _write(root / "bronze", bronze, pa.schema([("topic", pa.string()), ("partition", pa.int32()),
                                               ("offset", pa.int64()), ("value", pa.string())]))
    silver_schema = pa.schema([
        ("event_id", pa.string()), ("event_time", TS), ("vehicle_id", pa.string()),
        ("driver_id", pa.string()), ("route_id", pa.string()), ("latitude", pa.float64()),
        ("longitude", pa.float64()), ("speed_kmh", pa.float64()), ("is_moving", pa.bool_()),
    ])
    _write(root / "silver", [*expected.silver.values(), *silver_extra], silver_schema)
    quarantine = [{"rejection_reason": r} for r, n in expected.quarantine_reasons.items() for _ in range(n)]
    _write(root / "quarantine", quarantine, pa.schema([("rejection_reason", pa.string())]))
    gold = gold_override if gold_override is not None else expected.gold
    gold_rows = [{"vehicle_id": k[0], "hour_start": k[1], **asdict(v)} for k, v in gold.items()]
    _write(root / "gold" / "vehicle_hourly", gold_rows, pa.schema([
        ("vehicle_id", pa.string()), ("hour_start", TS), ("pings", pa.int64()),
        ("avg_speed_kmh", pa.float64()), ("max_speed_kmh", pa.float64()), ("moving_pings", pa.int64()),
        ("first_ping_at", TS), ("last_ping_at", TS), ("last_latitude", pa.float64()),
        ("last_longitude", pa.float64()),
    ]))


@pytest.fixture(scope="module")
def expected():
    return expected_outputs([wave_one(), wave_two()])


def failed(checks):
    return [c["name"] for c in checks if not c["ok"]]


def test_correct_lake_passes_every_check(tmp_path, expected):
    build_lake(tmp_path, expected)
    checks = check_lake(tmp_path, expected)
    assert len(checks) == 8
    assert failed(checks) == []


def test_duplicate_silver_row_is_caught(tmp_path, expected):
    dup = next(iter(expected.silver.values()))
    build_lake(tmp_path, expected, silver_extra=[dup])
    assert "silver equals the oracle's accepted events, no duplicates" in failed(check_lake(tmp_path, expected))


def test_wrong_silver_column_is_caught(tmp_path, expected):
    row = dict(next(iter(expected.silver.values())))
    expected_bad = expected_outputs([wave_one(), wave_two()])
    expected_bad.silver[row["event_id"]] = {**row, "latitude": row["latitude"] + 1}
    build_lake(tmp_path, expected)
    assert "every silver column matches the source event" in failed(check_lake(tmp_path, expected_bad))


def test_wrong_gold_aggregate_is_caught_by_both_gold_checks(tmp_path, expected):
    key = next(iter(expected.gold))
    bad = dict(expected.gold)
    bad[key] = type(bad[key])(**{**asdict(bad[key]), "pings": bad[key].pings + 1})
    build_lake(tmp_path, expected, gold_override=bad)
    names = failed(check_lake(tmp_path, expected))
    assert "gold equals the oracle's vehicle-hour aggregates" in names
    assert "gold equals an aggregate of silver recomputed outside Spark" in names


def test_missing_bronze_rows_and_quarantine_mismatch(tmp_path, expected):
    build_lake(tmp_path, expected)
    short = expected_outputs([wave_one(), wave_two()])
    short.bronze_rows += 1
    short.quarantine_reasons["negative_speed"] += 1
    names = failed(check_lake(tmp_path, short))
    assert "bronze holds every produced record exactly once" in names
    assert "quarantine reasons match the oracle" in names


def test_repeated_kafka_offset_is_caught(tmp_path, expected):
    build_lake(tmp_path, expected)
    _write(tmp_path / "bronze", [{"topic": "t", "partition": 0, "offset": 0, "value": "{}"}],
           pa.schema([("topic", pa.string()), ("partition", pa.int32()), ("offset", pa.int64()),
                      ("value", pa.string())]), mode="append")
    assert "no Kafka offset is stored twice in bronze" in failed(check_lake(tmp_path, expected))


def test_gold_mismatches_reports_missing_and_float_tolerance(tmp_path, expected):
    build_lake(tmp_path, expected)
    gold = read_gold(tmp_path / "gold" / "vehicle_hourly")
    assert gold_mismatches(gold, expected.gold) == []
    key = next(iter(gold))
    nudged = dict(gold)
    nudged[key] = type(gold[key])(**{**asdict(gold[key]), "avg_speed_kmh": gold[key].avg_speed_kmh + 1e-9})
    assert gold_mismatches(nudged, expected.gold) == []
    del nudged[key]
    assert "missing" in gold_mismatches(nudged, expected.gold)[0]
    assert isinstance(key[1], datetime) and key[1].tzinfo == timezone.utc
