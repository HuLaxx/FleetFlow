"""Seed the synthetic depots, drivers and vans of a scenario through the ORM.

There is no public API for creating depots or vans, so the fleet is seeded
directly; orders are NOT seeded here, they go through ``POST /api/v1/orders``.
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid4

from geoalchemy2.elements import WKTElement
from sqlalchemy.ext.asyncio import AsyncSession

from src.dispatch_journey.scenario import Scenario
from src.models import Depot, Driver, Vehicle


@dataclass(frozen=True)
class SeededVehicle:
    id: UUID
    key: str
    depot_key: str
    driver_id: UUID
    capacity_kg: float


@dataclass(frozen=True)
class SeededFleet:
    depot_ids: dict[str, UUID]
    vehicles: tuple[SeededVehicle, ...]

    def vehicles_for(self, depot_key: str) -> list[SeededVehicle]:
        return [vehicle for vehicle in self.vehicles if vehicle.depot_key == depot_key]


async def seed_fleet(session: AsyncSession, scenario: Scenario, *, commit: bool) -> SeededFleet:
    """Insert one depot per scenario depot, and one available driver per van."""
    run = uuid4().hex[:8]
    depot_ids: dict[str, UUID] = {}
    for spec in scenario.depots:
        depot = Depot(
            name=f"{spec.name} {run}",
            address="Synthetic logistics facility",
            latitude=Decimal(str(spec.latitude)),
            longitude=Decimal(str(spec.longitude)),
            location=WKTElement(f"POINT({spec.longitude} {spec.latitude})", srid=4326),
            is_active=True,
        )
        session.add(depot)
        await session.flush()
        depot_ids[spec.key] = depot.id

    vehicles: list[SeededVehicle] = []
    for spec in scenario.vehicles:
        driver = Driver(
            employee_id=f"SYN-{run}-{spec.key}",
            first_name="Synthetic",
            last_name=spec.key,
            email=f"{spec.key}-{run}@example.test",
            status="available",
            preferred_depot_id=depot_ids[spec.depot_key],
        )
        session.add(driver)
        await session.flush()
        vehicle = Vehicle(
            vehicle_number=f"SYN-{run}-{spec.key}",
            type="van",
            capacity_kg=Decimal(str(spec.capacity_kg)),
            depot_id=depot_ids[spec.depot_key],
            current_driver_id=driver.id,
            status="available",
        )
        session.add(vehicle)
        await session.flush()
        vehicles.append(
            SeededVehicle(
                id=vehicle.id,
                key=spec.key,
                depot_key=spec.depot_key,
                driver_id=driver.id,
                capacity_kg=spec.capacity_kg,
            )
        )

    if commit:
        await session.commit()
    return SeededFleet(depot_ids=depot_ids, vehicles=tuple(vehicles))
