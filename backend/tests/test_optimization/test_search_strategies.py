"""Real OR-Tools runs of both search strategies on the synthetic journey scenario."""

import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip("ortools")

from src.dispatch_journey.invariants import (  # noqa: E402
    ExpectedOrder,
    ExpectedVehicle,
    check_route_plan,
)
from src.dispatch_journey.scenario import build_scenario  # noqa: E402
from src.optimization.route_optimizer import VehicleRoutingOptimizer  # noqa: E402


def _inputs(depot_key="glasgow"):
    scenario = build_scenario()
    spec = next(depot for depot in scenario.depots if depot.key == depot_key)
    depot = SimpleNamespace(
        id=uuid4(),
        latitude=spec.latitude,
        longitude=spec.longitude,
        operating_hours_start=None,
        operating_hours_end=None,
    )
    vehicles = [
        SimpleNamespace(id=uuid4(), current_driver_id=uuid4(), capacity_kg=van.capacity_kg)
        for van in scenario.vehicles_for(depot_key)
    ]
    orders = [
        SimpleNamespace(
            id=uuid4(),
            customer=SimpleNamespace(
                latitude=order.latitude, longitude=order.longitude, address=order.key
            ),
            total_weight_kg=order.weight_kg,
            service_time_minutes=5,
            time_window_start=order.window_start,
            time_window_end=order.window_end,
        )
        for order in scenario.orders_for(depot_key)
    ]
    expected = {
        str(order.id): ExpectedOrder(
            float(order.total_weight_kg), order.time_window_start, order.time_window_end
        )
        for order in orders
    }
    vans = {str(vehicle.id): ExpectedVehicle(float(vehicle.capacity_kg)) for vehicle in vehicles}
    return scenario, depot, vehicles, orders, expected, vans


def _as_plan(routes):
    return [
        {
            "vehicle_id": str(route["vehicle_id"]),
            "stops": [
                {
                    "order_id": str(stop["order_id"]),
                    "sequence": stop["sequence"],
                    "planned_arrival": stop["planned_arrival"],
                }
                for stop in route["stops"]
            ],
        }
        for route in routes
    ]


@pytest.mark.parametrize("strategy", ["guided_local_search", "local_optimum"])
def test_both_strategies_return_feasible_multi_vehicle_plans(strategy):
    scenario, depot, vehicles, orders, expected, vans = _inputs()
    routes = VehicleRoutingOptimizer(planning_time_limit_sec=1, strategy=strategy).optimize(
        orders, vehicles, depot, scenario.route_date
    )
    assert check_route_plan(_as_plan(routes), expected, vans) == []
    # Demand exceeds the largest van, so a single-route plan would be infeasible.
    assert len(routes) >= 2


def test_local_optimum_stops_early_while_guided_search_uses_its_budget():
    scenario, depot, vehicles, orders, _, _ = _inputs()

    started = time.perf_counter()
    VehicleRoutingOptimizer(planning_time_limit_sec=3, strategy="local_optimum").optimize(
        orders, vehicles, depot, scenario.route_date
    )
    local_s = time.perf_counter() - started

    started = time.perf_counter()
    VehicleRoutingOptimizer(planning_time_limit_sec=1, strategy="guided_local_search").optimize(
        orders, vehicles, depot, scenario.route_date
    )
    guided_s = time.perf_counter() - started

    # Greedy descent terminates at its first local optimum well inside 3 s;
    # guided local search keeps searching until (close to) its 1 s limit.
    assert local_s < 2.0
    assert guided_s >= 0.8


def test_sub_second_budgets_are_honoured():
    scenario, depot, vehicles, orders, expected, vans = _inputs("edinburgh")
    started = time.perf_counter()
    routes = VehicleRoutingOptimizer(planning_time_limit_sec=0.25).optimize(
        orders, vehicles, depot, scenario.route_date
    )
    assert time.perf_counter() - started < 1.5
    assert check_route_plan(_as_plan(routes), expected, vans) == []


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"strategy": "simulated_annealing"}, "Unknown search strategy"),
        ({"planning_time_limit_sec": 0}, "must be positive"),
    ],
)
def test_invalid_solver_configuration_is_rejected(kwargs, message):
    with pytest.raises(ValueError, match=message):
        VehicleRoutingOptimizer(**kwargs)
