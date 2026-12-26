"""Spark + Delta Lake tests (need Java and the Delta jars; CI sets FLEETFLOW_REQUIRE_SPARK=1).

They call the real ``foreachBatch`` writer with Kafka-shaped batches, the same
function the stream calls, so crash/replay behaviour is tested without a broker.
The Kafka path itself is exercised by ``fleetflow_delta.scenario`` in CI.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

if os.getenv("FLEETFLOW_REQUIRE_SPARK") != "1":  # in CI a missing Spark must fail, not skip
    pytest.importorskip("pyspark")
    pytest.importorskip("delta")

from pyspark.sql.utils import AnalysisException

from fleetflow_delta.contract import REASON_TOO_LATE, rejection_reason
from fleetflow_delta.gold import refresh_gold
from fleetflow_delta.ingest import (
    BronzeSilverWriter,
    FaultInjector,
    InjectedCrash,
    stream_app_id,
)
from fleetflow_delta.lake import LakePaths, ensure_tables, latest_version
from fleetflow_delta.maintenance import count_as_of, history, optimize_zorder, vacuum
from fleetflow_delta.oracle import expected_outputs
from fleetflow_delta.verify import check_lake, gold_mismatches, read_gold
from fleetflow_delta.waves import contract_violations, wave_one, wave_two
from streaming.gps_structured_stream import parse
from streaming.synthetic_gps import gps_event

KAFKA_SCHEMA = ("key binary, value binary, topic string, partition int, offset long, "
                "timestamp timestamp, timestampType int")
TABLES = ("bronze", "quarantine", "silver")


class Feed:
    """Turns event lists into Kafka-shaped batches with increasing offsets."""

    def __init__(self, spark, topic="gps.location"):
        self.spark, self.topic, self.offset = spark, topic, 0

    def batch(self, events):
        now = datetime(2026, 11, 1, tzinfo=timezone.utc)
        rows = []
        for e in events:
            key = e.get("vehicle_id")
            rows.append((key.encode() if key else None, json.dumps(e).encode(), self.topic,
                         0, self.offset, now, 0))
            self.offset += 1
        return self.spark.createDataFrame(rows, KAFKA_SCHEMA)


def chunks(events, size):
    return [events[i:i + size] for i in range(0, len(events), size)]


def versions(spark, paths):
    return {t: latest_version(spark, getattr(paths, t)) for t in TABLES}


@pytest.fixture(scope="module")
def lake(spark, tmp_path_factory):
    """Two waves through the writer, with one crash and replay per wave, then gold."""
    root = tmp_path_factory.mktemp("lake")
    paths = LakePaths(str(root))
    ensure_tables(spark, paths)
    feed = Feed(spark)
    w1 = [feed.batch(c) for c in chunks(wave_one(), 700)]
    w2 = [feed.batch(c) for c in chunks(wave_two(), 300)]
    app = stream_app_id(paths)
    out = {"paths": paths, "root": root, "replays": {}}

    def run_wave(batches, first_id, crash_point, crash_batch):
        fault = FaultInjector(crash_point, crash_batch, root / "_faults" / crash_point)
        writer = BronzeSilverWriter(spark, paths, app, fault)
        for i, df in enumerate(batches):
            batch_id = first_id + i
            try:
                writer(df, batch_id)
            except InjectedCrash:
                before = versions(spark, paths)
                writer(df, batch_id)  # what Spark does on restart: same batch id, same data
                out["replays"][crash_point] = (before, writer.metrics[-1])
        return writer.metrics

    out["m1"] = run_wave(w1, 0, "after_silver", 2)
    out["gold1"] = refresh_gold(spark, paths)
    out["silver_v1"] = latest_version(spark, paths.silver)
    out["m2"] = run_wave(w2, len(w1), "after_bronze", len(w1))
    out["gold2"] = refresh_gold(spark, paths)
    return out


def test_spark_and_python_contracts_agree(spark):
    events = wave_one()[:50] + contract_violations(9_000)
    df = parse(Feed(spark).batch(events))
    spark_reasons = [r["rejection_reason"] for r in df.orderBy("kafka_offset").collect()]
    assert spark_reasons == [rejection_reason(e) for e in events]


def test_lake_matches_the_oracle_when_read_by_delta_rs(lake):
    checks = check_lake(lake["root"], expected_outputs([wave_one(), wave_two()]))
    assert [c for c in checks if not c["ok"]] == []


def test_replay_after_silver_commit_skips_all_three_writes(lake):
    before, replay = lake["replays"]["after_silver"]
    assert replay["batch_id"] == 2
    assert replay["versions_after"] == before
    assert sorted(replay["skipped_as_replay"]) == sorted(TABLES)


def test_replay_after_bronze_commit_writes_only_the_rest(lake):
    before, replay = lake["replays"]["after_bronze"]
    assert replay["skipped_as_replay"] == ["bronze"]
    assert replay["versions_after"]["silver"] == before["silver"] + 1
    assert replay["versions_after"]["quarantine"] == before["quarantine"] + 1


def test_too_late_and_late_duplicates_are_counted(lake):
    m2 = lake["m2"]
    assert sum(m["late_duplicates_dropped"] for m in m2) == 0  # wave-2 replays are on time
    assert sum(m["inserted"] for m in m2) == 560
    assert sum(m["quarantined"] for m in m2) == 25  # the too-late events, counted once


def test_every_batch_records_its_stage_timings(lake):
    for m in lake["m1"] + lake["m2"]:
        assert set(m["stage_ms"]) == {"versions_before", "bronze", "classify", "quarantine",
                                      "silver_merge", "versions_after"}
        assert sum(m["stage_ms"].values()) <= m["commit_ms"] + 1


def test_log_listing_version_matches_describe_history(spark, lake):
    from fleetflow_delta.lake import history_version

    for name in ("bronze", "quarantine", "silver", "gold", "state"):
        path = getattr(lake["paths"], name)
        assert latest_version(spark, path) == history_version(spark, path)


def test_merge_condition_bounds_only_the_target():
    from fleetflow_delta.ingest import merge_condition

    assert merge_condition(None, None) == "t.event_date = s.event_date AND t.event_id = s.event_id"
    bounded = merge_condition(1, 2)
    assert "t.event_time >= timestamp_micros(1)" in bounded and "t.event_time <= timestamp_micros(2)" in bounded
    assert "s.event_time" not in bounded


def test_gold_refresh_is_full_then_incremental(lake):
    assert lake["gold1"]["mode"] == "full" and lake["gold1"]["keys_recomputed"] == 20
    g2 = lake["gold2"]
    assert g2["mode"] == "incremental" and g2["cdf_rows"] == 560 and g2["keys_recomputed"] == 20


def test_incremental_gold_equals_full_rebuild(spark, lake):
    paths = lake["paths"]
    other = str(lake["root"] / "gold_rebuild")
    result = refresh_gold(spark, paths, gold_path=other, full=True)
    assert result["mode"] == "full"
    assert gold_mismatches(read_gold(paths.gold), read_gold(other)) == []


def test_refresh_with_no_new_silver_version_is_a_no_op(spark, lake):
    paths = lake["paths"]
    gold_version = latest_version(spark, paths.gold)
    assert refresh_gold(spark, paths)["status"] == "up_to_date"
    assert latest_version(spark, paths.gold) == gold_version


def test_time_travel_returns_wave_one(spark, lake):
    assert count_as_of(spark, lake["paths"].silver, lake["silver_v1"]) == 3000


def test_optimize_has_no_data_change_and_vacuum_removes_files(spark, lake):
    paths = lake["paths"]
    rows = spark.read.format("delta").load(paths.silver).count()
    opt = optimize_zorder(spark, paths.silver)
    assert opt["active_files_after"] < opt["active_files_before"]
    assert spark.read.format("delta").load(paths.silver).count() == rows
    assert refresh_gold(spark, paths)["status"] == "no_data_change"
    vac = vacuum(spark, paths.silver, retention_hours=0)
    assert vac["data_files_after"] < vac["data_files_before"]
    ops = [h["operation"] for h in history(spark, paths.silver)]
    assert "OPTIMIZE" in ops and "MERGE" in ops
    checks = check_lake(lake["root"], expected_outputs([wave_one(), wave_two()]))
    assert [c for c in checks if not c["ok"]] == []


def test_same_batch_twice_without_a_crash_changes_nothing(spark, tmp_path):
    paths = LakePaths(str(tmp_path))
    ensure_tables(spark, paths)
    writer = BronzeSilverWriter(spark, paths, "test-app")
    df = Feed(spark).batch([gps_event(i, i) for i in range(20)])
    writer(df, 0)
    first = versions(spark, paths)
    writer(df, 0)
    assert versions(spark, paths) == first
    assert spark.read.format("delta").load(paths.bronze).count() == 20
    assert writer.metrics[-1]["skipped_as_replay"] == list(TABLES)


def test_new_event_beyond_lateness_is_quarantined_and_known_one_dropped(spark, tmp_path):
    paths = LakePaths(str(tmp_path))
    ensure_tables(spark, paths)
    writer, feed = BronzeSilverWriter(spark, paths, "late-app"), Feed(spark)
    writer(feed.batch([gps_event(1, 0)]), 0)
    writer(feed.batch([gps_event(2, 300)]), 1)  # watermark moves to 13:00
    writer(feed.batch([gps_event(1, 0), gps_event(3, 0), gps_event(4, 200)]), 2)
    last = writer.metrics[-1]
    assert last["late_duplicates_dropped"] == 1 and last["quarantined"] == 1 and last["inserted"] == 1
    reasons = [r["rejection_reason"] for r in spark.read.format("delta").load(paths.quarantine).collect()]
    assert reasons == [REASON_TOO_LATE]


def test_empty_batch_writes_nothing(spark, tmp_path):
    paths = LakePaths(str(tmp_path))
    ensure_tables(spark, paths)
    before = versions(spark, paths)
    writer = BronzeSilverWriter(spark, paths, "empty")
    writer(spark.createDataFrame([], KAFKA_SCHEMA), 0)
    assert writer.metrics == [] and versions(spark, paths) == before


def test_check_constraint_rejects_impossible_rows(spark, tmp_path):
    paths = LakePaths(str(tmp_path))
    ensure_tables(spark, paths)
    bad = spark.sql("""SELECT 'x' AS event_id, TIMESTAMP'2026-11-01 08:00:00' AS event_time,
        'v' AS vehicle_id, 123.0D AS latitude, 0.0D AS longitude""")
    with pytest.raises(Exception, match="(?i)constraint"):
        bad.write.format("delta").mode("append").save(paths.silver)


def test_schema_enforcement_rejects_unknown_columns(spark, tmp_path):
    paths = LakePaths(str(tmp_path))
    ensure_tables(spark, paths)
    bad = spark.sql("SELECT 'x' AS event_id, 1 AS surprise")
    with pytest.raises(AnalysisException):
        bad.write.format("delta").mode("append").save(paths.silver)


def test_ensure_tables_is_idempotent_and_enables_cdf(spark, tmp_path):
    paths = LakePaths(str(tmp_path))
    ensure_tables(spark, paths)
    v = versions(spark, paths)
    ensure_tables(spark, paths)
    assert versions(spark, paths) == v
    props = spark.sql(f"DESCRIBE DETAIL delta.`{paths.silver}`").first()["properties"]
    assert props["delta.enableChangeDataFeed"] == "true"
    assert "delta.constraints.valid_latitude" in props


def test_stream_app_id_is_stable_and_tied_to_the_checkpoint(tmp_path):
    paths = LakePaths(str(tmp_path))
    first = stream_app_id(paths)
    assert stream_app_id(paths) == first
    Path(paths.checkpoint + ".appid").unlink()
    assert stream_app_id(paths) != first


def test_fault_injector_fires_once(tmp_path):
    fault = FaultInjector("after_silver", 3, tmp_path / "m")
    fault.maybe_crash("after_silver", 2)
    with pytest.raises(InjectedCrash):
        fault.maybe_crash("after_silver", 3)
    fault.maybe_crash("after_silver", 3)
    with pytest.raises(ValueError):
        FaultInjector("nowhere", 0, tmp_path / "n")
