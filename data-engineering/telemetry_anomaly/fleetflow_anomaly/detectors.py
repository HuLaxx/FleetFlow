"""Per-vehicle telemetry anomaly detectors (pure Python, no Spark).

The same functions run in three places, which is what makes the Spark job
checkable:

* inside Spark's ``applyInPandasWithState`` (one call per vehicle per micro-batch,
  state carried in the state store between batches),
* in the single-pass reference (``reference.py``) that the tests and the CI
  scenario compare Spark against, and
* in the threshold sweep of the evaluation.

Three anomaly types:

``gps_teleport``
    The fix implies a speed above ``teleport_kmh`` from the last accepted fix,
    after subtracting both fixes' reported accuracy radii. The fix is rejected
    (the anchor does not move), so the return to the true track does not raise a
    second alert. After ``max_rejects`` consecutive rejections the detector
    accepts the new position: a real relocation (a ferry, a tow truck, a GPS
    restart) must not alert forever.

``speed_spike``
    The reported speed disagrees with both the vehicle's own recent behaviour
    and its GPS track. An exponentially weighted mean and variance (EWMA,
    ``ewma_alpha``) give a z-score, and an alert needs ``speed >= spike_min_kmh``,
    ``z >= spike_z`` and a reported speed at least ``spike_margin_kmh`` above the
    speed implied by the distance travelled since the last accepted fix.
    ``spike_hard_kmh`` alerts on its own, including during the ``warmup``.
    Alerted values do not update the baseline, so one glitch does not mask the
    next. The track cross-check is what separates a sensor glitch from a vehicle
    joining a motorway: without it, the first design (z-score only) raised 34
    false alerts on a 60-vehicle, 120-minute synthetic development set (14
    motorway vehicles), because the baseline never caught up once the alerts
    stopped it learning.

``signal_lost``
    No fix for more than ``signal_lost_s``. Detected either by an event-time
    timeout while the vehicle is still silent (Spark ``GroupStateTimeout``) or,
    if that has not fired yet, when the next fix arrives. Both paths produce the
    same alert id, and the state remembers that the gap was reported, so it is
    reported once.

Order: events are processed per vehicle in log order (Kafka partition, offset;
the producer keys by vehicle, so one vehicle lives in one partition). A fix whose
event time is not after the last one seen is out of order or a duplicate: it is
counted and skipped, never used for kinematics. That rule depends only on log
order, not on where micro-batch boundaries fall, which is why the streaming
output can be compared exactly with a single pass over the same log.
"""
from __future__ import annotations

import math
import uuid
from dataclasses import astuple, dataclass, field, fields

EARTH_RADIUS_M = 6_371_008.8
ALERT_NS = uuid.UUID("2b8f7c1e-4d5a-4f0e-9c3b-7a6d5e4f3a21")

GPS_TELEPORT = "gps_teleport"
SPEED_SPIKE = "speed_spike"
SIGNAL_LOST = "signal_lost"
ANOMALY_TYPES = (GPS_TELEPORT, SPEED_SPIKE, SIGNAL_LOST)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True)
class DetectorConfig:
    teleport_kmh: float = 250.0
    max_rejects: int = 3
    spike_min_kmh: float = 100.0
    spike_hard_kmh: float = 160.0
    spike_z: float = 4.0
    spike_margin_kmh: float = 40.0
    ewma_alpha: float = 0.1
    warmup: int = 10
    min_std_kmh: float = 3.0
    signal_lost_s: float = 300.0

    @property
    def signal_lost_ms(self) -> int:
        return int(self.signal_lost_s * 1000)

    def replace(self, **changes) -> DetectorConfig:
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        values.update(changes)
        return DetectorConfig(**values)


@dataclass(frozen=True)
class Event:
    event_id: str
    vehicle_id: str
    event_ms: int
    lat: float
    lon: float
    speed_kmh: float | None = None
    accuracy_m: float | None = None


