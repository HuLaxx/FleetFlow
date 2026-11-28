"""PostGIS-backed end-to-end dispatch journey with seeded synthetic data.

orders created through POST /orders (nearest-depot assignment) -> optimise
preview under both search strategies -> persisted plan -> routes list/detail ->
approval -> start -> stop completion -> progress, with independent plan
invariants checked on the solver response AND on the rows read back from
PostGIS. Kafka is stubbed by the shared ``client`` fixture; the live-server
variant of the same journey runs in .github/workflows/dispatch-e2e.yml.
"""

from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from src.auth.jwt import create_access_token
from src.dispatch_journey.journey import JourneyConfig, run_dispatch_journey
from src.dispatch_journey.scenario import build_scenario, order_payload
from src.dispatch_journey.seed import seed_fleet
from src.models import Depot, Order
from src.models.user import User, UserRole


async def _isolate_and_seed(db_session, scenario):
    # Other committed depots (if any) would compete in nearest-depot assignment.
    # Deactivating them happens inside the test transaction and is rolled back.
    await db_session.execute(update(Depot).values(is_active=False))
    return await seed_fleet(db_session, scenario, commit=False)


async def _dispatcher_headers(db_session):
    email = f"journey-{uuid4().hex}@example.test"
    db_session.add(
        User(
            email=email,
            hashed_password="unused-test-credential",
            role=UserRole.DISPATCHER,
            is_active=True,
        )
    )
    await db_session.flush()
    token = create_access_token({"sub": email, "role": UserRole.DISPATCHER.value})
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_seeded_dispatch_journey_end_to_end(client, db_session):
    scenario = build_scenario()
    fleet = await _isolate_and_seed(db_session, scenario)
    headers = await _dispatcher_headers(db_session)

    report = await run_dispatch_journey(
        client,
        scenario,
        fleet,
        dispatcher_headers=headers,
        config=JourneyConfig(
            strategy="local_optimum",
            time_limit_ms=1000,
            compare_strategy="guided_local_search",
            compare_time_limit_ms=1000,
            preview_rounds=2,
            read_rounds=3,
            warmup_requests=1,
        ),
    )

    assert report.error is None, report.error
    assert report.violations == [], report.violations
    assert report.passed
    failed_steps = [step for step in report.steps if not step["ok"]]
    assert failed_steps == []

    for depot in scenario.depots:
        plan = report.plans[depot.key]
        for strategy in ("local_optimum", "guided_local_search"):
            preview = plan["preview"][strategy]
            assert preview["orders"] == len(scenario.orders_for(depot.key))
            assert preview["distance_km"] > 0
            assert preview["solver"]["strategy"] == strategy
            assert preview["solver"]["time_limit_ms"] == 1000
        # Demand exceeds the largest van, so the persisted plan uses >= 2 vans.
        assert plan["persisted_routes"] >= 2
        assert len(plan["planned"]["route_ids"]) == plan["persisted_routes"]

    assert report.latency["create_order"]["n"] == len(scenario.orders)
    assert report.latency["plan_routes"]["n"] == len(scenario.depots)
    assert report.latency["optimize_preview[local_optimum]"]["n"] == 2 * (1 + 2)
    assert report.latency["get_route"]["p99_ms"] >= report.latency["get_route"]["p50_ms"]

    # Exactly one stop per route was completed, and its order marked delivered.
    delivered = (
        await db_session.scalars(
            select(Order).where(
                Order.delivery_date == scenario.route_date, Order.status == "delivered"
            )
        )
    ).all()
    total_routes = sum(report.plans[depot.key]["persisted_routes"] for depot in scenario.depots)
    assert len(delivered) == total_routes


@pytest.mark.asyncio
async def test_create_order_assigns_nearest_active_depot_and_respects_explicit_depot(
    client, db_session
):
    scenario = build_scenario()
    fleet = await _isolate_and_seed(db_session, scenario)
    glasgow_drop = scenario.orders_for("glasgow")[0]

    nearest = await client.post(
        "/api/v1/orders", json=order_payload(glasgow_drop, scenario.route_date)
    )
    assert nearest.status_code == 201, nearest.text
    assert nearest.json()["depot_id"] == str(fleet.depot_ids["glasgow"])

    explicit = order_payload(glasgow_drop, scenario.route_date)
    explicit["depot_id"] = str(fleet.depot_ids["edinburgh"])
    chosen = await client.post("/api/v1/orders", json=explicit)
    assert chosen.status_code == 201, chosen.text
    assert chosen.json()["depot_id"] == str(fleet.depot_ids["edinburgh"])

    # An inactive depot can never be chosen, even when it is the closest.
    await db_session.execute(
        update(Depot).where(Depot.id == fleet.depot_ids["glasgow"]).values(is_active=False)
    )
    fallback = await client.post(
        "/api/v1/orders", json=order_payload(glasgow_drop, scenario.route_date)
    )
    assert fallback.status_code == 201, fallback.text
    assert fallback.json()["depot_id"] == str(fleet.depot_ids["edinburgh"])

    explicit["depot_id"] = str(fleet.depot_ids["glasgow"])
    inactive = await client.post("/api/v1/orders", json=explicit)
    assert inactive.status_code == 404


@pytest.mark.asyncio
async def test_create_order_normalises_aware_windows_and_rejects_bad_schedules(client, db_session):
    scenario = build_scenario()
    await _isolate_and_seed(db_session, scenario)
    payload = order_payload(scenario.orders[0], scenario.route_date)
    payload["time_window_start"] = "2030-03-12T10:00:00+01:00"
    payload["time_window_end"] = "2030-03-12T13:30:00+01:00"

    created = await client.post("/api/v1/orders", json=payload)
    assert created.status_code == 201, created.text
    order = await db_session.get(Order, UUID(created.json()["order_id"]))
    # Stored as naive UTC, the schema's convention.
    assert order.time_window_start == datetime(2030, 3, 12, 9, 0)
    assert order.time_window_end == datetime(2030, 3, 12, 12, 30)

    inverted = {**payload, "time_window_end": payload["time_window_start"]}
    assert (await client.post("/api/v1/orders", json=inverted)).status_code == 422
    bad_date = {**payload, "delivery_date": "2030-13-45"}
    assert (await client.post("/api/v1/orders", json=bad_date)).status_code == 422


@pytest.mark.asyncio
async def test_optimize_rejects_out_of_range_solver_budget(client, db_session):
    scenario = build_scenario()
    fleet = await _isolate_and_seed(db_session, scenario)
    body = {
        "depot_id": str(fleet.depot_ids["glasgow"]),
        "date": scenario.route_date.isoformat(),
    }
    for bad in ({"time_limit_ms": 50}, {"time_limit_ms": 60000}, {"strategy": "tabu"}):
        response = await client.post("/api/v1/optimization/routes/optimize", json={**body, **bad})
        assert response.status_code == 422, (bad, response.text)


@pytest.mark.asyncio
async def test_route_progress_returns_404_for_unknown_route(client):
    # Before the selectinload fix, this endpoint raised on every *existing* route;
    # the journey covers that path, this pins the not-found contract.
    response = await client.get(f"/api/v1/routes/{uuid4()}/progress")
    assert response.status_code == 404
