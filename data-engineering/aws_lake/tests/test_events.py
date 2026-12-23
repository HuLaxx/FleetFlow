import json
from datetime import datetime, timezone

import pytest

from fleetflow_aws_lake import synthetic
from fleetflow_aws_lake.events import Rejected, classify, rejection_reason

NOW = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)


def test_valid_event_is_flattened_to_utc():
    event = synthetic.gps_event(7)
    event["timestamp"] = "2026-11-01T10:00:00+01:00"
    row = classify(json.dumps(event).encode(), "shardId-0", "42", NOW)
    assert not isinstance(row, Rejected)
    assert row["event_time"] == datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
    assert row["latitude"] == event["location"]["latitude"]
    assert (row["shard_id"], row["sequence_number"]) == ("shardId-0", "42")


def test_z_suffix_is_accepted():
    event = synthetic.gps_event(1)
    event["timestamp"] = "2026-11-01T08:00:00Z"
    assert rejection_reason(event) is None


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda e: e.update(schema_version=2), "schema_version"),
        (lambda e: e.pop("event_id"), "missing_event_id"),
        (lambda e: e.update(timestamp="2026-11-01T08:00:00"), "timestamp_without_utc_offset"),
        (lambda e: e.update(timestamp="not-a-timeZ"), "timestamp_without_utc_offset"),
        (lambda e: e.update(vehicle_id=None), "missing_vehicle_id"),
        (lambda e: e["location"].update(latitude=91.0), "location_out_of_range"),
        (lambda e: e["location"].update(longitude=-181.0), "location_out_of_range"),
        (lambda e: e.update(location=None), "location_out_of_range"),
        (lambda e: e.update(speed_kmh=-1), "negative_speed"),
        (lambda e: e.update(speed_kmh="fast"), "negative_speed"),
    ],
)
def test_rejection_reasons_match_the_spark_parser(mutate, reason):
    event = synthetic.gps_event(3)
    mutate(event)
    assert rejection_reason(event) == reason


def test_missing_speed_is_allowed_like_spark():
    event = synthetic.gps_event(3)
    event["speed_kmh"] = None
    assert rejection_reason(event) is None


def test_non_object_and_broken_json_are_quarantined():
    assert rejection_reason([1, 2]) == "not_an_object"
    rejected = classify(b'{"schema_version": 1,', "s", "1", NOW)
    assert isinstance(rejected, Rejected) and rejected.reason == "invalid_json"


def test_synthetic_invalid_events_cover_every_kind():
    reasons = []
    for e in synthetic.invalid_events(0, len(synthetic.INVALID_KINDS)):
        payload = e if isinstance(e, str) else json.dumps(e)
        reasons.append(classify(payload.encode(), "s", "1", NOW).reason)
    assert reasons == list(synthetic.INVALID_KINDS)


def test_late_events_are_valid_and_earlier():
    late = synthetic.late_events(0, 3)
    assert all(rejection_reason(e) is None for e in late)
    assert all(e["timestamp"] < synthetic.T0.isoformat() for e in late)
