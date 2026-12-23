"""Deterministic SYNTHETIC GPSLocationEvent v1 traffic for tests and benchmarks.

Same contract and id scheme as ``data-engineering/streaming/synthetic_gps.py``
(uuid5 ids, Glasgow-area coordinates). Nothing here is real fleet data.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta, timezone

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
NS = uuid.UUID("6f0c3e2a-58b1-4c1e-9a43-0f2b5c6d7e81")


def gps_event(i: int, *, vehicles: int = 12, when: datetime | None = None) -> dict:
    rng = random.Random(i)  # noqa: S311 - synthetic data, not security sensitive
    v = i % vehicles
    when = when or T0 + timedelta(seconds=30 * i)
    return {
        "event_type": "driver.location_updated",
        "schema_version": 1,
        "event_id": str(uuid.uuid5(NS, f"gps-{i}")),
        "timestamp": when.isoformat(),
        "driver_id": str(uuid.uuid5(NS, f"driver-{v}")),
        "vehicle_id": str(uuid.uuid5(NS, f"vehicle-{v}")),
        "route_id": None,
        "location": {"latitude": 55.86 + rng.uniform(-0.05, 0.05), "longitude": -4.25 + rng.uniform(-0.05, 0.05)},
        "speed_kmh": round(rng.uniform(0, 70), 2),
        "heading": round(rng.uniform(0, 359), 1),
        "accuracy_m": round(rng.uniform(2, 15), 1),
        "is_moving": rng.random() > 0.2,
    }


def valid_events(start: int, n: int) -> list[dict]:
    return [gps_event(i) for i in range(start, start + n)]


def late_events(start: int, n: int, days_late: int = 2) -> list[dict]:
    """Valid events whose event time is days before T0; they arrive after everything else."""
    return [gps_event(i, when=T0 - timedelta(days=days_late, minutes=i % 60)) for i in range(start, start + n)]


INVALID_KINDS = (
    "schema_version",
    "location_out_of_range",
    "timestamp_without_utc_offset",
    "missing_event_id",
    "invalid_json",
)


def invalid_events(start: int, n: int) -> list:
    out: list = []
    for k in range(n):
        event = gps_event(start + k)
        kind = INVALID_KINDS[k % len(INVALID_KINDS)]
        if kind == "schema_version":
            event["schema_version"] = 2
        elif kind == "location_out_of_range":
            event["location"]["latitude"] = 123.0
        elif kind == "timestamp_without_utc_offset":
            event["timestamp"] = T0.replace(tzinfo=None).isoformat()
        elif kind == "missing_event_id":
            event.pop("event_id")
        else:
            event = '{"schema_version": 1, "event_id": '  # truncated payload
        out.append(event)
    return out
