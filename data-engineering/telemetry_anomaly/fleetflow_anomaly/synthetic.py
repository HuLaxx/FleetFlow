"""Deterministic SYNTHETIC fleet telemetry with labelled, injected anomalies.

Nothing here is real vehicle data. Each vehicle drives a smooth random track
around Glasgow and reports a GPS v1 event (the backend's ``GPSLocationEvent``
contract, the same one ``streaming.gps_structured_stream`` validates) about
every 30 s. On top of that the generator injects:

Labelled anomalies (the ground truth for precision / recall):
  * ``gps_teleport``: one fix displaced 1-25 km. Jumps below about 2.1 km imply
    less than 250 km/h over 30 s, so the detector is expected to miss them.
  * ``speed_spike``: one reported speed of 85-175 km/h. Spikes below 100 km/h,
    or not far enough above a fast vehicle's baseline, are expected misses.
  * ``signal_lost``: 6-20 minutes with no fixes. The label's anchor is the last
    fix before the gap.

Hard negatives (must not alert):
  * motorway vehicles that ramp up to 105-118 km/h and back,
  * stretches of poor GPS accuracy (30-70 m) with matching position noise,
  * short gaps of 2-4 minutes (below the 5-minute rule),
  * out-of-order fixes (published after the vehicle's next fix),
  * duplicates replayed up to 60 s later, and
  * contract-invalid records, which the stream quarantines before detection.

Anomalies are spaced apart and never coincide with the out-of-order,
duplicate or invalid records, so each label has exactly one right answer.
"""
from __future__ import annotations

import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .detectors import GPS_TELEPORT, SIGNAL_LOST, SPEED_SPIKE

T0 = datetime(2026, 11, 2, 6, 0, tzinfo=timezone.utc)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
NS = uuid.UUID("9a1d2c3b-4e5f-4a6b-8c7d-0e1f2a3b4c5d")
M_PER_DEG_LAT = 111_320.0


@dataclass(frozen=True)
class Label:
    vehicle_id: str
    anomaly_type: str
    anchor_event_id: str
    magnitude: float  # km (teleport), km/h (spike) or seconds of silence (signal_lost)

    def key(self) -> tuple[str, str, str]:
        return (self.vehicle_id, self.anomaly_type, self.anchor_event_id)


@dataclass
class Dataset:
    records: list[dict]          # in publish (log) order
    publish_ms: list[int]        # publish time of each record, ms since T0
    labels: list[Label]
    counts: dict = field(default_factory=dict)

    def split(self, minute: float) -> tuple[list[dict], list[dict]]:
        """Records published before / from ``minute`` (for two-wave scenarios)."""
        cut = int(minute * 60_000)
        first = [r for r, p in zip(self.records, self.publish_ms, strict=True) if p < cut]
        second = [r for r, p in zip(self.records, self.publish_ms, strict=True) if p >= cut]
        return first, second


def iso(ms: int) -> str:
    return (T0 + timedelta(milliseconds=ms)).isoformat()


def event_ms(ts: str) -> int:
    """Unix epoch milliseconds (what Spark's ``unix_millis`` returns), exact integer arithmetic."""
    return (datetime.fromisoformat(ts) - EPOCH) // timedelta(milliseconds=1)