@dataclass(frozen=True)
class Alert:
    alert_id: str
    vehicle_id: str
    anomaly_type: str
    anchor_event_id: str
    anchor_event_ms: int
    observed_value: float | None
    threshold: float
    score: float
    # Detection metadata: depends on micro-batch timing, so not part of identity().
    detected_via: str = "data"
    detected_at_ms: int = 0

    def identity(self) -> tuple:
        """Everything that must not depend on how the stream was batched."""
        obs = None if self.observed_value is None or _isnan(self.observed_value) else round(self.observed_value, 6)
        return (
            self.alert_id, self.vehicle_id, self.anomaly_type, self.anchor_event_id,
            int(self.anchor_event_ms), obs, round(float(self.threshold), 6), round(float(self.score), 6),
        )


def alert_id(vehicle_id: str, anomaly_type: str, anchor_event_id: str) -> str:
    return str(uuid.uuid5(ALERT_NS, f"{vehicle_id}|{anomaly_type}|{anchor_event_id}"))


def _isnan(x) -> bool:
    try:
        return math.isnan(x)
    except TypeError:
        return False


def _num(x) -> float | None:
    if x is None or _isnan(x):
        return None
    return float(x)


@dataclass
class VehicleState:
    """Everything a vehicle's detectors remember between micro-batches.

    Kept to flat scalars so it maps one-to-one onto Spark's state schema
    (``stream.STATE_SCHEMA``); -1 and NaN are the "unset" sentinels.
    """

    seen_ms: int = -1
    seen_event_id: str = ""
    anchor_ms: int = -1
    anchor_lat: float = math.nan
    anchor_lon: float = math.nan
    anchor_acc: float = 0.0
    ewma_mean: float = 0.0
    ewma_var: float = 0.0
    n: int = 0
    rejects: int = 0
    lost_alerted_for: int = -1
    late: int = 0
    processed: int = 0
    alerts: int = field(default=0)

    def to_tuple(self) -> tuple:
        return astuple(self)

    @classmethod
    def from_tuple(cls, values) -> VehicleState:
        st = cls(*values)
        # Spark hands back numpy / Python numbers; normalise the ints.
        for name in ("seen_ms", "anchor_ms", "n", "rejects", "lost_alerted_for", "late", "processed", "alerts"):
            setattr(st, name, int(getattr(st, name)))
        st.seen_event_id = st.seen_event_id or ""
        return st


def _signal_lost(st: VehicleState, vehicle_id: str, cfg: DetectorConfig, via: str, at_ms: int) -> Alert:
    st.lost_alerted_for = st.seen_ms
    return Alert(
        alert_id=alert_id(vehicle_id, SIGNAL_LOST, st.seen_event_id),
        vehicle_id=vehicle_id,
        anomaly_type=SIGNAL_LOST,
        anchor_event_id=st.seen_event_id,
        anchor_event_ms=st.seen_ms,
        observed_value=None,
        threshold=cfg.signal_lost_s,
        score=0.0,
        detected_via=via,
        detected_at_ms=int(at_ms),
    )


