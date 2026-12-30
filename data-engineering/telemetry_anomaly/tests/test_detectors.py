import math

import numpy as np
import pytest

from fleetflow_anomaly.detectors import (
    GPS_TELEPORT,
    SIGNAL_LOST,
    SPEED_SPIKE,
    Alert,
    DetectorConfig,
    Event,
    VehicleState,
    alert_id,
    haversine_m,
    on_timeout,
    process_event,
    timeout_at,
)
from fleetflow_anomaly.synthetic import _offset

CFG = DetectorConfig()
V = "vehicle-1"
LAT0, LON0 = 55.86, -4.25


def track(n, *, kmh=36.0, start_ms=0, step_s=30, speeds=None, acc=5.0, bearing=90.0):
    """A straight drive at `kmh` with fixes every `step_s` (speed reports may differ from the track)."""
    out, lat, lon = [], LAT0, LON0
    for i in range(n):
        if i:
            lat, lon = _offset(lat, lon, kmh / 3.6 * step_s, bearing)
        rep = speeds[i] if speeds is not None else kmh
        out.append(Event(f"e{start_ms + i}", V, start_ms + i * step_s * 1000, lat, lon, rep, acc))
    return out


def feed(events, st=None, cfg=CFG):
    st = st or VehicleState()
    alerts = []
    for ev in events:
        alerts += process_event(st, ev, cfg)
    return st, alerts


def moved(ev, metres, bearing=0.0, **changes):
    lat, lon = _offset(ev.lat, ev.lon, metres, bearing)
    return Event(changes.get("event_id", ev.event_id), V, changes.get("event_ms", ev.event_ms), lat, lon,
                 changes.get("speed_kmh", ev.speed_kmh), changes.get("accuracy_m", ev.accuracy_m))


def test_haversine_one_degree_of_latitude():
    assert haversine_m(55.0, -4.0, 56.0, -4.0) == pytest.approx(111_195, rel=1e-3)
    assert haversine_m(LAT0, LON0, LAT0, LON0) == 0.0


def test_clean_drive_raises_nothing():
    st, alerts = feed(track(60))
    assert alerts == [] and st.n == 60 and st.late == 0


def test_teleport_alerts_once_and_does_not_move_the_anchor():
    evs = track(20)
    evs[12] = moved(evs[12], 15_000)
    st, alerts = feed(evs)
    assert [a.anomaly_type for a in alerts] == [GPS_TELEPORT]
    assert alerts[0].anchor_event_id == "e12" and alerts[0].observed_value > 1_000
    # The fix after the jump is compared with fix 11, so the return to the track is clean.
    assert st.anchor_ms == evs[-1].event_ms and st.rejects == 0


def test_jump_within_the_reported_accuracy_is_not_a_teleport():
    evs = track(15)
    evs[12] = moved(evs[12], 1_500, accuracy_m=1_000.0)
    _, alerts = feed(evs)
    assert alerts == []


def test_real_relocation_is_accepted_after_max_rejects():
    evs = track(20)
    # From fix 12 on, the vehicle is 30 km away for good (e.g. a GPS restart).
    evs = evs[:12] + [moved(e, 30_000) for e in evs[12:]]
    st, alerts = feed(evs)
    assert [a.anchor_event_id for a in alerts] == ["e12", "e13"]  # max_rejects=3: 2 alerts, then accepted
    assert st.rejects == 0


def test_speed_glitch_alerts_without_moving_the_baseline():
    speeds = [36.0] * 30
    speeds[20] = 150.0
    st_before, _ = feed(track(20, speeds=speeds[:20]))
    mean_before = st_before.ewma_mean
    st, alerts = feed(track(30, speeds=speeds))
    assert [(a.anomaly_type, a.anchor_event_id) for a in alerts] == [(SPEED_SPIKE, "e20")]
    assert alerts[0].score > CFG.spike_z
    assert st.ewma_mean == pytest.approx(mean_before, abs=1e-9)
    assert st.n == 29  # the glitch never entered the baseline


def test_warmup_only_alerts_above_the_hard_limit():
    speeds = [36.0] * 8
    speeds[3], speeds[5] = 140.0, 170.0
    _, alerts = feed(track(8, speeds=speeds))
    assert [a.anchor_event_id for a in alerts] == ["e5"]


