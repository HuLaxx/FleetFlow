"""Spark Structured Streaming tests (file source, so micro-batches are controlled without a broker).

The CI job sets FLEETFLOW_REQUIRE_SPARK=1, so these fail instead of skipping
when Spark is missing. The real-broker run is ``fleetflow_anomaly.scenario``.
"""
from collections import Counter

import pytest

from fleetflow_anomaly import stream
from fleetflow_anomaly.detectors import SIGNAL_LOST, DetectorConfig
from fleetflow_anomaly.reference import diff, file_log, run_reference
from fleetflow_anomaly.synthetic import generate

CFG = DetectorConfig()


@pytest.fixture(scope="module")
def small():
    ds = generate(vehicles=12, minutes=75, seed=21)
    return ds, file_log(ds.records)


def _run(spark, tmp_path, log, files, **kwargs):
    stream.write_log_files(log, tmp_path / "in", files)
    result = stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG, **kwargs)
    return result, stream.read_alerts(spark, tmp_path / "out")


@pytest.mark.parametrize("files", [1, 12])
def test_alerts_equal_the_single_pass_reference_however_the_stream_is_batched(spark, tmp_path, small, files):
    ds, log = small
    result, alerts = _run(spark, tmp_path, log, files)
    d = diff(run_reference(log, CFG).alerts, alerts)
    assert d["equal"], d
    assert sum(b["input_rows"] for b in result.batches) == len(log)
    assert d["expected"] > 20
    if files > 1:
        assert sum(1 for b in result.batches if b["input_rows"]) == files
        assert max(b["state_rows"] or 0 for b in result.batches) == 12  # one state row per vehicle


def test_crash_after_the_sink_write_replays_the_batch_without_duplicates(spark, tmp_path, small):
    _, log = small
    stream.write_log_files(log, tmp_path / "in", 8)
    source = stream.file_source(spark, tmp_path / "in")
    crashed = stream.run(source, tmp_path / "out", CFG, crash_after_batch=3)
    assert crashed.crashed
    resumed = stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG)
    assert not resumed.crashed
    assert resumed.batches[0]["batch_id"] == 3  # Spark re-ran the uncommitted batch
    alerts = stream.read_alerts(spark, tmp_path / "out")
    d = diff(run_reference(log, CFG).alerts, alerts)
    assert d["equal"], d
    assert max(Counter(a.alert_id for a in alerts).values()) == 1


def test_a_naive_append_sink_duplicates_alerts_on_the_same_replay(spark, tmp_path, small):
    _, log = small
    stream.write_log_files(log, tmp_path / "in", 8)
    stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG, crash_after_batch=3,
               sink_mode="append")
    stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG, sink_mode="append")
    d = diff(run_reference(log, CFG).alerts, stream.read_alerts(spark, tmp_path / "out"))
    # Batch 3's alerts were written twice: this is what the overwrite-per-batch sink prevents.
    assert not d["equal"] and d["extra"] and not d["missing"]


def test_state_carries_across_runs_and_an_idle_rerun_changes_nothing(spark, tmp_path):
    ds = generate(vehicles=10, minutes=90, seed=4)
    first, second = ds.split(45)
    log1 = file_log(first)
    offsets = {}
    for rec in log1:
        offsets[rec.partition] = rec.offset + 1
    log2 = file_log(second, start=offsets)
    stream.write_log_files(log1, tmp_path / "in", 5)
    stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG)
    before = stream.read_alerts(spark, tmp_path / "out")
    idle = stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG)
    assert sum(b["input_rows"] for b in idle.batches) == 0
    assert diff(before, stream.read_alerts(spark, tmp_path / "out"))["equal"]
    stream.write_log_files(log2, tmp_path / "in", 5)
    stream.run(stream.file_source(spark, tmp_path / "in"), tmp_path / "out", CFG)
    d = diff(run_reference(log1 + log2, CFG).alerts, stream.read_alerts(spark, tmp_path / "out"))
    assert d["equal"], d


def test_signal_lost_fires_from_the_event_time_timeout_while_the_vehicle_is_silent(spark, tmp_path, small):
    _, log = small
    _, alerts = _run(spark, tmp_path, log, 25)
    lost = [a for a in alerts if a.anomaly_type == SIGNAL_LOST]
    via = Counter(a.detected_via for a in lost)
    assert lost and via["timeout"] >= 1, via
    for a in lost:
        if a.detected_via == "timeout":
            # Fired once the watermark passed last_seen + 5 min, i.e. before the vehicle came back.
            assert a.detected_at_ms > a.anchor_event_ms + CFG.signal_lost_ms


def test_scenario_runner_passes_every_check_on_the_file_backend(spark, tmp_path):
    from fleetflow_anomaly.evaluate import load_gate
    from fleetflow_anomaly.scenario import GATE, FileBackend, markdown, run_scenario

    gate = {**load_gate(GATE), "min_recall": {}}  # a small run has too few labels for the recall floors
    backend = FileBackend(spark, tmp_path, records_per_file=150)
    report = run_scenario(backend, tmp_path, CFG, vehicles=12, minutes=75, split=40, seed=21,
                          crash_after_batch=2, gate=gate)
    assert report["passed"], {k: v for k, v in report["checks"].items() if not v}
    assert report["parity"]["equal"] and report["log"]["partitions"] == 3
    assert report["timeout_detection"]["n"] >= 1
    assert "| signal_lost |" in markdown(report)
