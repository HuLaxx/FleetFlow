import json
import random
from collections import Counter
from pathlib import Path

import pytest

from fleetflow_anomaly.detectors import ANOMALY_TYPES, GPS_TELEPORT, SIGNAL_LOST, SPEED_SPIKE, Alert
from fleetflow_anomaly.evaluate import SWEEPS, Score, check_gate, load_gate, missed, score, sweep
from fleetflow_anomaly.reference import LogRecord, diff, file_log, run_reference, to_event
from fleetflow_anomaly.synthetic import event_ms, generate

GATE = Path(__file__).resolve().parents[1] / "gate.json"


@pytest.fixture(scope="module")
def dataset():
    return generate(vehicles=60, minutes=180, seed=7)


@pytest.fixture(scope="module")
def log(dataset):
    return file_log(dataset.records)


def test_generation_is_deterministic():
    a, b = generate(8, 60, seed=5), generate(8, 60, seed=5)
    assert a.records == b.records and a.labels == b.labels
    assert generate(8, 60, seed=6).records != a.records


def test_every_type_is_labelled_and_anchors_are_unique_valid_events(dataset):
    counts = Counter(lb.anomaly_type for lb in dataset.labels)
    assert all(counts[t] >= 20 for t in ANOMALY_TYPES), counts
    ids = Counter(r.get("event_id") for r in dataset.records)
    for lb in dataset.labels:
        assert ids[lb.anchor_event_id] == 1  # never duplicated, so the label has one right answer
    by_id = {r.get("event_id"): r for r in dataset.records}
    assert all(to_event(json.dumps(by_id[lb.anchor_event_id])) for lb in dataset.labels)


def test_labelled_magnitudes_span_the_thresholds(dataset):
    mags = {t: [lb.magnitude for lb in dataset.labels if lb.anomaly_type == t] for t in ANOMALY_TYPES}
    assert min(mags[SPEED_SPIKE]) < 100 < max(mags[SPEED_SPIKE])  # some spikes are meant to be missed
    assert min(mags[GPS_TELEPORT]) < 2.1 < max(mags[GPS_TELEPORT])
    assert min(mags[SIGNAL_LOST]) > 300  # every labelled gap is longer than the rule


def test_noise_is_present_and_publish_order_is_sorted(dataset):
    c = dataset.counts
    assert c["out_of_order"] > 50 and c["duplicates"] > 100 and c["invalid"] > 20
    assert c["short_gap"] > 10 and c["motorway_vehicles"] > 5
    assert dataset.publish_ms == sorted(dataset.publish_ms)
    first, second = dataset.split(120)
    assert len(first) + len(second) == len(dataset.records) and first and second


def test_contract_rejects_each_invalid_kind():
    good = generate(1, 20, seed=1).records[0]
    assert to_event(json.dumps(good)) is not None
    bad = [
        {**good, "schema_version": 2},
        {**good, "location": {"latitude": 123.0, "longitude": -4.2}},
        {**good, "timestamp": good["timestamp"].replace("+00:00", "")},
        {k: v for k, v in good.items() if k != "event_id"},
        {**good, "speed_kmh": -1},
        {**good, "vehicle_id": None},
    ]
    assert [to_event(json.dumps(b)) for b in bad] == [None] * len(bad)
    assert to_event("not json") is None and to_event("[]") is None


def test_event_ms_is_exact_unix_milliseconds():
    assert event_ms("1970-01-01T00:00:01.234000+00:00") == 1234
    assert event_ms("2026-11-02T06:00:00+00:00") == 1793599200000


def test_reference_quarantines_exactly_the_injected_invalid_records(dataset, log):
    result = run_reference(log)
    assert result.invalid == dataset.counts["invalid"]
    assert result.valid == len(log) - dataset.counts["invalid"]
    # Every replayed duplicate and every out-of-order fix is skipped as late.
    assert result.late == dataset.counts["duplicates"] + dataset.counts["out_of_order"]


def test_reference_depends_on_log_order_not_list_order(log):
    shuffled = list(log)
    random.Random(3).shuffle(shuffled)
    assert diff(run_reference(log).alerts, run_reference(shuffled).alerts)["equal"]


def test_diff_counts_duplicates_as_extra():
    a = Alert("x", "v", SPEED_SPIKE, "e", 1, 150.0, 100.0, 9.0)
    d = diff([a], [a, a])
    assert not d["equal"] and len(d["extra"]) == 1 and not d["missing"]


def test_default_thresholds_pass_the_ci_gate(dataset, log):
    scores = score(run_reference(log).alerts, dataset.labels)
    assert check_gate(scores, load_gate(GATE)) == [], {k: s.as_dict() for k, s in scores.items()}


def test_misses_are_the_ones_below_the_physical_thresholds(dataset, log):
    misses = missed(run_reference(log).alerts, dataset.labels)
    assert all(m["type"] != SIGNAL_LOST for m in misses)
    for m in misses:
        if m["type"] == GPS_TELEPORT:
            assert m["magnitude"] < 2.6  # km in ~30 s, i.e. close to the 250 km/h rule


def test_sweeps_trade_precision_for_recall(dataset, log):
    curves = sweep(log, dataset.labels)
    gap = curves[SIGNAL_LOST]
    recalls = [row["recall"] for row in gap]
    precisions = [row["precision"] for row in gap]
    assert recalls == sorted(recalls, reverse=True) and precisions == sorted(precisions)
    assert gap[0]["fp"] > 0  # 3 minutes flags the short, harmless gaps
    assert [row["default"] for row in curves[GPS_TELEPORT]].count(True) == 1
    margin = {row["spike_margin_kmh"]: row for row in curves["speed_spike_margin"]}
    assert margin[-1000.0]["fp"] > 5 and margin[40.0]["fp"] == 0  # the track cross-check matters
    assert set(SWEEPS) <= set(curves)


def test_score_and_gate_arithmetic():
    s = Score(SPEED_SPIKE, tp=8, fp=2, fn=2)
    assert (s.precision, s.recall, round(s.f1, 4)) == (0.8, 0.8, 0.8)
    assert Score(SPEED_SPIKE, 0, 0, 0).precision == 1.0 and Score(SPEED_SPIKE, 0, 1, 1).f1 == 0.0
    fails = check_gate({SPEED_SPIKE: s}, {"min_precision": {SPEED_SPIKE: 0.9}, "min_recall": {SPEED_SPIKE: 0.5}})
    assert fails == ["speed_spike precision 0.8000 < 0.9"]


def test_file_log_keeps_each_vehicle_in_one_partition(dataset):
    log = file_log(dataset.records[:2000])
    parts = {}
    for rec, raw in zip(log, dataset.records[:2000], strict=True):
        parts.setdefault(raw.get("vehicle_id"), set()).add(rec.partition)
    assert all(len(p) == 1 for p in parts.values())
    offsets = [r.offset for r in log if r.partition == 0]
    assert offsets == list(range(len(offsets)))
    assert isinstance(log[0], LogRecord)
