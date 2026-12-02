"""Pure-Python tests for the stream-to-lakehouse plan and its oracle (no Spark, no Kafka).

The full path (Kafka -> Spark -> dbt -> verify) runs in the
`Stream to lakehouse` workflow; these tests pin down the rules it relies on.
"""
import csv
import json
from datetime import date, datetime, timedelta

import pytest

from streaming.stream_to_lakehouse import (
    MATCH_WINDOW_S,
    STOP_WINDOW_S,
    Attempt,
    Ping,
    expected_delivery_telematics,
    expected_vehicle_day_km,
    haversine_km,
    plan,
    verify,
    write_plan,
)

WATERMARK_S = 600  # gps_structured_stream.WATERMARK, kept in sync by test below
T = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture(scope="module")
def lake(tmp_path_factory):
    pytest.importorskip("pandas")
    from lakehouse.generate import generate

    root = tmp_path_factory.mktemp("lake")
    generate(root, date(2026, 1, 1), days=3, orders_per_day=150, seed=11, defect_rate=0.02)
    return root


@pytest.fixture(scope="module")
def the_plan(lake):
    return plan(lake)


def ping(eid, vehicle, seconds, speed=30.0, lat=55.86, lon=-4.25):
    return Ping(eid, vehicle, "d", T + timedelta(seconds=seconds), lat, lon, speed)


# ------------------------------------------------------------------ oracle rules

def test_match_window_is_inclusive_and_per_vehicle():
    a = Attempt("A", "V1", "d", T)
    pings = [ping("p1", "V1", MATCH_WINDOW_S), ping("p2", "V1", -MATCH_WINDOW_S - 1),
             ping("p3", "V2", 0, speed=0.0)]
    row = expected_delivery_telematics([a], pings)["A"]
    assert row == {"gps_pings_in_window": 1, "nearest_ping_offset_s": MATCH_WINDOW_S,
                   "stop_ping_offset_s": None, "telematics_status": "gps_no_stop"}


def test_stop_needs_low_speed_inside_the_stop_window():
    a = Attempt("A", "V1", "d", T)
    assert expected_delivery_telematics([a], [ping("p", "V1", STOP_WINDOW_S, speed=4.9)])["A"][
        "telematics_status"] == "confirmed_stop"
    assert expected_delivery_telematics([a], [ping("p", "V1", STOP_WINDOW_S + 1, speed=0.0)])["A"][
        "telematics_status"] == "gps_no_stop"
    assert expected_delivery_telematics([a], [ping("p", "V1", 10, speed=5.0)])["A"][
        "telematics_status"] == "gps_no_stop"
    assert expected_delivery_telematics([a], [])["A"]["telematics_status"] == "no_gps"


def test_haversine_matches_known_distance():
    glasgow_edinburgh = haversine_km(55.8642, -4.2518, 55.9533, -3.1883)
    assert 66 < glasgow_edinburgh < 68
    assert haversine_km(55.0, -4.0, 55.0, -4.0) == 0
    assert haversine_km(1, 2, 3, 4) == pytest.approx(haversine_km(3, 4, 1, 2))


def test_vehicle_day_km_sums_consecutive_legs_per_day():
    ps = [ping("b", "V1", 60, lat=55.0, lon=-4.0), ping("a", "V1", 0, lat=55.0, lon=-4.1),
          ping("c", "V1", 120, lat=55.1, lon=-4.0), ping("next-day", "V1", 86400, lat=50.0, lon=0.0)]
    km = expected_vehicle_day_km(ps)
    leg1 = haversine_km(55.0, -4.1, 55.0, -4.0)
    leg2 = haversine_km(55.0, -4.0, 55.1, -4.0)
    assert km[("V1", "2026-01-01")] == pytest.approx(leg1 + leg2)
    assert km[("V1", "2026-01-02")] == 0


# ------------------------------------------------------------------------- plan

def test_plan_is_deterministic(lake, the_plan):
    again = plan(lake)
    assert again["waves"] == the_plan["waves"]
    assert again["expected"] == the_plan["expected"]


