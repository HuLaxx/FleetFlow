"""The GPS v1 contract and the lakehouse's late-data policy, in plain Python.

Spark applies the rules in ``streaming.gps_structured_stream.parse``; this module
re-implements them without Spark so the oracle and the verifier can check Spark's
output independently. Keep the two in step: ``tests/test_contract.py`` pins the
reasons, and the Spark tests check that both sides classify the same events the
same way.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

#: Events whose time is older than (latest accepted event time - this) are not
#: merged into silver. They are quarantined with ``REASON_TOO_LATE`` so they can be
#: replayed by hand. Two hours keeps gold corrections inside a bounded window.
ALLOWED_LATENESS = timedelta(hours=2)
REASON_TOO_LATE = "beyond_allowed_lateness"

#: The reasons ``parse`` can give, in the order it checks them.
CONTRACT_REASONS = (
    "schema_version",
    "missing_event_id",
    "timestamp_without_utc_offset",
    "missing_vehicle_id",
    "location_out_of_range",
    "negative_speed",
)

_HAS_OFFSET = re.compile(r"(Z|[+-]\d{2}:\d{2})$")


def event_time(event: dict) -> datetime | None:
    """The event's time in UTC, or None when it cannot be parsed with an offset."""
    raw = event.get("timestamp")
    if not isinstance(raw, str) or not _HAS_OFFSET.search(raw):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


def rejection_reason(event: dict) -> str | None:
    """The first contract rule ``event`` breaks, or None if it is valid."""
    if event.get("schema_version") != 1:
        return "schema_version"
    if event.get("event_id") is None:
        return "missing_event_id"
    if event_time(event) is None:
        return "timestamp_without_utc_offset"
    if event.get("vehicle_id") is None:
        return "missing_vehicle_id"
    location = event.get("location") or {}
    lat, lon = location.get("latitude"), location.get("longitude")
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return "location_out_of_range"
    speed = event.get("speed_kmh")
    if speed is not None and speed < 0:
        return "negative_speed"
    return None


def is_too_late(when: datetime, latest_accepted: datetime | None,
                lateness: timedelta = ALLOWED_LATENESS) -> bool:
    """True when ``when`` falls before the lateness bound of the latest accepted time."""
    return latest_accepted is not None and when < latest_accepted - lateness
