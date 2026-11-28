"""Run the seeded dispatch journey against a LIVE FleetFlow API over real HTTP.

Seeds synthetic depots, vans, drivers and a dispatcher login into an isolated
local ``fleetflow_test`` database, logs in through ``/api/v1/auth/login``, then
drives orders -> optimise -> plan -> routes -> approve -> start -> complete and
measures client-observed latency. Writes a JSON report and a Markdown summary.

Never prints credentials or tokens. Exit code 1 when any check fails.

    DISPATCH_E2E_EMAIL=... DISPATCH_E2E_PASSWORD=... \
    python backend/scripts/run_dispatch_journey.py --base-url http://127.0.0.1:8000 \
        --out-json report.json --out-md report.md
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import date
from pathlib import Path

import httpx
from sqlalchemy import select

from src.auth.jwt import get_password_hash
from src.database import AsyncSessionLocal, engine
from src.dispatch_journey.journey import JourneyConfig, run_dispatch_journey
from src.dispatch_journey.report import render_markdown
from src.dispatch_journey.scenario import build_scenario
from src.dispatch_journey.seed import seed_fleet
from src.models.user import User, UserRole


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--out-md", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--route-date", type=date.fromisoformat, default=date(2030, 3, 12))
    parser.add_argument("--orders-per-depot", type=int, default=12)
    parser.add_argument("--vehicles-per-depot", type=int, default=3)
    parser.add_argument("--strategy", default="local_optimum")
    parser.add_argument("--time-limit-ms", type=int, default=2000)
    parser.add_argument("--compare-strategy", default="guided_local_search")
    parser.add_argument("--compare-time-limit-ms", type=int, default=5000)
    parser.add_argument("--preview-rounds", type=int, default=10)
    parser.add_argument("--read-rounds", type=int, default=100)
    parser.add_argument("--warmup-requests", type=int, default=5)
    parser.add_argument("--load-requests", type=int, default=500)
    parser.add_argument("--load-concurrency", type=int, default=8)
    parser.add_argument("--conditions", default="", help="Free text describing the host")
    return parser.parse_args(argv)


async def _seed(scenario, email: str, password: str):
    if engine.url.database != "fleetflow_test" or engine.url.host not in (
        "localhost",
        "127.0.0.1",
    ):
        raise RuntimeError("Refusing to seed a non-local or non-test database")
    async with AsyncSessionLocal() as session:
        existing = await session.scalar(select(User).where(User.email == email))
        if existing is None:
            session.add(
                User(
                    email=email,
                    hashed_password=get_password_hash(password),
                    full_name="Synthetic CI dispatcher",
                    role=UserRole.DISPATCHER,
                    is_active=True,
                    is_verified=True,
                )
            )
            await session.flush()
        fleet = await seed_fleet(session, scenario, commit=True)
    await engine.dispose()
    return fleet


async def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    email = os.environ["DISPATCH_E2E_EMAIL"]
    password = os.environ["DISPATCH_E2E_PASSWORD"]
    if len(password) < 18:
        raise RuntimeError("CI dispatcher password is too short")

    scenario = build_scenario(
        seed=args.seed,
        route_date=args.route_date,
        orders_per_depot=args.orders_per_depot,
        vehicles_per_depot=args.vehicles_per_depot,
    )
    fleet = await _seed(scenario, email, password)
    config = JourneyConfig(
        strategy=args.strategy,
        time_limit_ms=args.time_limit_ms,
        compare_strategy=args.compare_strategy or None,
        compare_time_limit_ms=args.compare_time_limit_ms,
        preview_rounds=args.preview_rounds,
        read_rounds=args.read_rounds,
        warmup_requests=args.warmup_requests,
        load_requests=args.load_requests,
        load_concurrency=args.load_concurrency,
    )

    limits = httpx.Limits(max_connections=max(10, args.load_concurrency * 2))
    async with httpx.AsyncClient(base_url=args.base_url, timeout=120, limits=limits) as client:
        login = await client.post(
            "/api/v1/auth/login", data={"username": email, "password": password}
        )
        if login.status_code != 200:
            print(f"Dispatcher login failed: HTTP {login.status_code}", file=sys.stderr)
            return 1
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        report = await run_dispatch_journey(
            client, scenario, fleet, dispatcher_headers=headers, config=config
        )

    data = report.to_dict()
    data["conditions"] = args.conditions
    args.out_json.write_text(json.dumps(data, indent=2, default=str) + "\n")
    args.out_md.write_text(render_markdown(data, conditions=args.conditions))
    print(render_markdown(data, conditions=args.conditions))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
