"""The dispatch journey itself, written against any ``httpx.AsyncClient``.

Pass an in-process ASGI client (tests) or a real HTTP client pointed at a running
server (CI benchmark); the steps and the checks are identical. Latency is the
client-observed wall time of each request, measured with ``time.perf_counter``.
"""

import asyncio
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from src.dispatch_journey.invariants import ExpectedOrder, ExpectedVehicle, check_route_plan
from src.dispatch_journey.scenario import Scenario, order_payload
from src.dispatch_journey.seed import SeededFleet
from src.dispatch_journey.stats import latency_summary

API = "/api/v1"


class JourneyFailure(Exception):
    """A step returned something the dispatch contract does not allow."""


@dataclass
class JourneyConfig:
    # Strategy used for the persisted plan and for the repeated preview latency.
    strategy: str = "local_optimum"
    time_limit_ms: int = 2000
    # Second strategy previewed once per depot to report the distance trade-off.
    compare_strategy: str | None = "guided_local_search"
    compare_time_limit_ms: int = 2000
    preview_rounds: int = 3
    read_rounds: int = 10
    warmup_requests: int = 2
    # Optional concurrent read phase (needs a real server: an AsyncSession is not
    # safe to share between concurrent requests in the in-process test fixture).
    load_requests: int = 0
    load_concurrency: int = 1


@dataclass
class JourneyReport:
    labels: dict[str, str]
    config: dict[str, Any]
    scenario: dict[str, Any]
    steps: list[dict[str, Any]] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    plans: dict[str, dict[str, Any]] = field(default_factory=dict)
    latency: dict[str, dict[str, float | int]] = field(default_factory=dict)
    load: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and not self.violations

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["passed"] = self.passed
        return data


