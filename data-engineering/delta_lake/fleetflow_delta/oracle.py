"""What the lakehouse must contain, computed from the produced events alone.

The oracle never looks at Spark's output. It replays the published waves through
the contract (``contract.py``), first-seen de-duplication and the late-data policy,
then aggregates gold with ``gold_rows``. ``verify.py`` compares that with the
tables as read by delta-rs.

Spark judges lateness per micro-batch, against the latest event time already in
silver. Batch boundaries inside a wave depend on ``maxOffsetsPerTrigger`` and on
how Kafka spreads events over partitions, so the oracle checks every event against
both the earliest and the latest watermark the wave could see. If the two disagree,
the outcome would depend on batch boundaries and the scenario is rejected with
``AmbiguousScenario``, instead of producing a fragile expectation.

An event whose id is already in silver is a duplicate and is dropped, whatever its
lateness. Only new events can be quarantined as ``beyond_allowed_lateness``.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from fleetflow_delta.contract import (
    ALLOWED_LATENESS,
    REASON_TOO_LATE,
    event_time,
    is_too_late,
    rejection_reason,
)

GoldKey = tuple[str, datetime]


class AmbiguousScenario(ValueError):
    """An event's lateness verdict would depend on micro-batch boundaries."""


@dataclass(frozen=True)
class GoldRow:
    pings: int
    avg_speed_kmh: float | None
    max_speed_kmh: float | None
    moving_pings: int
    first_ping_at: datetime
    last_ping_at: datetime
    last_latitude: float
    last_longitude: float


@dataclass
class Expected:
    bronze_rows: int = 0
    silver: dict[str, dict] = field(default_factory=dict)  # event_id -> silver row
    quarantine_reasons: Counter = field(default_factory=Counter)
    gold: dict[GoldKey, GoldRow] = field(default_factory=dict)
    duplicates_dropped: int = 0

    @property
    def silver_ids(self) -> set[str]:
        return set(self.silver)


def silver_row(event: dict) -> dict:
    """The silver columns for a valid event (same names as the Delta table)."""
    location = event["location"]
    when = event_time(event)
    return {
        "event_id": event["event_id"],
        "event_time": when,
        "vehicle_id": event["vehicle_id"],
        "driver_id": event.get("driver_id"),
        "route_id": event.get("route_id"),
        "latitude": float(location["latitude"]),
        "longitude": float(location["longitude"]),
        "speed_kmh": None if event.get("speed_kmh") is None else float(event["speed_kmh"]),
        "is_moving": event.get("is_moving"),
    }


def hour_start(when: datetime) -> datetime:
    return when.replace(minute=0, second=0, microsecond=0)


def gold_rows(silver_rows) -> dict[GoldKey, GoldRow]:
    """Vehicle-hour aggregates, defined exactly as ``gold.aggregate`` defines them."""
    groups: dict[GoldKey, list[dict]] = {}
    for row in silver_rows:
        groups.setdefault((row["vehicle_id"], hour_start(row["event_time"])), []).append(row)
    out: dict[GoldKey, GoldRow] = {}
    for key, rows in groups.items():
        speeds = [r["speed_kmh"] for r in rows if r["speed_kmh"] is not None]
        last = max(rows, key=lambda r: (r["event_time"], r["event_id"]))
        out[key] = GoldRow(
            pings=len(rows),
            avg_speed_kmh=round(sum(speeds) / len(speeds), 6) if speeds else None,
            max_speed_kmh=max(speeds) if speeds else None,
            moving_pings=sum(1 for r in rows if r["is_moving"]),
            first_ping_at=min(r["event_time"] for r in rows),
            last_ping_at=last["event_time"],
            last_latitude=last["latitude"],
            last_longitude=last["longitude"],
        )
    return out


def expected_outputs(waves: list[list[dict]],
                     lateness: timedelta = ALLOWED_LATENESS) -> Expected:
    """Expected bronze/silver/quarantine/gold after each wave is fully processed."""
    expected = Expected()
    latest: datetime | None = None
    for wave in waves:
        expected.bronze_rows += len(wave)
        valid_times = [t for e in wave if rejection_reason(e) is None and (t := event_time(e))]
        # The highest watermark any batch of this wave could see.
        wave_max = max([t for t in (latest, *valid_times) if t is not None], default=None)
        accepted_this_wave: list[dict] = []
        for event in wave:
            reason = rejection_reason(event)
            if reason is None and event["event_id"] in expected.silver:
                # Already accepted: a duplicate, however late it arrives.
                expected.duplicates_dropped += 1
                continue
            if reason is None:
                when = event_time(event)
                early, late = is_too_late(when, latest, lateness), is_too_late(when, wave_max, lateness)
                if early != late:
                    raise AmbiguousScenario(
                        f"event {event['event_id']} at {when.isoformat()} is on time against "
                        f"{latest} but too late against {wave_max}; widen the scenario's margins"
                    )
                if late:
                    reason = REASON_TOO_LATE
            if reason is not None:
                expected.quarantine_reasons[reason] += 1
                continue
            row = silver_row(event)
            expected.silver[row["event_id"]] = row
            accepted_this_wave.append(row)
        if accepted_this_wave:
            newest = max(r["event_time"] for r in accepted_this_wave)
            latest = newest if latest is None else max(latest, newest)
    expected.gold = gold_rows(expected.silver.values())
    return expected