def process_event(st: VehicleState, ev: Event, cfg: DetectorConfig) -> list[Alert]:
    """Advance one vehicle's state by one fix (in log order); return new alerts."""
    st.processed += 1
    if st.seen_ms >= 0 and ev.event_ms <= st.seen_ms:
        st.late += 1  # out of order or a duplicate: never used for kinematics
        return []

    alerts: list[Alert] = []

    # 1. Signal gap noticed on resume (unless the timeout already reported it).
    if st.seen_ms >= 0 and ev.event_ms - st.seen_ms > cfg.signal_lost_ms and st.lost_alerted_for != st.seen_ms:
        alerts.append(_signal_lost(st, ev.vehicle_id, cfg, "resume", ev.event_ms))

    # 2. Teleport: implied speed from the last accepted fix, minus both accuracy radii.
    acc = _num(ev.accuracy_m) or 0.0
    accept_position = True
    track_kmh = None  # speed implied by the GPS track (no accuracy allowance)
    if st.anchor_ms >= 0:
        dt_s = (ev.event_ms - st.anchor_ms) / 1000.0
        moved = haversine_m(st.anchor_lat, st.anchor_lon, ev.lat, ev.lon)
        track_kmh = moved / dt_s * 3.6
        implied_kmh = max(moved - (st.anchor_acc + acc), 0.0) / dt_s * 3.6
        if implied_kmh > cfg.teleport_kmh:
            st.rejects += 1
            if st.rejects >= cfg.max_rejects:
                st.rejects = 0  # consistent new position: accept it, stop alerting
            else:
                accept_position = False
                alerts.append(Alert(
                    alert_id=alert_id(ev.vehicle_id, GPS_TELEPORT, ev.event_id),
                    vehicle_id=ev.vehicle_id,
                    anomaly_type=GPS_TELEPORT,
                    anchor_event_id=ev.event_id,
                    anchor_event_ms=ev.event_ms,
                    observed_value=implied_kmh,
                    threshold=cfg.teleport_kmh,
                    score=implied_kmh / cfg.teleport_kmh,
                    detected_at_ms=ev.event_ms,
                ))
        else:
            st.rejects = 0
    if accept_position:
        st.anchor_ms, st.anchor_lat, st.anchor_lon, st.anchor_acc = ev.event_ms, ev.lat, ev.lon, acc

    # 3. Speed spike against the vehicle's own EWMA baseline.
    speed = _num(ev.speed_kmh)
    if speed is not None:
        z = 0.0
        if st.n >= cfg.warmup:
            std = max(math.sqrt(st.ewma_var), cfg.min_std_kmh)
            z = (speed - st.ewma_mean) / std
            off_track = track_kmh is None or not accept_position or speed - track_kmh >= cfg.spike_margin_kmh
            spike = speed >= cfg.spike_hard_kmh or (
                speed >= cfg.spike_min_kmh and z >= cfg.spike_z and off_track
            )
        else:
            spike = speed >= cfg.spike_hard_kmh
        if spike:
            alerts.append(Alert(
                alert_id=alert_id(ev.vehicle_id, SPEED_SPIKE, ev.event_id),
                vehicle_id=ev.vehicle_id,
                anomaly_type=SPEED_SPIKE,
                anchor_event_id=ev.event_id,
                anchor_event_ms=ev.event_ms,
                observed_value=speed,
                threshold=cfg.spike_min_kmh,
                score=z,
                detected_at_ms=ev.event_ms,
            ))
        elif st.n == 0:
            st.ewma_mean, st.ewma_var, st.n = speed, 0.0, 1
        else:
            diff = speed - st.ewma_mean
            incr = cfg.ewma_alpha * diff
            st.ewma_mean += incr
            st.ewma_var = (1 - cfg.ewma_alpha) * (st.ewma_var + diff * incr)
            st.n += 1

    st.seen_ms, st.seen_event_id = ev.event_ms, ev.event_id
    st.alerts += len(alerts)
    return alerts


def on_timeout(st: VehicleState, vehicle_id: str, cfg: DetectorConfig, watermark_ms: int) -> list[Alert]:
    """Called when the event-time timeout fires: the vehicle is still silent."""
    if st.seen_ms < 0 or st.lost_alerted_for == st.seen_ms:
        return []
    alert = _signal_lost(st, vehicle_id, cfg, "timeout", watermark_ms)
    st.alerts += 1
    return [alert]


def timeout_at(st: VehicleState, cfg: DetectorConfig) -> int | None:
    """Event time (ms) at which silence becomes ``signal_lost``; None once reported."""
    if st.seen_ms < 0 or st.lost_alerted_for == st.seen_ms:
        return None
    return st.seen_ms + cfg.signal_lost_ms
