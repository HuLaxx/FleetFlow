"""The synthetic event waves the scenario publishes (pure Python, no Spark)."""
from __future__ import annotations

from streaming.synthetic_gps import gps_event, invalid_events


def contract_violations(start: int) -> list[dict]:
    """60 invalid events: 10 of each contract reason."""
    out = invalid_events(start, 40)  # schema_version, latitude, no offset, no event_id
    for k in range(10):
        e = gps_event(start + 100 + k, 7)
        e["speed_kmh"] = -5.0
        out.append(e)
    for k in range(10):
        e = gps_event(start + 200 + k, 8)
        e["vehicle_id"] = None
        out.append(e)
    return out


# Each wave spans less than ALLOWED_LATENESS (2 h), so no event's lateness verdict
# depends on how Spark cuts the wave into micro-batches (the oracle checks this).


def wave_one() -> list[dict]:
    events = [gps_event(i, i * 0.03) for i in range(3000)]           # 08:00-09:30
    events += [gps_event(i, i * 0.03) for i in range(0, 3000, 10)]   # 300 duplicates
    return events + contract_violations(50_000)


def wave_two() -> list[dict]:
    # Out-of-order events go first, so the first (crashed) batch has quarantine rows.
    events = [gps_event(30_000 + k, -240 + k) for k in range(25)]        # too late: 04:00
    events += [gps_event(20_000 + k, k * 0.5) for k in range(60)]        # late: 08:00-08:30
    events += [gps_event(10_000 + k, 90 + k * 0.05) for k in range(500)]   # 09:30-09:55
    events += [gps_event(i, i * 0.03) for i in range(2950, 3000)]         # replays of wave 1
    return events
