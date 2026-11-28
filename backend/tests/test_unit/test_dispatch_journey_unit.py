"""Unit tests for the dispatch journey helpers (stdlib only, no database)."""

import math
from datetime import date, datetime

import pytest

from src.dispatch_journey.invariants import ExpectedOrder, ExpectedVehicle, check_route_plan
from src.dispatch_journey.scenario import build_scenario, order_payload
from src.dispatch_journey.stats import latency_summary, percentile


def _km(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin(math.radians(lat2 - lat1) / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 6371 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# -- percentiles ---------------------------------------------------------------


def test_nearest_rank_percentiles_on_1_to_100():
    values = list(range(1, 101))
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile(values, 99) == 99
    assert percentile(values, 100) == 100


def test_percentile_is_order_independent_and_never_interpolates():
    values = [30.0, 10.0, 20.0, 40.0]
    assert percentile(values, 50) == 20.0
    assert percentile(values, 95) == 40.0
    assert all(percentile(values, q) in values for q in (1, 25, 50, 75, 99))


def test_small_samples_report_max_as_p99():
    assert percentile([3.0, 1.0, 2.0], 99) == 3.0
    assert percentile([7.5], 50) == 7.5


@pytest.mark.parametrize("q", [0, -1, 100.1])
def test_percentile_rejects_out_of_range_q(q):
    with pytest.raises(ValueError):
        percentile([1.0], q)


def test_percentile_rejects_empty_sample():
    with pytest.raises(ValueError):
        percentile([], 50)


def test_latency_summary_fields_and_rounding():
    summary = latency_summary([1.004, 2.0, 3.0, 4.0])
    assert summary == {
        "n": 4,
        "min_ms": 1.0,
        "mean_ms": 2.5,
        "p50_ms": 2.0,
        "p95_ms": 4.0,
        "p99_ms": 4.0,
        "max_ms": 4.0,
    }
    assert latency_summary([]) == {"n": 0}


# -- scenario ------------------------------------------------------------------


def test_scenario_is_deterministic_per_seed():
    assert build_scenario(seed=7) == build_scenario(seed=7)
    assert build_scenario(seed=7).orders != build_scenario(seed=8).orders


def test_scenario_needs_several_vans_but_stays_feasible_by_capacity():
    scenario = build_scenario()
    assert len(scenario.depots) == 2
    for depot in scenario.depots:
        orders = scenario.orders_for(depot.key)
        vans = scenario.vehicles_for(depot.key)
        demand = sum(order.weight_kg for order in orders)
        assert len(orders) == 12 and len(vans) == 3
        assert demand > max(van.capacity_kg for van in vans)
        assert demand <= 0.75 * sum(van.capacity_kg for van in vans)
        assert all(order.weight_kg > 0 for order in orders)
        assert max(order.weight_kg for order in orders) < min(van.capacity_kg for van in vans)


def test_every_drop_is_nearest_to_its_own_depot():
    scenario = build_scenario()
    depots = {depot.key: depot for depot in scenario.depots}
    for order in scenario.orders:
        own = depots[order.depot_key]
        own_km = _km(order.latitude, order.longitude, own.latitude, own.longitude)
        assert own_km <= 6.0 + 1e-6
        for other in scenario.depots:
            if other.key != order.depot_key:
                other_km = _km(order.latitude, order.longitude, other.latitude, other.longitude)
                assert other_km > 10 * own_km


def test_windows_sit_inside_the_route_date():
    scenario = build_scenario(route_date=date(2031, 6, 1))
    for order in scenario.orders:
        assert order.window_start.date() == date(2031, 6, 1)
        assert order.window_start < order.window_end
        assert 6 <= order.window_start.hour and order.window_end.hour <= 22


def test_order_payload_lets_the_api_pick_the_depot():
    scenario = build_scenario()
    payload = order_payload(scenario.orders[0], scenario.route_date)
    assert "depot_id" not in payload
    assert payload["delivery_date"] == scenario.route_date.isoformat()
    assert payload["external_order_id"].startswith("synthetic-")
    assert datetime.fromisoformat(payload["time_window_start"]) == scenario.orders[0].window_start


def test_scenario_rejects_degenerate_sizes():
    with pytest.raises(ValueError):
        build_scenario(orders_per_depot=1)
    with pytest.raises(ValueError):
        build_scenario(vehicles_per_depot=1)


# -- plan invariants -----------------------------------------------------------

WINDOW = (datetime(2030, 3, 12, 8), datetime(2030, 3, 12, 12))
ORDERS = {
    "o1": ExpectedOrder(40.0, *WINDOW),
    "o2": ExpectedOrder(30.0, *WINDOW),
    "o3": ExpectedOrder(50.0, *WINDOW),
}
VANS = {"v1": ExpectedVehicle(100.0), "v2": ExpectedVehicle(60.0)}


def _stop(order_id, sequence, arrival="2030-03-12T09:00:00"):
    return {"order_id": order_id, "sequence": sequence, "planned_arrival": arrival}


def _valid_plan():
    return [
        {"vehicle_id": "v1", "stops": [_stop("o1", 1), _stop("o2", 2)]},
        {"vehicle_id": "v2", "stops": [_stop("o3", 1, datetime(2030, 3, 12, 11))]},
    ]


def test_valid_plan_has_no_violations():
    assert check_route_plan(_valid_plan(), ORDERS, VANS) == []


def test_timezone_aware_arrivals_are_compared_in_utc():
    plan = _valid_plan()
    plan[0]["stops"][0]["planned_arrival"] = "2030-03-12T10:30:00+01:00"  # 09:30 UTC
    assert check_route_plan(plan, ORDERS, VANS) == []
    plan[0]["stops"][0]["planned_arrival"] = "2030-03-12T07:30:00-05:00"  # 12:30 UTC
    assert any("outside" in v for v in check_route_plan(plan, ORDERS, VANS))


def test_detects_missed_and_repeated_orders():
    plan = _valid_plan()
    plan[1]["stops"] = [_stop("o1", 1)]
    found = check_route_plan(plan, ORDERS, VANS)
    assert "order o1 visited 2 times" in found
    assert "order o3 visited 0 times" in found


def test_detects_capacity_breach():
    plan = _valid_plan()
    plan[1]["stops"] = [_stop("o3", 1), _stop("o2", 2)]
    plan[0]["stops"] = [_stop("o1", 1)]
    found = check_route_plan(plan, ORDERS, VANS)
    assert found == ["vehicle v2 load 80.00 kg exceeds 60.00 kg"]


def test_detects_window_violation():
    plan = _valid_plan()
    plan[0]["stops"][1]["planned_arrival"] = "2030-03-12T12:00:01"
    found = check_route_plan(plan, ORDERS, VANS)
    assert len(found) == 1 and found[0].startswith("order o2 arrival")


def test_detects_unknown_reused_vehicle_and_bad_sequence():
    plan = _valid_plan()
    plan[1]["vehicle_id"] = "v1"
    found = check_route_plan(plan, ORDERS, VANS)
    assert "vehicle v1 is used by 2 routes" in found

    plan = _valid_plan()
    plan[1]["vehicle_id"] = "stranger"
    assert "route uses vehicle stranger outside the depot fleet" in check_route_plan(
        plan, ORDERS, VANS
    )

    plan = _valid_plan()
    plan[0]["stops"][1]["sequence"] = 3
    assert any("non-contiguous" in v for v in check_route_plan(plan, ORDERS, VANS))


def test_detects_unexpected_order_and_empty_route():
    plan = _valid_plan()
    plan[0]["stops"].append(_stop("intruder", 3))
    plan.append({"vehicle_id": "v3", "stops": []})
    found = check_route_plan(plan, ORDERS, {**VANS, "v3": ExpectedVehicle(10.0)})
    assert "vehicle v1 visits unexpected order intruder" in found
    assert "vehicle v3 has an empty route" in found


# -- markdown report -----------------------------------------------------------


def test_markdown_report_states_result_latency_and_strategy_trade_off():
    from src.dispatch_journey.report import render_markdown

    report = {
        "passed": False,
        "error": "plan_routes: glasgow -> HTTP 500",
        "violations": ["glasgow: order x visited 0 times"],
        "steps": [{"step": "create_order", "ok": True, "detail": ""}],
        "scenario": {
            "seed": 1,
            "route_date": "2030-03-12",
            "depots": 2,
            "vehicles": 6,
            "orders": 24,
        },
        "latency": {"get_route": latency_summary([1.0, 2.0, 3.0])},
        "plans": {
            "glasgow": {
                "preview": {
                    "local_optimum": {
                        "routes": 2,
                        "distance_km": 41.2,
                        "solver": {"time_limit_ms": 2000, "solve_ms": 12.5},
                    }
                }
            }
        },
        "load": {
            "endpoint": "GET /api/v1/routes/{id}",
            "requests": 10,
            "concurrency": 2,
            "failures": 0,
            "throughput_rps": 99.0,
            "latency": latency_summary([5.0, 6.0]),
        },
    }
    text = render_markdown(report, conditions="unit test")
    assert "**Result:** FAILED - 1 checks passed, 1 plan violations." in text
    assert "| `get_route` | 3 | 2.0 | 3.0 | 3.0 | 3.0 |" in text
    assert "| glasgow | local_optimum | 2000 | 12.5 | 2 | 41.2 |" in text
    assert "99.0 req/s" in text and "Conditions: unit test" in text
    assert "order x visited 0 times" in text and "HTTP 500" in text
