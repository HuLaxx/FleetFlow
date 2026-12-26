"""Check the lake with delta-rs, a second Delta implementation that shares no code with Spark.

Reading the tables Spark wrote through an independent engine proves two things:
the tables are valid Delta (protocol, log, checkpoints) for any Delta reader, and
the contents match the oracle row for row. Each check returns a dict with
``name``, ``ok`` and ``detail`` so CI can print and post them.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from deltalake import DeltaTable

from fleetflow_delta.oracle import Expected, GoldRow, gold_rows

FLOAT_TOLERANCE = 1e-6


def table_rows(path: Path | str, version: int | None = None) -> list[dict]:
    table = DeltaTable(str(path), version=version) if version is not None else DeltaTable(str(path))
    return table.to_pyarrow_table().to_pylist()


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def normalise_silver(rows: list[dict]) -> list[dict]:
    return [{**r, "event_time": _utc(r["event_time"])} for r in rows]


def _same_float(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=0, abs_tol=FLOAT_TOLERANCE)


def gold_mismatches(actual: dict, expected: dict, limit: int = 5) -> list[str]:
    """Human-readable differences between two {(vehicle, hour): GoldRow} maps."""
    problems = []
    for key in sorted(set(actual) | set(expected), key=lambda k: (k[0], k[1])):
        a, e = actual.get(key), expected.get(key)
        if a is None or e is None:
            problems.append(f"{key[0][:8]}@{key[1]:%Y-%m-%d %H:00}: {'missing' if a is None else 'unexpected'}")
        else:
            for name in GoldRow.__dataclass_fields__:
                av, ev = getattr(a, name), getattr(e, name)
                same = _same_float(av, ev) if isinstance(ev, float) or isinstance(av, float) else av == ev
                if not same:
                    problems.append(f"{key[0][:8]}@{key[1]:%Y-%m-%d %H:00}: {name} {av!r} != {ev!r}")
        if len(problems) >= limit:
            break
    return problems


def read_gold(path: Path | str) -> dict:
    out = {}
    for r in table_rows(path):
        out[(r["vehicle_id"], _utc(r["hour_start"]))] = GoldRow(
            pings=r["pings"],
            avg_speed_kmh=r["avg_speed_kmh"],
            max_speed_kmh=r["max_speed_kmh"],
            moving_pings=r["moving_pings"],
            first_ping_at=_utc(r["first_ping_at"]),
            last_ping_at=_utc(r["last_ping_at"]),
            last_latitude=r["last_latitude"],
            last_longitude=r["last_longitude"],
        )
    return out


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def check_lake(root: Path | str, expected: Expected, *, gold_path: Path | str | None = None) -> list[dict]:
    """All delta-rs checks for a lake at ``root`` against the oracle."""
    root = Path(root)
    checks = []

    bronze = table_rows(root / "bronze")
    checks.append(_check(
        "bronze holds every produced record exactly once",
        len(bronze) == expected.bronze_rows,
        f"{len(bronze):,} rows, expected {expected.bronze_rows:,}",
    ))
    offsets = Counter((r["topic"], r["partition"], r["offset"]) for r in bronze)
    repeated = sum(1 for n in offsets.values() if n > 1)
    checks.append(_check("no Kafka offset is stored twice in bronze", repeated == 0,
                         f"{repeated} repeated (topic, partition, offset)"))

    silver = normalise_silver(table_rows(root / "silver"))
    ids = Counter(r["event_id"] for r in silver)
    dupes = sum(n - 1 for n in ids.values() if n > 1)
    missing = expected.silver_ids - set(ids)
    extra = set(ids) - expected.silver_ids
    checks.append(_check(
        "silver equals the oracle's accepted events, no duplicates",
        dupes == 0 and not missing and not extra,
        f"{len(silver):,} rows ({len(ids):,} ids), expected {len(expected.silver):,}; "
        f"{dupes} duplicates, {len(missing)} missing, {len(extra)} unexpected",
    ))
    field_errors = 0
    for row in silver:
        want = expected.silver.get(row["event_id"])
        if want and any(
            not (_same_float(row[k], v) if isinstance(v, float) else row[k] == v)
            for k, v in want.items()
        ):
            field_errors += 1
    checks.append(_check("every silver column matches the source event", field_errors == 0,
                         f"{field_errors} rows with a differing column"))

    reasons = Counter(r["rejection_reason"] for r in table_rows(root / "quarantine"))
    checks.append(_check(
        "quarantine reasons match the oracle",
        reasons == expected.quarantine_reasons,
        ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())) or "empty",
    ))

    gold = read_gold(gold_path or root / "gold" / "vehicle_hourly")
    from_oracle = gold_mismatches(gold, expected.gold)
    checks.append(_check(
        "gold equals the oracle's vehicle-hour aggregates",
        not from_oracle,
        f"{len(gold):,} rows, expected {len(expected.gold):,}" + (f"; {from_oracle}" if from_oracle else ""),
    ))
    from_silver = gold_mismatches(gold, gold_rows(silver))
    checks.append(_check(
        "gold equals an aggregate of silver recomputed outside Spark",
        not from_silver,
        "0 differing rows" if not from_silver else "; ".join(from_silver),
    ))

    history = DeltaTable(str(root / "silver")).history()
    operations = Counter(h.get("operation") for h in history)
    checks.append(_check(
        "silver's transaction log is readable by delta-rs",
        len(history) > 0,
        f"{len(history)} commits: " + ", ".join(f"{k} x{v}" for k, v in sorted(operations.items())),
    ))
    return checks
