"""GPSLocationEvent v1 validation and flattening for the AWS lake path.

The rules mirror the Spark Structured Streaming parser in
``data-engineering/streaming/gps_structured_stream.py`` so that both ingestion
paths accept and reject the same events, with the same rejection reasons.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

UTC_OFFSET = re.compile(r"(Z|[+-]\d{2}:\d{2})$")

CLEAN_COLUMNS = (
    "event_id",
    "event_time",
    "vehicle_id",
    "driver_id",
    "route_id",
    "latitude",
    "longitude",
    "speed_kmh",
    "heading",
    "accuracy_m",
    "is_moving",
    "shard_id",
    "sequence_number",
    "arrival_time",
)


@dataclass(frozen=True)
class Rejected:
    reason: str
    raw: str
    shard_id: str
    sequence_number: str


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not UTC_OFFSET.search(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def rejection_reason(event: Any) -> str | None:
    """Return why an event is invalid, or ``None`` when it is a valid v1 event."""
    if not isinstance(event, dict):
        return "not_an_object"
    if event.get("schema_version") != 1:
        return "schema_version"
    if not event.get("event_id"):
        return "missing_event_id"
    if _parse_time(event.get("timestamp")) is None:
        return "timestamp_without_utc_offset"
    if not event.get("vehicle_id"):
        return "missing_vehicle_id"
    location = event.get("location") or {}
    lat, lon = location.get("latitude"), location.get("longitude")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or abs(lat) > 90 or abs(lon) > 180:
        return "location_out_of_range"
    speed = event.get("speed_kmh")
    if speed is not None and (not isinstance(speed, (int, float)) or speed < 0):
        return "negative_speed"
    return None


def flatten(event: dict, shard_id: str, sequence_number: str, arrival_time: datetime) -> dict:
    """A valid event as one clean row (``event_date`` is derived, not stored in the file)."""
    location = event["location"]
    return {
        "event_id": event["event_id"],
        "event_time": _parse_time(event["timestamp"]),
        "vehicle_id": event["vehicle_id"],
        "driver_id": event.get("driver_id"),
        "route_id": event.get("route_id"),
        "latitude": float(location["latitude"]),
        "longitude": float(location["longitude"]),
        "speed_kmh": None if event.get("speed_kmh") is None else float(event["speed_kmh"]),
        "heading": None if event.get("heading") is None else float(event["heading"]),
        "accuracy_m": None if event.get("accuracy_m") is None else float(event["accuracy_m"]),
        "is_moving": event.get("is_moving"),
        "shard_id": shard_id,
        "sequence_number": sequence_number,
        "arrival_time": arrival_time.astimezone(timezone.utc),
    }


def classify(data: bytes, shard_id: str, sequence_number: str, arrival_time: datetime) -> dict | Rejected:
    """Decode one Kinesis record payload into a clean row or a quarantine entry."""
    raw = data.decode("utf-8", errors="replace")
    try:
        event = json.loads(raw)
    except json.JSONDecodeError:
        return Rejected("invalid_json", raw, shard_id, sequence_number)
    reason = rejection_reason(event)
    if reason is not None:
        return Rejected(reason, raw, shard_id, sequence_number)
    return flatten(event, shard_id, sequence_number, arrival_time)