def _offset(lat: float, lon: float, metres: float, bearing_deg: float) -> tuple[float, float]:
    b = math.radians(bearing_deg)
    dlat = metres * math.cos(b) / M_PER_DEG_LAT
    dlon = metres * math.sin(b) / (M_PER_DEG_LAT * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def _pick(rng: random.Random, candidates: list[int], taken: set[int], spacing: int) -> int | None:
    free = [i for i in candidates if all(abs(i - t) > spacing for t in taken)]
    return rng.choice(free) if free else None


def _vehicle(seed: int, v: int, minutes: float, cadence_s: int, counts: dict) -> tuple[list, list[Label], set]:
    rng = random.Random(f"fleetflow-anomaly-{seed}-{v}")
    vid = str(uuid.uuid5(NS, f"vehicle-{seed}-{v}"))
    did = str(uuid.uuid5(NS, f"driver-{seed}-{v}"))
    end_ms = int(minutes * 60_000)

    times = []
    t = rng.randint(0, cadence_s * 1000 - 1)
    while t < end_ms:
        times.append(t)
        t += cadence_s * 1000 + rng.randint(-3000, 3000)
    n = len(times)

    # Speed profile: urban base, plus motorway windows for some vehicles (hard negatives).
    base = rng.uniform(18, 45)
    target = [base] * n
    motorway = rng.random() < 0.25
    if motorway and n > 60:
        for _ in range(rng.choice([1, 2])):
            start = rng.randint(15, n - 40)
            cruise = rng.uniform(105, 118)
            for i in range(start, start + rng.randint(20, 35)):
                target[i] = cruise
        counts["motorway_vehicles"] = counts.get("motorway_vehicles", 0) + 1
    poor = set()
    if rng.random() < 0.3 and n > 40:
        start = rng.randint(5, n - 25)
        poor = set(range(start, start + 20))
        counts["poor_accuracy_stretches"] = counts.get("poor_accuracy_stretches", 0) + 1

    lat, lon = 55.86 + rng.uniform(-0.08, 0.08), -4.25 + rng.uniform(-0.12, 0.12)
    heading = rng.uniform(0, 360)
    speed = base
    ticks = []
    for i, tm in enumerate(times):
        if i:
            prev_speed = speed
            speed = max(0.0, speed + 0.25 * (target[i] - speed) + rng.gauss(0, 2.5))
            dt_s = (tm - times[i - 1]) / 1000
            heading = (heading + rng.gauss(0, 8)) % 360
            lat, lon = _offset(lat, lon, (prev_speed + speed) / 2 / 3.6 * dt_s, heading)
        acc = rng.uniform(30, 70) if i in poor else rng.uniform(3, 15)
        noisy = _offset(lat, lon, abs(rng.gauss(0, acc / 2)), rng.uniform(0, 360))
        ticks.append({"t": tm, "lat": noisy[0], "lon": noisy[1], "speed": round(speed, 2),
                      "acc": round(acc, 1), "heading": round(heading, 1)})

    # Injected anomalies, spaced apart (indices refer to `ticks`).
    labels: list[Label] = []
    taken: set[int] = set()
    candidates = list(range(12, n - 8))
    plan = []
    if rng.random() < 0.5:
        plan.append(("gap", rng.uniform(360, 1200)))
    if rng.random() < 0.5:
        plan.append(("short_gap", rng.uniform(120, 240)))
    plan += [("spike", rng.uniform(85, 175)) for _ in range(rng.choice([0, 1, 1, 2]))]
    plan += [("teleport", rng.uniform(1.0, 25.0)) for _ in range(rng.choice([0, 1, 1, 2]))]
    removed: set[int] = set()
    for kind, magnitude in plan:
        i = _pick(rng, candidates, taken, 12)
        if i is None:
            continue
        taken.add(i)
        if kind in ("gap", "short_gap"):
            j = i + 1
            while j < n and ticks[j]["t"] <= ticks[i]["t"] + magnitude * 1000:
                j += 1
            if j >= n - 4 or any(i < t <= j + 12 for t in taken):
                taken.discard(i)  # no room: the stream must not end silent
                continue
            removed.update(range(i + 1, j))
            taken.update(range(i, j + 1))
            silence = (ticks[j]["t"] - ticks[i]["t"]) / 1000
            ticks[i]["anchor"] = kind
            ticks[j]["after_gap"] = True
            if kind == "gap":
                ticks[i]["label"] = (SIGNAL_LOST, silence)
            counts[kind] = counts.get(kind, 0) + 1
        elif kind == "spike":
            ticks[i]["speed"] = round(magnitude, 2)
            ticks[i]["label"] = (SPEED_SPIKE, magnitude)
        else:
            ticks[i]["lat"], ticks[i]["lon"] = _offset(ticks[i]["lat"], ticks[i]["lon"], magnitude * 1000,
                                                       rng.uniform(0, 360))
            ticks[i]["label"] = (GPS_TELEPORT, magnitude)

    events, protected = [], set()
    for i, tk in enumerate(ticks):
        if i in removed:
            continue
        eid = str(uuid.uuid5(NS, f"gps-{seed}-{v}-{i}"))
        record = {
            "event_type": "driver.location_updated",
            "schema_version": 1,
            "event_id": eid,
            "timestamp": iso(tk["t"]),
            "driver_id": did,
            "vehicle_id": vid,
            "route_id": None,
            "location": {"latitude": round(tk["lat"], 7), "longitude": round(tk["lon"], 7)},
            "speed_kmh": tk["speed"],
            "heading": tk["heading"],
            "accuracy_m": tk["acc"],
            "is_moving": tk["speed"] > 1,
        }
        events.append((tk["t"], record))
        if "label" in tk:
            kind, magnitude = tk["label"]
            labels.append(Label(vid, kind, eid, round(magnitude, 3)))
        if "label" in tk or "anchor" in tk or "after_gap" in tk:
            protected.update(range(len(events) - 4, len(events) + 4))
    protected_ids = {events[k][1]["event_id"] for k in protected if 0 <= k < len(events)}
    return events, labels, protected_ids


def generate(vehicles: int = 40, minutes: float = 120, seed: int = 7, cadence_s: int = 30,
             late_rate: float = 0.01, duplicate_rate: float = 0.02, invalid_rate: float = 0.005) -> Dataset:
    counts: dict = {}
    per_vehicle, labels, protected = [], [], set()
    for v in range(vehicles):
        events, vlabels, vprotected = _vehicle(seed, v, minutes, cadence_s, counts)
        per_vehicle.append(events)
        labels += vlabels
        protected |= vprotected

    rng = random.Random(f"fleetflow-anomaly-noise-{seed}")
    out: list[tuple[int, int, dict]] = []  # (publish_ms, seq, record)
    seq = 0
    for events in per_vehicle:
        previous_late = False
        for k, (t, record) in enumerate(events):
            publish = t
            eligible = record["event_id"] not in protected and k + 1 < len(events)
            if eligible and not previous_late and rng.random() < late_rate:
                # Out of order: published just after this vehicle's next fix.
                publish = events[k + 1][0] + rng.randint(1, 4000)
                counts["out_of_order"] = counts.get("out_of_order", 0) + 1
            previous_late = publish != t  # never two in a row: each one is then exactly one late fix
            out.append((publish, seq, record))
            seq += 1
            if eligible and publish == t and rng.random() < duplicate_rate:
                out.append((t + rng.randint(1000, 60_000), seq, dict(record)))
                seq += 1
                counts["duplicates"] = counts.get("duplicates", 0) + 1
            if eligible and rng.random() < invalid_rate:
                bad = {**record, "location": dict(record["location"])}
                kind = counts.get("invalid", 0) % 4
                bad["event_id"] = str(uuid.uuid5(NS, f"invalid-{seed}-{seq}"))
                if kind == 0:
                    bad["schema_version"] = 2
                elif kind == 1:
                    bad["location"]["latitude"] = 123.0
                elif kind == 2:
                    bad["timestamp"] = bad["timestamp"].replace("+00:00", "")
                else:
                    bad.pop("event_id")
                out.append((t + rng.randint(0, 5000), seq, bad))
                seq += 1
                counts["invalid"] = counts.get("invalid", 0) + 1
    out.sort(key=lambda x: (x[0], x[1]))
    counts["records"] = len(out)
    counts["vehicles"] = vehicles
    for kind in (GPS_TELEPORT, SPEED_SPIKE, SIGNAL_LOST):
        counts[f"labels_{kind}"] = sum(1 for lb in labels if lb.anomaly_type == kind)
    return Dataset([r for _, _, r in out], [p for p, _, _ in out], labels, counts)
