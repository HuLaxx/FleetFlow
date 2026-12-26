"""Pure-Python tests: the contract mirror, the oracle and the latency statistics."""
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from fleetflow_delta.contract import (
    ALLOWED_LATENESS,
    CONTRACT_REASONS,
    REASON_TOO_LATE,
    event_time,
    is_too_late,
    rejection_reason,
)
from fleetflow_delta.oracle import AmbiguousScenario, expected_outputs, gold_rows, hour_start, silver_row
from fleetflow_delta.stats import percentile, stage_p50, summarise
from fleetflow_delta.waves import contract_violations, wave_one, wave_two
from streaming.synthetic_gps import T0, gps_event

UTC = timezone.utc


def test_every_contract_reason_is_produced_by_the_violation_set():
    reasons = Counter(rejection_reason(e) for e in contract_violations(1_000))
    assert set(reasons) == set(CONTRACT_REASONS)
    assert all(n == 10 for n in reasons.values())


@pytest.mark.parametrize("stamp, expected", [
    ("2026-11-01T08:00:00+00:00", datetime(2026, 11, 1, 8, tzinfo=UTC)),
    ("2026-11-01T08:00:00Z", datetime(2026, 11, 1, 8, tzinfo=UTC)),
    ("2026-11-01T09:30:00+01:30", datetime(2026, 11, 1, 8, tzinfo=UTC)),
    ("2026-11-01T08:00:00", None),
    ("not a time+00:00", None),
    (None, None),
])
def test_event_time_requires_an_explicit_offset(stamp, expected):
    assert event_time({"timestamp": stamp}) == expected


def test_valid_event_and_boundaries():
    e = gps_event(1, 0)
    assert rejection_reason(e) is None
    e["location"] = {"latitude": 90.0, "longitude": -180.0}
    e["speed_kmh"] = 0.0
    assert rejection_reason(e) is None
    e["speed_kmh"] = None
    assert rejection_reason(e) is None
    e["location"] = None
    assert rejection_reason(e) == "location_out_of_range"


def test_lateness_bound_is_exclusive():
    latest = datetime(2026, 11, 1, 10, tzinfo=UTC)
    assert not is_too_late(latest - ALLOWED_LATENESS, latest)
    assert is_too_late(latest - ALLOWED_LATENESS - timedelta(microseconds=1), latest)
    assert not is_too_late(datetime(2000, 1, 1, tzinfo=UTC), None)


def test_scenario_waves_have_the_documented_shape():
    one = expected_outputs([wave_one()])
    both = expected_outputs([wave_one(), wave_two()])
    assert len(wave_one()) == 3360 and len(one.silver) == 3000 and one.duplicates_dropped == 300
    assert sum(one.quarantine_reasons.values()) == 60
    assert len(wave_two()) == 635 and len(both.silver) == 3560
    assert both.quarantine_reasons[REASON_TOO_LATE] == 25
    assert both.duplicates_dropped == 350
    assert len(both.gold) == 20  # 10 vehicles x hours 08 and 09


def test_late_events_correct_existing_gold_hours():
    one = expected_outputs([wave_one()])
    both = expected_outputs([wave_one(), wave_two()])
    hour8 = hour_start(T0)
    for vehicle in {k[0] for k in one.gold}:
        assert both.gold[(vehicle, hour8)].pings == one.gold[(vehicle, hour8)].pings + 6


def test_duplicate_beyond_lateness_is_a_duplicate_not_quarantine():
    original = gps_event(1, 0)
    newer = gps_event(2, 300)
    out = expected_outputs([[original], [newer], [gps_event(1, 0)]])
    assert out.duplicates_dropped == 1 and REASON_TOO_LATE not in out.quarantine_reasons


def test_new_event_beyond_lateness_is_quarantined():
    out = expected_outputs([[gps_event(1, 300)], [gps_event(2, 0)]])
    assert out.quarantine_reasons == Counter({REASON_TOO_LATE: 1})
    assert out.silver_ids == {gps_event(1, 300)["event_id"]}


def test_oracle_rejects_boundary_dependent_scenarios():
    # One wave spanning more than the lateness bound: the 08:00 event would be on time
    # in the first batch and too late in a later one.
    with pytest.raises(AmbiguousScenario):
        expected_outputs([[gps_event(1, 0), gps_event(2, 300)]])


def test_gold_rows_last_position_uses_event_time_then_id():
    a, b = silver_row(gps_event(1, 10)), silver_row(gps_event(11, 10))  # same vehicle
    rows = gold_rows([a, b])
    (row,) = rows.values()
    last = max([a, b], key=lambda r: (r["event_time"], r["event_id"]))
    assert row.pings == 2 and row.last_latitude == last["latitude"]
    assert row.avg_speed_kmh == round((a["speed_kmh"] + b["speed_kmh"]) / 2, 6)


def test_gold_rows_handles_missing_speed():
    r = silver_row(gps_event(1, 10))
    r["speed_kmh"] = None
    (row,) = gold_rows([r]).values()
    assert row.avg_speed_kmh is None and row.max_speed_kmh is None


def test_percentile_matches_numpy_linear_method():
    data = [5, 1, 4, 2, 3]
    assert percentile(data, 0) == 1 and percentile(data, 100) == 5
    assert percentile(data, 50) == 3
    assert percentile([1, 2, 3, 4], 95) == pytest.approx(3.85)
    with pytest.raises(ValueError):
        percentile([], 50)
    with pytest.raises(ValueError):
        percentile([1], 101)


def test_summarise():
    s = summarise([10.0, 20.0, 30.0, 40.0])
    assert s == {"n": 4, "mean": 25.0, "p50": 25.0, "p95": 38.5, "p99": 39.7, "max": 40.0}
    assert summarise([]) == {"n": 0}


def test_stage_p50_keeps_order_and_tolerates_missing_stages():
    batches = [{"stage_ms": {"a": 1.0, "b": 10.0}}, {"stage_ms": {"a": 3.0, "c": 5.0}}, {}]
    assert stage_p50(batches) == {"a": 2.0, "b": 10.0, "c": 5.0}
