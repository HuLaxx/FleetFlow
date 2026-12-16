"""Deterministic synthetic dispatch scenario (depots, vans, orders).

Everything here is SYNTHETIC: two real city-centre coordinates are used as depot
anchors, and every drop point, weight and delivery window is drawn from a seeded
pseudo-random generator. Nothing represents real customers or real demand.
"""

import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time

# Depot anchors ~70 km apart, so the nearest-depot rule is unambiguous for
# drops generated within a few kilometres of each anchor.
DEPOT_ANCHORS = (
    ("glasgow", "Synthetic Glasgow depot", 55.8642, -4.2518),
    ("edinburgh", "Synthetic Edinburgh depot", 55.9533, -3.1883),
)
# UTC delivery slots on the route date (start hour, end hour).
DELIVERY_SLOTS = ((8, 12), (10, 14), (12, 16), (14, 18))
VAN_CAPACITIES_KG = (200, 250, 300)
KM_PER_DEGREE_LAT = 111.32


@dataclass(frozen=True)
class DepotSpec:
    key: str
    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class VehicleSpec:
    key: str
    depot_key: str
    capacity_kg: float


@dataclass(frozen=True)
class OrderSpec:
    key: str
    depot_key: str
    latitude: float
    longitude: float
    weight_kg: float
    window_start: datetime
    window_end: datetime
    priority: int


@dataclass(frozen=True)
class Scenario:
    seed: int
    route_date: date
    depots: tuple[DepotSpec, ...]
    vehicles: tuple[VehicleSpec, ...]
    orders: tuple[OrderSpec, ...]
    labels: dict[str, str] = field(default_factory=lambda: {"data": "synthetic"})

    def orders_for(self, depot_key: str) -> list[OrderSpec]:
        return [order for order in self.orders if order.depot_key == depot_key]

    def vehicles_for(self, depot_key: str) -> list[VehicleSpec]:
        return [vehicle for vehicle in self.vehicles if vehicle.depot_key == depot_key]


def _offset(lat: float, lon: float, rng: random.Random, radius_km: float) -> tuple[float, float]:
    """Uniform point in a disc of ``radius_km`` around (lat, lon)."""
    distance = radius_km * math.sqrt(rng.random())
    bearing = rng.uniform(0, 2 * math.pi)
    dlat = distance * math.cos(bearing) / KM_PER_DEGREE_LAT
    dlon = distance * math.sin(bearing) / (KM_PER_DEGREE_LAT * math.cos(math.radians(lat)))
    return round(lat + dlat, 6), round(lon + dlon, 6)


def build_scenario(
    *,
    seed: int = 20261128,
    route_date: date = date(2030, 3, 12),
    orders_per_depot: int = 12,
    vehicles_per_depot: int = 3,
    radius_km: float = 6.0,
) -> Scenario:
    """Build the same scenario for the same arguments, on any machine.

    Order weights are scaled so each depot's demand exceeds its largest van (the
    solver must use more than one vehicle) while staying within 75% of the depot
    fleet's total capacity (the plan stays feasible).
    """
    if orders_per_depot < 2 or vehicles_per_depot < 2:
        raise ValueError("Need at least 2 orders and 2 vehicles per depot")
    rng = random.Random(seed)
    depots = tuple(DepotSpec(*anchor) for anchor in DEPOT_ANCHORS)
    vehicles: list[VehicleSpec] = []
    orders: list[OrderSpec] = []

    for depot in depots:
        fleet = [
            VehicleSpec(
                key=f"{depot.key}-van-{index + 1}",
                depot_key=depot.key,
                capacity_kg=float(VAN_CAPACITIES_KG[index % len(VAN_CAPACITIES_KG)]),
            )
            for index in range(vehicles_per_depot)
        ]
        vehicles.extend(fleet)
        largest = max(vehicle.capacity_kg for vehicle in fleet)
        fleet_capacity = sum(vehicle.capacity_kg for vehicle in fleet)
        target_total = min(max(largest * 1.2, 0.5 * fleet_capacity), 0.75 * fleet_capacity)

        raw_weights = [rng.uniform(1.0, 3.0) for _ in range(orders_per_depot)]
        scale = target_total / sum(raw_weights)
        for index in range(orders_per_depot):
            lat, lon = _offset(depot.latitude, depot.longitude, rng, radius_km)
            start_hour, end_hour = DELIVERY_SLOTS[rng.randrange(len(DELIVERY_SLOTS))]
            orders.append(
                OrderSpec(
                    key=f"{depot.key}-order-{index + 1:02d}",
                    depot_key=depot.key,
                    latitude=lat,
                    longitude=lon,
                    # Floor to 0.01 kg so rounding can never push demand above target.
                    weight_kg=math.floor(raw_weights[index] * scale * 100) / 100,
                    window_start=datetime.combine(route_date, time(start_hour)),
                    window_end=datetime.combine(route_date, time(end_hour)),
                    priority=rng.randint(1, 5),
                )
            )

    return Scenario(
        seed=seed,
        route_date=route_date,
        depots=depots,
        vehicles=tuple(vehicles),
        orders=tuple(orders),
    )


def order_payload(order: OrderSpec, route_date: date) -> dict:
    """JSON body for POST /api/v1/orders. ``depot_id`` is omitted on purpose so the
    API's nearest-depot assignment is exercised; the journey checks the result."""
    return {
        "customer_name": f"Synthetic recipient {order.key}",
        "street": f"{order.key} Synthetic Street",
        "city": order.depot_key.title(),
        "state": "Scotland",
        "postal_code": "SYN 000",
        "latitude": order.latitude,
        "longitude": order.longitude,
        "delivery_date": route_date.isoformat(),
        "time_window_start": order.window_start.isoformat(),
        "time_window_end": order.window_end.isoformat(),
        "items": [],
        "total_weight_kg": order.weight_kg,
        "priority": order.priority,
        "external_order_id": f"synthetic-{order.key}",
    }