def test_motorway_ramp_on_a_consistent_track_is_not_a_spike():
    speeds = [35.0] * 15 + [70, 100, 110, 112, 113, 112, 111, 110, 112, 111]
    evs, lat, lon = [], LAT0, LON0
    for i, s in enumerate(speeds):
        if i:
            lat, lon = _offset(lat, lon, (speeds[i - 1] + s) / 2 / 3.6 * 30, 45.0)
        evs.append(Event(f"e{i}", V, i * 30_000, lat, lon, float(s), 5.0))
    _, alerts = feed(evs)
    assert alerts == []
    # The first design (z-score only, no track cross-check) flags the whole motorway stretch.
    _, naive = feed(evs, cfg=CFG.replace(spike_margin_kmh=-1_000.0))
    assert len(naive) >= 5 and {a.anomaly_type for a in naive} == {SPEED_SPIKE}


def test_out_of_order_and_duplicate_fixes_are_counted_and_ignored():
    evs = track(20)
    stream = evs[:10] + [evs[11], evs[10], evs[11]] + evs[12:]  # 10 arrives late, 11 is replayed
    st, alerts = feed(stream)
    assert alerts == [] and st.late == 2 and st.processed == 21


def test_null_speed_skips_the_spike_detector_only():
    evs = track(15)
    evs[12] = Event("e12", V, evs[12].event_ms, evs[12].lat, evs[12].lon, None, None)
    st, alerts = feed(evs)
    assert alerts == [] and st.n == 14 and st.anchor_ms == evs[-1].event_ms


def test_gap_is_reported_on_resume():
    evs = track(10) + track(5, start_ms=10 * 30_000 + 600_000)  # 10.5 minutes of silence
    _, alerts = feed(evs)
    assert [(a.anomaly_type, a.anchor_event_id, a.detected_via) for a in alerts] == [(SIGNAL_LOST, "e9", "resume")]


def test_gap_just_under_the_threshold_is_quiet():
    evs = track(10) + track(5, start_ms=9 * 30_000 + 299_000)
    _, alerts = feed(evs)
    assert alerts == []


def test_timeout_then_resume_reports_the_gap_once_with_the_same_id():
    st, _ = feed(track(10))
    due = timeout_at(st, CFG)
    assert due == 9 * 30_000 + CFG.signal_lost_ms
    timed = on_timeout(st, V, CFG, watermark_ms=due + 1)
    assert [(a.detected_via, a.detected_at_ms) for a in timed] == [("timeout", due + 1)]
    assert timeout_at(st, CFG) is None and on_timeout(st, V, CFG, due + 2) == []
    _, resumed = feed(track(3, start_ms=10 * 30_000 + 900_000), st)
    assert resumed == []
    # Had the timeout not fired, the resume path would have produced the same identity.
    st2, _ = feed(track(10))
    _, via_resume = feed(track(3, start_ms=10 * 30_000 + 900_000), st2)
    assert via_resume[0].identity() == timed[0].identity()
    assert via_resume[0].alert_id == alert_id(V, SIGNAL_LOST, "e9")


def test_timeout_on_an_empty_state_is_a_no_op():
    assert on_timeout(VehicleState(), V, CFG, 1) == [] and timeout_at(VehicleState(), CFG) is None


def test_state_round_trips_through_a_tuple_with_numpy_numbers():
    st, _ = feed(track(25))
    raw = tuple(np.int64(x) if isinstance(x, int) else x for x in st.to_tuple())
    back = VehicleState.from_tuple(raw)
    assert back == st and isinstance(back.seen_ms, int)
    fresh = VehicleState()
    assert math.isnan(VehicleState.from_tuple(fresh.to_tuple()).anchor_lat)


def test_identity_ignores_detection_metadata_and_rounds_floats():
    a = Alert("id", V, SPEED_SPIKE, "e1", 1, 150.00000001, 100.0, 5.0, "data", 1)
    b = Alert("id", V, SPEED_SPIKE, "e1", 1, 150.0, 100.0, 5.0, "timeout", 999)
    assert a.identity() == b.identity()
    c = Alert("id", V, SIGNAL_LOST, "e1", 1, float("nan"), 300.0, 0.0)
    assert c.identity()[5] is None


def test_alert_ids_are_deterministic_and_type_specific():
    assert alert_id(V, GPS_TELEPORT, "e1") == alert_id(V, GPS_TELEPORT, "e1")
    assert alert_id(V, GPS_TELEPORT, "e1") != alert_id(V, SPEED_SPIKE, "e1")


def test_config_replace_keeps_other_fields():
    cfg = CFG.replace(teleport_kmh=300.0)
    assert cfg.teleport_kmh == 300.0 and cfg.spike_z == CFG.spike_z and cfg.signal_lost_ms == 300_000
