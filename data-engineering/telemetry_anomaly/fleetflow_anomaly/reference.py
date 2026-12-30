"""Single-pass reference: the answer the streaming job must reproduce exactly.

Input is the log as it was actually written (partition, offset, raw JSON), so
the reference sees the same per-vehicle order the stream does. The contract
check here is an independent re-implementation in plain Python of the rules in
``streaming.gps_structured_stream.parse``; it does not call Spark.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from .detectors import Alert, DetectorConfig, Event, VehicleState, process_event
from .synthetic import event_ms

_OFFSET = re.compile(r"(Z|[+-]\d{2}:\d{2})$")


@dataclass(frozen=True)
class LogRecord:
    partition: int
    offset: int
    value: str


def to_event(raw: str) -> Event | None:
    """GPS v1 contract check; None means the stream quarantines the record."""
    try:
        e = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(e, dict) or e.get("schema_version") != 1 or not e.get("event_id"):
        return None
    ts = e.get("timestamp")
    if not isinstance(ts, str) or not _OFFSET.search(ts):
        return None
    try:
        ms = event_ms(ts)
    except ValueError:
        return None
    loc = e.get("location") or {}
    lat, lon = loc.get("latitude"), loc.get("longitude")
    if not e.get("vehicle_id") or lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None
    speed = e.get("speed_kmh")
    if speed is not None and speed < 0:
        return None
    return Event(e["event_id"], e["vehicle_id"], ms, float(lat), float(lon),
                 None if speed is None else float(speed), e.get("accuracy_m"))


@dataclass
class ReferenceResult:
    alerts: list[Alert]
    states: dict[str, VehicleState]
    valid: int
    invalid: int

    @property
    def late(self) -> int:
        return sum(s.late for s in self.states.values())


def run_reference(log: Iterable[LogRecord], cfg: DetectorConfig | None = None) -> ReferenceResult:
    cfg = cfg or DetectorConfig()
    per_vehicle: dict[str, list[tuple[int, int, Event]]] = defaultdict(list)
    valid = invalid = 0
    for rec in log:
        ev = to_event(rec.value)
        if ev is None:
            invalid += 1
            continue
        valid += 1
        per_vehicle[ev.vehicle_id].append((rec.partition, rec.offset, ev))
    alerts: list[Alert] = []
    states: dict[str, VehicleState] = {}
    for vid, items in per_vehicle.items():
        st = VehicleState()
        for _, _, ev in sorted(items, key=lambda x: (x[0], x[1])):
            alerts += process_event(st, ev, cfg)
        states[vid] = st
    return ReferenceResult(alerts, states, valid, invalid)


def file_log(records: list[dict], partitions: int = 3, start: dict[int, int] | None = None) -> list[LogRecord]:
    """Assign Kafka-like (partition, offset) to records in publish order, keyed by vehicle."""
    next_offset = dict(start or {})
    out = []
    for r in records:
        vid = r.get("vehicle_id") or ""
        p = sum(map(ord, vid)) % partitions
        o = next_offset.get(p, 0)
        next_offset[p] = o + 1
        out.append(LogRecord(p, o, json.dumps(r)))
    return out


def identities(alerts: Iterable[Alert]) -> list[tuple]:
    return sorted((a.identity() for a in alerts), key=repr)


def diff(expected: Iterable[Alert], actual: Iterable[Alert]) -> dict:
    """Multiset difference on identities (duplicates in `actual` count as extra)."""
    exp, act = identities(expected), identities(actual)
    ce, ca = Counter(exp), Counter(act)
    missing = list((ce - ca).elements())
    extra = list((ca - ce).elements())
    return {"expected": len(exp), "actual": len(act), "missing": missing, "extra": extra,
            "equal": not missing and not extra}