def test_waves_exercise_the_stream_guarantees(the_plan):
    accepted = the_plan["accepted_pings"]
    exp = the_plan["expected"]
    cutoff = datetime.fromisoformat(exp["wave1_cutoff"])
    late_ok = set(the_plan["late_ok_ids"])
    wave1 = [p for p in accepted if p.event_time < cutoff and p.event_id not in late_ok]
    w1_max = max(p.event_time for p in wave1)
    watermark = w1_max - timedelta(seconds=WATERMARK_S)

    late = [p for p in accepted if p.event_id in late_ok]
    assert len(late) == exp["wave2"]["late_accepted"] == 20
    # Late but accepted: behind the wave-1 maximum, yet comfortably inside the watermark.
    assert all(watermark + timedelta(seconds=60) < p.event_time < w1_max for p in late)

    wave2 = [json.loads(json.dumps(e)) for e in the_plan["waves"][2]]
    too_late = [e for e in wave2 if e.get("event_id") in set(the_plan["too_late_ids"])]
    assert len(too_late) == exp["wave2"]["too_late_dropped"] == 15
    assert all(datetime.fromisoformat(e["timestamp"]).replace(tzinfo=None) < watermark - timedelta(hours=1)
               for e in too_late)

    # Replays and in-batch duplicates reuse ids; accepted ids are unique.
    ids = [p.event_id for p in accepted]
    assert len(ids) == len(set(ids))
    wave1_ids = [e.get("event_id") for e in the_plan["waves"][1] if e.get("schema_version") == 1]
    assert len(wave1_ids) > len(set(wave1_ids))
    replayed = [e["event_id"] for e in wave2 if e.get("event_id") in {p.event_id for p in wave1}]
    assert len(replayed) == exp["wave2"]["replays"] == 30

    assert exp["wave1"]["silver_total"] == len(wave1)
    assert exp["wave3"]["published"] == 0 and the_plan["waves"][3] == []


def test_every_valid_event_meets_the_v1_contract(the_plan):
    invalid = 0
    for events in the_plan["waves"].values():
        for e in events:
            ok = (e.get("schema_version") == 1 and e.get("event_id")
                  and e["timestamp"].endswith("+00:00") and abs(e["location"]["latitude"]) <= 90)
            invalid += not ok
    assert invalid == the_plan["expected"]["wave3"]["quarantine_total"] == 20


def test_telematics_mix_covers_all_three_outcomes(lake, the_plan):
    from streaming.stream_to_lakehouse import read_lakehouse_bronze

    attempts, _ = read_lakehouse_bronze(lake)
    rows = expected_delivery_telematics(attempts, the_plan["accepted_pings"])
    share = {s: sum(r["telematics_status"] == s for r in rows.values()) / len(rows)
             for s in ("no_gps", "gps_no_stop", "confirmed_stop")}
    assert all(v > 0.03 for v in share.values()), share
    assert share["confirmed_stop"] > 0.6
    for r in rows.values():
        if r["telematics_status"] == "confirmed_stop":
            assert r["stop_ping_offset_s"] <= STOP_WINDOW_S


def test_write_plan_round_trips(lake, tmp_path):
    manifest = write_plan(lake, tmp_path)
    assert (tmp_path / "wave3.jsonl").read_text() == ""
    with open(tmp_path / "accepted_pings.csv", newline="") as fh:
        rows = [Ping.from_row(r) for r in csv.DictReader(fh)]
    assert len(rows) == manifest["wave2"]["silver_total"]
    assert rows[0].event_time.microsecond == 0


def test_watermark_constant_matches_the_streaming_job():
    pytest.importorskip("pyspark")
    from streaming.gps_structured_stream import WATERMARK

    assert WATERMARK == f"{WATERMARK_S // 60} minutes"


# ----------------------------------------------------------------------- verify