class _Journey:
    def __init__(
        self,
        client: httpx.AsyncClient,
        scenario: Scenario,
        fleet: SeededFleet,
        headers: dict[str, str],
        config: JourneyConfig,
    ):
        self.client = client
        self.scenario = scenario
        self.fleet = fleet
        self.headers = headers
        self.config = config
        self.samples: dict[str, list[float]] = {}
        self.report = JourneyReport(
            labels={"data": "synthetic", "latency": "client-observed wall time"},
            config=asdict(config),
            scenario={
                "seed": scenario.seed,
                "route_date": scenario.route_date.isoformat(),
                "depots": len(scenario.depots),
                "vehicles": len(scenario.vehicles),
                "orders": len(scenario.orders),
            },
        )
        self.order_ids: dict[str, str] = {}
        self.expected: dict[str, dict[str, ExpectedOrder]] = {}

    # -- plumbing ---------------------------------------------------------------

    async def call(
        self, name: str, method: str, url: str, *, record: bool = True, **kwargs: Any
    ) -> httpx.Response:
        started = time.perf_counter()
        response = await self.client.request(method, url, **kwargs)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if record:
            self.samples.setdefault(name, []).append(elapsed_ms)
        return response

    def expect(self, step: str, condition: bool, detail: str) -> None:
        self.report.steps.append({"step": step, "ok": bool(condition), "detail": detail})
        if not condition:
            raise JourneyFailure(f"{step}: {detail}")

    @staticmethod
    def _body(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return response.text[:500]

    def _vehicles(self, depot_key: str) -> dict[str, ExpectedVehicle]:
        return {
            str(vehicle.id): ExpectedVehicle(capacity_kg=vehicle.capacity_kg)
            for vehicle in self.fleet.vehicles_for(depot_key)
        }

    def _optimize_body(self, depot_key: str, strategy: str, limit_ms: int) -> dict[str, Any]:
        return {
            "depot_id": str(self.fleet.depot_ids[depot_key]),
            "date": self.scenario.route_date.isoformat(),
            "strategy": strategy,
            "time_limit_ms": limit_ms,
        }

    def _route_violations(self, depot_key: str, routes: list[dict[str, Any]]) -> list[str]:
        found = check_route_plan(routes, self.expected[depot_key], self._vehicles(depot_key))
        return [f"{depot_key}: {violation}" for violation in found]

    # -- steps ------------------------------------------------------------------

    async def create_orders(self) -> None:
        for spec in self.scenario.orders:
            response = await self.call(
                "create_order",
                "POST",
                f"{API}/orders",
                json=order_payload(spec, self.scenario.route_date),
            )
            self.expect(
                "create_order",
                response.status_code == 201,
                f"{spec.key} -> HTTP {response.status_code} {self._body(response)}",
            )
            body = response.json()
            expected_depot = str(self.fleet.depot_ids[spec.depot_key])
            if body.get("depot_id") != expected_depot:
                self.report.violations.append(
                    f"{spec.key} assigned to depot {body.get('depot_id')}, nearest is "
                    f"{expected_depot}"
                )
            self.order_ids[spec.key] = body["order_id"]
            self.expected.setdefault(spec.depot_key, {})[body["order_id"]] = ExpectedOrder(
                weight_kg=spec.weight_kg,
                window_start=spec.window_start,
                window_end=spec.window_end,
            )
        self.report.steps.append(
            {"step": "create_orders", "ok": True, "detail": f"{len(self.order_ids)} created"}
        )

    async def rejects_invalid_orders(self) -> None:
        spec = self.scenario.orders[0]
        inverted = order_payload(spec, self.scenario.route_date)
        inverted["time_window_start"], inverted["time_window_end"] = (
            inverted["time_window_end"],
            inverted["time_window_start"],
        )
        response = await self.call(
            "create_order_rejected", "POST", f"{API}/orders", json=inverted, record=False
        )
        self.expect(
            "reject_inverted_window",
            response.status_code == 422,
            f"inverted delivery window -> HTTP {response.status_code}",
        )
        unknown = order_payload(spec, self.scenario.route_date)
        unknown["depot_id"] = "00000000-0000-4000-8000-000000000000"
        response = await self.call(
            "create_order_rejected", "POST", f"{API}/orders", json=unknown, record=False
        )
        self.expect(
            "reject_unknown_depot",
            response.status_code == 404,
            f"unknown depot -> HTTP {response.status_code}",
        )

    async def preview(self) -> None:
        date = self.scenario.route_date.isoformat()
        before = await self.call("list_routes", "GET", f"{API}/routes", params={"date": date})
        self.expect(
            "no_routes_before_plan",
            before.status_code == 200 and before.json()["total"] == 0,
            f"routes on {date} before planning: {self._body(before)}",
        )
        strategies = [(self.config.strategy, self.config.time_limit_ms)]
        if self.config.compare_strategy:
            strategies.append((self.config.compare_strategy, self.config.compare_time_limit_ms))

        for depot in self.scenario.depots:
            plan = self.report.plans.setdefault(depot.key, {"preview": {}})
            for strategy, limit_ms in strategies:
                response = await self.call(
                    f"optimize_preview[{strategy}]",
                    "POST",
                    f"{API}/optimization/routes/optimize",
                    json=self._optimize_body(depot.key, strategy, limit_ms),
                )
                self.expect(
                    "optimize_preview",
                    response.status_code == 200,
                    f"{depot.key}/{strategy} -> HTTP {response.status_code} "
                    f"{self._body(response)}",
                )
                body = response.json()
                self.report.violations.extend(self._route_violations(depot.key, body["routes"]))
                plan["preview"][strategy] = {
                    "routes": len(body["routes"]),
                    "orders": body["metrics"]["total_orders_scheduled"],
                    "distance_km": round(body["metrics"]["total_distance_km"], 3),
                    "solver": body["metrics"]["solver"],
                }

            # Repeated previews of the plan strategy give the latency distribution.
            for _ in range(self.config.preview_rounds):
                response = await self.call(
                    f"optimize_preview[{self.config.strategy}]",
                    "POST",
                    f"{API}/optimization/routes/optimize",
                    json=self._optimize_body(
                        depot.key, self.config.strategy, self.config.time_limit_ms
                    ),
                )
                self.expect(
                    "optimize_preview_repeat",
                    response.status_code == 200,
                    f"{depot.key} -> HTTP {response.status_code}",
                )

        after = await self.call("list_routes", "GET", f"{API}/routes", params={"date": date})
        self.expect(
            "preview_is_read_only",
            after.status_code == 200 and after.json()["total"] == 0,
            f"routes on {date} after previews: {after.json().get('total')}",
        )

    async def plan(self) -> list[str]:
        route_ids: list[str] = []
        for depot in self.scenario.depots:
            body = self._optimize_body(depot.key, self.config.strategy, self.config.time_limit_ms)
            response = await self.call(
                "plan_routes",
                "POST",
                f"{API}/optimization/routes/plan",
                json=body,
                headers=self.headers,
            )
            self.expect(
                "plan_routes",
                response.status_code == 200,
                f"{depot.key} -> HTTP {response.status_code} {self._body(response)}",
            )
            planned = response.json()
            self.expect(
                "plan_is_unapproved",
                planned["status"] == "planned" and planned["approved"] is False,
                f"{depot.key}: status={planned['status']} approved={planned['approved']}",
            )
            self.expect(
                "plan_covers_depot_orders",
                planned["order_count"] == len(self.expected[depot.key]),
                f"{depot.key}: {planned['order_count']} of {len(self.expected[depot.key])}",
            )
            self.report.plans[depot.key]["planned"] = {
                "route_ids": planned["route_ids"],
                "solver": planned["solver"],
            }
            route_ids.extend(planned["route_ids"])

            replan = await self.call(
                "plan_routes_conflict",
                "POST",
                f"{API}/optimization/routes/plan",
                json=body,
                headers=self.headers,
                record=False,
            )
            self.expect(
                "replan_conflicts",
                replan.status_code == 409,
                f"{depot.key}: second plan -> HTTP {replan.status_code}",
            )
        return route_ids

    async def read_back(self, route_ids: list[str]) -> dict[str, dict[str, Any]]:
        listed = await self.call(
            "list_routes",
            "GET",
            f"{API}/routes",
            params={"date": self.scenario.route_date.isoformat(), "status": "planned"},
        )
        self.expect("list_planned_routes", listed.status_code == 200, f"HTTP {listed.status_code}")
        listed_ids = {route["id"] for route in listed.json()["routes"]}
        self.expect(
            "list_matches_plan",
            listed_ids == set(route_ids),
            f"listed {len(listed_ids)} planned routes, created {len(route_ids)}",
        )

        details: dict[str, dict[str, Any]] = {}
        depot_keys = {str(value): key for key, value in self.fleet.depot_ids.items()}
        persisted: dict[str, list[dict[str, Any]]] = {}
        for route_id in route_ids:
            response = await self.call("get_route", "GET", f"{API}/routes/{route_id}")
            self.expect("get_route", response.status_code == 200, f"{route_id}")
            detail = response.json()
            details[route_id] = detail
            depot_key = depot_keys.get(detail["depot"]["id"])
            self.expect("route_depot_known", depot_key is not None, f"{route_id}")
            persisted.setdefault(depot_key, []).append(
                {"vehicle_id": detail["vehicle"]["id"], "stops": detail["stops"]}
            )
        for depot_key, routes in persisted.items():
            # Checks the rows as stored in PostGIS, not just the solver response.
            self.report.violations.extend(self._route_violations(depot_key, routes))
            self.report.plans[depot_key]["persisted_routes"] = len(routes)
        return details

    async def dispatch(self, details: dict[str, dict[str, Any]]) -> None:
        for route_id, detail in details.items():
            approved = await self.call(
                "approve_route", "POST", f"{API}/routes/{route_id}/approve", headers=self.headers
            )
            self.expect(
                "approve_route",
                approved.status_code == 200 and approved.json()["status"] == "approved",
                f"{route_id} -> HTTP {approved.status_code} {self._body(approved)}",
            )
            started = await self.call(
                "start_route",
                "POST",
                f"{API}/routes/{route_id}/start",
                json={"driver_id": detail["driver"]["id"]},
                headers=self.headers,
            )
            self.expect(
                "start_route",
                started.status_code == 200 and started.json()["status"] == "in_progress",
                f"{route_id} -> HTTP {started.status_code} {self._body(started)}",
            )
            first_stop = detail["stops"][0]["id"]
            completed = await self.call(
                "complete_stop",
                "POST",
                f"{API}/routes/{route_id}/stops/{first_stop}/complete",
                json={"recipient_name": "Synthetic recipient"},
                headers=self.headers,
            )
            self.expect(
                "complete_stop",
                completed.status_code == 200,
                f"{route_id} -> HTTP {completed.status_code} {self._body(completed)}",
            )
            progress = await self.call("route_progress", "GET", f"{API}/routes/{route_id}/progress")
            self.expect(
                "route_progress",
                progress.status_code == 200
                and progress.json()["progress"]["completed"] == 1
                and progress.json()["progress"]["total"] == len(detail["stops"]),
                f"{route_id}: {self._body(progress)}",
            )

    async def read_latency(self, route_ids: list[str]) -> None:
        date = self.scenario.route_date.isoformat()
        reads = [
            ("list_routes", f"{API}/routes", {"date": date}),
            ("list_orders", f"{API}/orders", {"date": date, "limit": 100}),
        ]
        for _ in range(self.config.warmup_requests):
            for _, url, params in reads:
                await self.call("warmup", "GET", url, params=params, record=False)
        for round_index in range(self.config.read_rounds):
            for name, url, params in reads:
                response = await self.call(name, "GET", url, params=params)
                self.expect(name, response.status_code == 200, f"HTTP {response.status_code}")
            route_id = route_ids[round_index % len(route_ids)]
            response = await self.call("get_route", "GET", f"{API}/routes/{route_id}")
            self.expect("get_route", response.status_code == 200, route_id)

    async def concurrent_reads(self, route_ids: list[str]) -> None:
        total, concurrency = self.config.load_requests, max(1, self.config.load_concurrency)
        if total <= 0:
            return
        gate = asyncio.Semaphore(concurrency)
        samples: list[float] = []
        failures = 0

        async def one(index: int) -> None:
            nonlocal failures
            async with gate:
                route_id = route_ids[index % len(route_ids)]
                started = time.perf_counter()
                response = await self.client.get(f"{API}/routes/{route_id}")
                samples.append((time.perf_counter() - started) * 1000)
                if response.status_code != 200:
                    failures += 1

        wall_started = time.perf_counter()
        await asyncio.gather(*(one(index) for index in range(total)))
        wall_s = time.perf_counter() - wall_started
        self.report.load = {
            "endpoint": "GET /api/v1/routes/{id}",
            "requests": total,
            "concurrency": concurrency,
            "failures": failures,
            "wall_s": round(wall_s, 3),
            "throughput_rps": round(total / wall_s, 1) if wall_s else None,
            "latency": latency_summary(samples),
        }
        self.expect("concurrent_reads", failures == 0, f"{failures} of {total} failed")

    async def run(self) -> JourneyReport:
        try:
            await self.create_orders()
            await self.rejects_invalid_orders()
            await self.preview()
            route_ids = await self.plan()
            details = await self.read_back(route_ids)
            await self.dispatch(details)
            await self.read_latency(route_ids)
            await self.concurrent_reads(route_ids)
        except JourneyFailure as exc:
            self.report.error = str(exc)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            self.report.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.report.latency = {
                name: latency_summary(values) for name, values in sorted(self.samples.items())
            }
        return self.report


async def run_dispatch_journey(
    client: httpx.AsyncClient,
    scenario: Scenario,
    fleet: SeededFleet,
    *,
    dispatcher_headers: dict[str, str],
    config: JourneyConfig | None = None,
) -> JourneyReport:
    """Run the journey; never raises for contract failures, they land in the report."""
    return await _Journey(
        client, scenario, fleet, dispatcher_headers, config or JourneyConfig()
    ).run()
