"""Stream-to-lakehouse join: Kafka GPS -> Spark silver -> dbt telematics marts.

The batch lakehouse (``lakehouse/``) produces delivery attempts per vehicle; the
streaming job (``gps_structured_stream.py``) produces GPS pings per vehicle. This
module builds a **synthetic** GPS feed for the same vehicles and attempts, splits
it into waves that exercise the stream's guarantees, and checks the dbt gold
layer against an independent Python oracle after each wave.

Waves (all synthetic, deterministic for a given lakehouse dataset):

* wave 1  pings for every attempt before the last delivery day, in-batch
          duplicates and invalid events (quarantined).
* wave 2  pings for the last day, *late-but-accepted* pings (event time just
          behind the wave-1 maximum, still inside the 10-minute watermark),
          *too-late* pings (hours behind; the stream must drop them), replays
          of wave-1 events (must not duplicate) and more invalid events.
* wave 3  nothing new: re-running the stream and dbt must change nothing.

Telematics rules (mirrored in ``dbt_warehouse/models/telematics``):

* a ping matches an attempt when it is from the same vehicle and within
  ``MATCH_WINDOW_S`` seconds of ``attempted_at`` (inclusive);
* an attempt is GPS-confirmed when a matching ping is within ``STOP_WINDOW_S``
  seconds and slower than ``STOP_SPEED_KMH`` (the van was stopped at the drop).

Commands (Spark and DuckDB are imported only by the commands that need them):

    PYTHONPATH=data-engineering python -m streaming.stream_to_lakehouse plan   --lake data/lakehouse
    PYTHONPATH=data-engineering python -m streaming.stream_to_lakehouse wave   --lake data/lakehouse --n 1
    PYTHONPATH=data-engineering python -m streaming.stream_to_lakehouse verify --lake data/lakehouse --stage 1
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

MATCH_WINDOW_S = 900
STOP_WINDOW_S = 120
STOP_SPEED_KMH = 5.0
EARTH_RADIUS_KM = 6371.0088
TOPIC = "gps.location.lakehouse"
NS = uuid.UUID("0b8c7f5e-3d0a-4c55-8a1e-5f7e2a9c4d10")

# Ping pattern around each attempt: (offset in seconds, is the stop ping).
APPROACH = [(-720, False), (-360, False)]
STOP = (0, True)
DEPART = (360, False)


@dataclass(frozen=True)
class Attempt:
    event_id: str
    vehicle_id: str
    driver_id: str
    attempted_at: datetime  # naive UTC


@dataclass(frozen=True)
class Ping:
    event_id: str
    vehicle_id: str
    driver_id: str
    event_time: datetime  # naive UTC, whole seconds
    latitude: float
    longitude: float
    speed_kmh: float

    def to_event(self) -> dict:
        """GPSLocationEvent v1, the contract the streaming job validates."""
        return {
            "event_type": "driver.location_updated",
            "schema_version": 1,
            "event_id": self.event_id,
            "timestamp": self.event_time.replace(tzinfo=timezone.utc).isoformat(),
            "driver_id": self.driver_id,
            "vehicle_id": self.vehicle_id,
            "route_id": None,
            "location": {"latitude": self.latitude, "longitude": self.longitude},
            "speed_kmh": self.speed_kmh,
            "heading": 90.0,
            "accuracy_m": 5.0,
            "is_moving": self.speed_kmh >= STOP_SPEED_KMH,
        }

    def to_row(self) -> dict:
        return {
            "event_id": self.event_id, "vehicle_id": self.vehicle_id,
            "event_time": self.event_time.isoformat(sep=" "),
            "latitude": self.latitude, "longitude": self.longitude, "speed_kmh": self.speed_kmh,
        }

    @classmethod
    def from_row(cls, row: dict) -> "Ping":
        return cls(row["event_id"], row["vehicle_id"], row.get("driver_id", ""),
                   datetime.fromisoformat(row["event_time"]), float(row["latitude"]),
                   float(row["longitude"]), float(row["speed_kmh"]))


# --------------------------------------------------------------------------- inputs

def _bucket(key: str) -> int:
    """Stable 0-99 bucket (md5, not Python's salted hash())."""
    return int(hashlib.md5(key.encode()).hexdigest()[:8], 16) % 100


def read_lakehouse_bronze(lake: Path) -> tuple[list[Attempt], dict[str, tuple[float, float]]]:
    """Delivery attempts (one per event_id) and each vehicle's depot location, from bronze CSV."""
    bronze = lake / "bronze"
    with open(bronze / "depots" / "depots.csv", newline="") as fh:
        depot_xy = {r["depot_id"]: (float(r["latitude"]), float(r["longitude"])) for r in csv.DictReader(fh)}
    with open(bronze / "vehicles" / "vehicles.csv", newline="") as fh:
        vehicle_xy = {r["vehicle_id"]: depot_xy[r["depot_id"]] for r in csv.DictReader(fh)}
    attempts: dict[str, Attempt] = {}
    with open(bronze / "deliveries" / "deliveries.csv", newline="") as fh:
        for r in csv.DictReader(fh):
            # Late duplicates in bronze share event_id and attempted_at; keep the first.
            if r["event_id"] in attempts or r["vehicle_id"] not in vehicle_xy:
                continue
            attempts[r["event_id"]] = Attempt(
                r["event_id"], r["vehicle_id"], r["driver_id"],
                datetime.fromisoformat(r["attempted_at"]),
            )
    return sorted(attempts.values(), key=lambda a: (a.attempted_at, a.event_id)), vehicle_xy


# ---------------------------------------------------------------------- generation

def pings_for_attempt(a: Attempt, home: tuple[float, float]) -> list[Ping]:
    """Synthetic pings around one attempt.

    ~10% of attempts have no GPS at all (telematics gap) and ~10% have pings but
    no stop (for example the driver parked out of range): both are realistic
    reasons an attempt cannot be GPS-confirmed.
    """
    bucket = _bucket(a.event_id)
    if bucket < 10:
        return []
    pattern = APPROACH + ([] if bucket < 20 else [STOP]) + [DEPART]
    rng = random.Random(a.event_id)
    lat0 = home[0] + rng.uniform(-0.04, 0.04)
    lon0 = home[1] + rng.uniform(-0.06, 0.06)
    out = []
    for k, (offset, is_stop) in enumerate(pattern):
        # The stop ping is always inside STOP_WINDOW_S; the others stay well inside MATCH_WINDOW_S.
        jitter = rng.randint(-60, 60) if is_stop else rng.randint(-30, 30)
        speed = round(rng.uniform(0.0, 3.0), 1) if is_stop else round(rng.uniform(18.0, 55.0), 1)
        step = 0.0 if is_stop else offset / 3600.0 * 0.4
        out.append(Ping(
            event_id=str(uuid.uuid5(NS, f"{a.event_id}:{k}")),
            vehicle_id=a.vehicle_id, driver_id=a.driver_id,
            event_time=a.attempted_at + timedelta(seconds=offset + jitter),
            latitude=round(lat0 + step * 0.5, 6), longitude=round(lon0 + step, 6),
            speed_kmh=speed,
        ))
    return out


def invalid_events(tag: str, template: Ping, n: int) -> list[dict]:
    """Events the stream must quarantine, one of each failure kind in turn."""
    out = []
    for k in range(n):
        e = template.to_event()
        e["event_id"] = str(uuid.uuid5(NS, f"invalid:{tag}:{k}"))
        kind = k % 4
        if kind == 0:
            e["schema_version"] = 2
        elif kind == 1:
            e["location"]["latitude"] = 123.0
        elif kind == 2:
            e["timestamp"] = template.event_time.isoformat()  # no UTC offset
        else:
            e.pop("event_id")
        out.append(e)
    return out


def plan(lake: Path) -> dict:
    """Build the three waves and the expected stream outcome. Pure Python, deterministic."""
    attempts, vehicle_xy = read_lakehouse_bronze(lake)
    if not attempts:
        raise ValueError(f"no delivery attempts under {lake}/bronze")
    pings = sorted((p for a in attempts for p in pings_for_attempt(a, vehicle_xy[a.vehicle_id])),
                   key=lambda p: (p.event_time, p.event_id))
    last_day = max(a.attempted_at.date() for a in attempts)
    cutoff = datetime.combine(last_day, datetime.min.time())
    wave1 = [p for p in pings if p.event_time < cutoff]
    wave2_new = [p for p in pings if p.event_time >= cutoff]
    if not wave1 or not wave2_new:
        raise ValueError("need at least two delivery days to split the GPS feed into waves")

    w1_max = wave1[-1]
    # Late but accepted: 2-4 minutes behind the wave-1 maximum, inside the 10-minute watermark.
    late_ok = [Ping(str(uuid.uuid5(NS, f"late-ok:{k}")), w1_max.vehicle_id, w1_max.driver_id,
                    w1_max.event_time - timedelta(seconds=120 + 6 * k),
                    w1_max.latitude, w1_max.longitude, 40.0) for k in range(20)]
    # Too late: hours behind the watermark. Spark must drop these.
    first = wave1[0]
    too_late = [Ping(str(uuid.uuid5(NS, f"too-late:{k}")), first.vehicle_id, first.driver_id,
                     first.event_time + timedelta(minutes=30 + k),
                     first.latitude, first.longitude, 40.0) for k in range(15)]
    # Replays: the same event_id sent again, some recent (still in dedupe state), some old.
    replays = wave1[-15:] + wave1[:15]
    dup_in_batch = wave1[::25]

    wave1_events = [p.to_event() for p in wave1 + dup_in_batch] + invalid_events("w1", first, 12)
    wave2_events = ([p.to_event() for p in wave2_new + late_ok + too_late + replays]
                    + invalid_events("w2", first, 8))
    accepted = wave1 + wave2_new + late_ok
    return {
        "waves": {1: wave1_events, 2: wave2_events, 3: []},
        "accepted_pings": accepted,
        "too_late_ids": [p.event_id for p in too_late],
        "late_ok_ids": [p.event_id for p in late_ok],
        "expected": {
            "attempts_in_bronze": len(attempts),
            "wave1": {"published": len(wave1_events), "silver_total": len(wave1), "quarantine_total": 12},
            "wave2": {"published": len(wave2_events), "silver_total": len(accepted), "quarantine_total": 20,
                      "late_accepted": len(late_ok), "too_late_dropped": len(too_late),
                      "replays": len(replays)},
            "wave3": {"published": 0, "silver_total": len(accepted), "quarantine_total": 20},
            "wave1_cutoff": cutoff.isoformat(sep=" "),
        },
    }


def write_plan(lake: Path, out: Path) -> dict:
    p = plan(lake)
    out.mkdir(parents=True, exist_ok=True)
    for n, events in p["waves"].items():
        (out / f"wave{n}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    with open(out / "accepted_pings.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(p["accepted_pings"][0].to_row()))
        w.writeheader()
        w.writerows(x.to_row() for x in p["accepted_pings"])
    manifest = {**p["expected"], "too_late_ids": p["too_late_ids"], "late_ok_ids": p["late_ok_ids"]}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


# -------------------------------------------------------------------------- oracle

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def expected_delivery_telematics(attempts: list[Attempt], pings: list[Ping]) -> dict[str, dict]:
    """Per attempt: pings in window, nearest offset, stop offset and status. Independent of the SQL."""
    by_vehicle: dict[str, list[Ping]] = defaultdict(list)
    for p in pings:
        by_vehicle[p.vehicle_id].append(p)
    out = {}
    for a in attempts:
        offsets = []
        stop = None
        for p in by_vehicle.get(a.vehicle_id, ()):
            off = abs(int((p.event_time - a.attempted_at).total_seconds()))
            if off <= MATCH_WINDOW_S:
                offsets.append(off)
                if off <= STOP_WINDOW_S and p.speed_kmh < STOP_SPEED_KMH:
                    stop = off if stop is None else min(stop, off)
        status = "no_gps" if not offsets else ("confirmed_stop" if stop is not None else "gps_no_stop")
        out[a.event_id] = {
            "gps_pings_in_window": len(offsets),
            "nearest_ping_offset_s": min(offsets) if offsets else None,
            "stop_ping_offset_s": stop,
            "telematics_status": status,
        }
    return out


def expected_vehicle_day_km(pings: list[Ping]) -> dict[tuple[str, str], float]:
    """Sum of haversine legs between consecutive pings per vehicle and UTC day."""
    groups: dict[tuple[str, str], list[Ping]] = defaultdict(list)
    for p in pings:
        groups[(p.vehicle_id, p.event_time.date().isoformat())].append(p)
    km = {}
    for key, ps in groups.items():
        ps.sort(key=lambda p: (p.event_time, p.event_id))
        km[key] = sum(haversine_km(a.latitude, a.longitude, b.latitude, b.longitude)
                      for a, b in zip(ps, ps[1:]))
    return km


def summarise_status(rows: dict[str, dict]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for r in rows.values():
        counts[r["telematics_status"]] += 1
    return dict(sorted(counts.items()))


# ---------------------------------------------------------------- spark and duckdb

def run_wave(lake: Path, n: int, bootstrap: str, topic: str = TOPIC) -> dict:
    """Publish wave ``n`` to Kafka, then run the streaming job once (availableNow)."""
    from streaming.gps_structured_stream import count_parquet, run_available_now, spark_session
    from streaming.synthetic_gps import publish

    plan_dir = lake / "gps_plan"
    events = [json.loads(line) for line in (plan_dir / f"wave{n}.jsonl").read_text().splitlines() if line]
    spark = spark_session("fleetflow-stream-to-lakehouse")
    t0 = time.perf_counter()
    if events:
        publish(spark, bootstrap, topic, events)
    t1 = time.perf_counter()
    summary = run_available_now(spark, bootstrap, lake / "stream", topic)
    t2 = time.perf_counter()
    result = {
        "wave": n, "published": len(events),
        "publish_seconds": round(t1 - t0, 2), "stream_seconds": round(t2 - t1, 2),
        "silver_input_rows": summary["silver"]["input_rows"],
        "silver_rows_total": count_parquet(spark, lake / "stream" / "silver"),
        "quarantine_rows_total": count_parquet(spark, lake / "stream" / "quarantine"),
        "watermark_after": summary["silver"]["watermark"],
    }
    (lake / f"stream_wave{n}.json").write_text(json.dumps(result, indent=2))
    return result


def _gold(con, sql: str):
    return con.execute(sql).fetchall()


def verify(lake: Path, stage: int, warehouse: Path) -> dict:
    """Compare the dbt gold layer with the oracle after wave ``stage``. Raises on any mismatch."""
    import duckdb

    manifest = json.loads((lake / "gps_plan" / "manifest.json").read_text())
    with open(lake / "gps_plan" / "accepted_pings.csv", newline="") as fh:
        accepted = [Ping.from_row(r) for r in csv.DictReader(fh)]
    cutoff = datetime.fromisoformat(manifest["wave1_cutoff"])
    if stage == 1:
        late_ok = set(manifest["late_ok_ids"])
        expected_pings = [p for p in accepted if p.event_time < cutoff and p.event_id not in late_ok]
    else:
        expected_pings = accepted
    exp_ids = {p.event_id for p in expected_pings}

    failures: list[str] = []
    stream = lake / f"stream_wave{stage}.json"
    if stream.exists():  # written by run_wave; absent when only the warehouse is checked
        got_stream, want = json.loads(stream.read_text()), manifest[f"wave{stage}"]
        for key, exp_key in (("silver_rows_total", "silver_total"), ("quarantine_rows_total", "quarantine_total")):
            if got_stream[key] != want[exp_key]:
                failures.append(f"stream {key}={got_stream[key]}, expected {want[exp_key]}")

    con = duckdb.connect(str(warehouse), read_only=True)
    gold_ids = [r[0] for r in _gold(con, "select event_id from fct_gps_pings")]
    if len(gold_ids) != len(set(gold_ids)):
        failures.append(f"fct_gps_pings has {len(gold_ids) - len(set(gold_ids))} duplicate event_ids")
    missing, extra = exp_ids - set(gold_ids), set(gold_ids) - exp_ids
    if missing or extra:
        failures.append(f"fct_gps_pings: {len(missing)} expected pings missing, {len(extra)} unexpected")
    too_late_in_gold = set(manifest["too_late_ids"]) & set(gold_ids)
    if too_late_in_gold:
        failures.append(f"{len(too_late_in_gold)} too-late pings reached gold")
    late_ok_in_gold = len(set(manifest["late_ok_ids"]) & set(gold_ids))

    attempts = [Attempt(e, v, "", t) for e, v, t in _gold(con, """
        select f.event_id, v.vehicle_id, f.attempted_at
        from fct_deliveries f join dim_vehicle v on v.vehicle_key = f.vehicle_key""")]
    oracle = expected_delivery_telematics(attempts, expected_pings)
    got = {r[0]: {"gps_pings_in_window": r[1], "nearest_ping_offset_s": r[2], "stop_ping_offset_s": r[3],
                  "telematics_status": r[4]}
           for r in _gold(con, """select event_id, gps_pings_in_window, nearest_ping_offset_s,
                                         stop_ping_offset_s, telematics_status
                                  from fct_delivery_telematics""")}
    if set(got) != set(oracle):
        failures.append(f"fct_delivery_telematics has {len(got)} rows, fct_deliveries {len(oracle)}")
    mismatched = [k for k in oracle if k in got and got[k] != oracle[k]]
    if mismatched:
        k = mismatched[0]
        failures.append(f"{len(mismatched)} attempts differ from the oracle, e.g. {k}: gold={got[k]} oracle={oracle[k]}")

    exp_km = expected_vehicle_day_km(expected_pings)
    got_km = {(v, str(d)): km for v, d, km in _gold(con, """
        select v.vehicle_id, t.activity_date, t.gps_km
        from fct_vehicle_daily_telematics t join dim_vehicle v on v.vehicle_key = t.vehicle_key
        where t.gps_pings > 0""")}
    if set(got_km) != set(exp_km):
        failures.append(f"vehicle-day grain: gold {len(got_km)} rows, oracle {len(exp_km)}")
    km_err = max((abs(got_km[k] - exp_km[k]) for k in exp_km if k in got_km), default=0.0)
    if km_err > 0.002:  # gold rounds to 3 dp
        failures.append(f"vehicle-day GPS km differs from the oracle by up to {km_err:.4f} km")

    status = summarise_status(got)
    attempts_total = len(got) or 1
    result = {
        "stage": stage,
        "gold_pings": len(gold_ids),
        "expected_pings": len(exp_ids),
        "late_accepted_in_gold": late_ok_in_gold,
        "too_late_in_gold": len(too_late_in_gold),
        "delivery_attempts": len(got),
        "telematics_status": status,
        "gps_confirmed_rate": round(status.get("confirmed_stop", 0) / attempts_total, 4),
        "oracle_mismatches": len(mismatched),
        "vehicle_days": len(got_km),
        "max_km_error": round(km_err, 6),
        "failures": failures,
        "passed": not failures,
    }
    (lake / f"verify_stage{stage}.json").write_text(json.dumps(result, indent=2))
    if failures:
        raise AssertionError("; ".join(failures))
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan", help="build the synthetic GPS waves from the lakehouse bronze data")
    p_plan.add_argument("--lake", type=Path, default=Path("data/lakehouse"))
    p_wave = sub.add_parser("wave", help="publish one wave to Kafka and run the streaming job")
    p_wave.add_argument("--lake", type=Path, default=Path("data/lakehouse"))
    p_wave.add_argument("--n", type=int, required=True, choices=[1, 2, 3])
    p_wave.add_argument("--bootstrap", default="127.0.0.1:9092")
    p_wave.add_argument("--topic", default=TOPIC)
    p_ver = sub.add_parser("verify", help="check the dbt gold layer against the oracle")
    p_ver.add_argument("--lake", type=Path, default=Path("data/lakehouse"))
    p_ver.add_argument("--stage", type=int, required=True, choices=[1, 2, 3])
    p_ver.add_argument("--warehouse", type=Path, default=Path("data/lakehouse/warehouse.duckdb"))
    args = parser.parse_args(argv)

    if args.cmd == "plan":
        result = write_plan(args.lake, args.lake / "gps_plan")
        result = {k: v for k, v in result.items() if not k.endswith("_ids")}
    elif args.cmd == "wave":
        result = run_wave(args.lake, args.n, args.bootstrap, args.topic)
    else:
        result = verify(args.lake, args.stage, args.warehouse)
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