def _fake_warehouse(path, lake, the_plan, *, tamper=None):
    """A DuckDB file shaped like the dbt gold tables, filled from the oracle itself."""
    duckdb = pytest.importorskip("duckdb")
    from streaming.stream_to_lakehouse import read_lakehouse_bronze

    attempts, _ = read_lakehouse_bronze(lake)
    pings = the_plan["accepted_pings"]
    tele = expected_delivery_telematics(attempts, pings)
    km = expected_vehicle_day_km(pings)
    con = duckdb.connect(str(path))
    con.execute("create table dim_vehicle (vehicle_key varchar, vehicle_id varchar)")
    con.executemany("insert into dim_vehicle values (?, ?)", [(v, v) for v in {a.vehicle_id for a in attempts}])
    con.execute("create table fct_deliveries (event_id varchar, vehicle_key varchar, attempted_at timestamp)")
    con.executemany("insert into fct_deliveries values (?, ?, ?)",
                    [(a.event_id, a.vehicle_id, a.attempted_at) for a in attempts])
    con.execute("create table fct_gps_pings (event_id varchar)")
    ids = [p.event_id for p in pings]
    if tamper == "duplicate":
        ids.append(ids[0])
    con.executemany("insert into fct_gps_pings values (?)", [(i,) for i in ids])
    con.execute("""create table fct_delivery_telematics (event_id varchar, gps_pings_in_window integer,
                   nearest_ping_offset_s integer, stop_ping_offset_s integer, telematics_status varchar)""")
    rows = [(k, r["gps_pings_in_window"], r["nearest_ping_offset_s"], r["stop_ping_offset_s"],
             r["telematics_status"]) for k, r in tele.items()]
    if tamper == "status":
        k, n, near, stop, _ = rows[0]
        rows[0] = (k, n, near, stop, "made_up")
    con.executemany("insert into fct_delivery_telematics values (?, ?, ?, ?, ?)", rows)
    con.execute("""create table fct_vehicle_daily_telematics (vehicle_key varchar, activity_date date,
                   gps_pings integer, gps_km double)""")
    con.executemany("insert into fct_vehicle_daily_telematics values (?, ?, 1, ?)",
                    [(v, d, round(x, 3)) for (v, d), x in km.items()])
    con.close()


@pytest.mark.parametrize("tamper", [None, "duplicate", "status"])
def test_verify_accepts_matching_gold_and_rejects_tampering(lake, the_plan, tmp_path, tamper):
    write_plan(lake, lake / "gps_plan")
    db = tmp_path / f"wh_{tamper}.duckdb"
    _fake_warehouse(db, lake, the_plan, tamper=tamper)
    if tamper is None:
        result = verify(lake, 2, db)
        assert result["passed"] and result["oracle_mismatches"] == 0
        assert result["late_accepted_in_gold"] == 20 and result["too_late_in_gold"] == 0
    else:
        with pytest.raises(AssertionError):
            verify(lake, 2, db)


def test_report_includes_log_tails_only_on_failure(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "render_report", Path(__file__).resolve().parents[1] / "ci" / "render_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "wave1_dbt.log").write_text(
        "boom\n\x1b[0m20:47:20  Done. PASS=40 WARN=0 ERROR=1 SKIP=2 NO-OP=0 REUSED=0 TOTAL=43\n")
    (logs / "pytest.log").write_text(
        "data-engineering/streaming/stream_to_lakehouse.py   252   50   80%\n"
        "data-engineering/streaming/tests/test_stream_to_lakehouse.py   151   0   100%\n"
        "==== 18 passed in 25.69s ====\n")
    (tmp_path / "stream_wave1.json").write_text(json.dumps(
        {"published": 10, "silver_rows_total": 8, "quarantine_rows_total": 2, "stream_seconds": 3.1}))
    (tmp_path / "verify_stage1.json").write_text(json.dumps(
        {"gold_pings": 8, "expected_pings": 8, "late_accepted_in_gold": 0, "too_late_in_gold": 0,
         "oracle_mismatches": 0, "failures": ["example failure"]}))
    monkeypatch.setenv("JOB_STATUS", "failure")
    text = mod.render(tmp_path, logs)
    assert "| 1 | 10 | 8 | 2 | 8 | 8 | 0 | 0 | 0 | 3.1 | PASS=40 WARN=0 ERROR=1 SKIP=2 TOTAL=43 |" in text
    assert "18 passed in 25.69s" in text and "coverage 80%" in text
    assert "example failure" in text and "wave1_dbt.log (last 60 lines)" in text and "boom" in text
    monkeypatch.setenv("JOB_STATUS", "success")
    assert "last 60 lines" not in mod.render(tmp_path, logs)
