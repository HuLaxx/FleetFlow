"""Independent checks of a route plan returned by the dispatch API.

These deliberately do not reuse the API's own validation code: they re-derive
feasibility from the scenario that was submitted, so a bug in the server-side
checks cannot hide itself.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class ExpectedOrder:
    weight_kg: float
    window_start: datetime
    window_end: datetime


@dataclass(frozen=True)
class ExpectedVehicle:
    capacity_kg: float


def _parse_time(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value))
    # The API stores and returns naive UTC; compare like with like.
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def check_route_plan(
    routes: Sequence[Mapping[str, Any]],
    expected_orders: Mapping[str, ExpectedOrder],
    vehicles: Mapping[str, ExpectedVehicle],
) -> list[str]:
    """Return human-readable violations; an empty list means the plan is valid.

    ``routes`` items need ``vehicle_id`` and ``stops``; each stop needs
    ``order_id``, ``sequence`` and ``planned_arrival``. Checks:

    * every expected order is visited exactly once and nothing else is visited;
    * each vehicle is used at most once and belongs to the depot's fleet;
    * stop sequences are contiguous from 1;
    * planned arrivals fall inside each order's delivery window;
    * route load does not exceed the vehicle's capacity.
    """
    violations: list[str] = []
    visits: Counter[str] = Counter()
    vehicle_use: Counter[str] = Counter()

    for route in routes:
        vehicle_id = str(route.get("vehicle_id"))
        vehicle_use[vehicle_id] += 1
        vehicle = vehicles.get(vehicle_id)
        if vehicle is None:
            violations.append(f"route uses vehicle {vehicle_id} outside the depot fleet")
        stops = list(route.get("stops") or [])
        if not stops:
            violations.append(f"vehicle {vehicle_id} has an empty route")
            continue

        sequences = [stop.get("sequence") for stop in stops]
        if sequences != list(range(1, len(stops) + 1)):
            violations.append(f"vehicle {vehicle_id} has non-contiguous sequence {sequences}")

        load = 0.0
        for stop in stops:
            order_id = str(stop.get("order_id"))
            visits[order_id] += 1
            order = expected_orders.get(order_id)
            if order is None:
                violations.append(f"vehicle {vehicle_id} visits unexpected order {order_id}")
                continue
            load += order.weight_kg
            arrival = _parse_time(stop.get("planned_arrival"))
            if not order.window_start <= arrival <= order.window_end:
                violations.append(
                    f"order {order_id} arrival {arrival.isoformat()} outside "
                    f"{order.window_start.isoformat()}..{order.window_end.isoformat()}"
                )
        # Small tolerance: weights travel as decimals with 2 places.
        if vehicle is not None and load > vehicle.capacity_kg + 1e-6:
            violations.append(
                f"vehicle {vehicle_id} load {load:.2f} kg exceeds {vehicle.capacity_kg:.2f} kg"
            )

    for vehicle_id, count in vehicle_use.items():
        if count > 1:
            violations.append(f"vehicle {vehicle_id} is used by {count} routes")
    for order_id in expected_orders:
        if visits[order_id] != 1:
            violations.append(f"order {order_id} visited {visits[order_id]} times")
    return violations
