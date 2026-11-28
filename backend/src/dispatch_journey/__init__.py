"""Seeded, synthetic end-to-end journey through the dispatch API.

orders (POST /orders) -> optimise preview -> persisted plan -> routes read API ->
approval -> start -> stop completion, with plan invariants checked at every step
and per-endpoint latency percentiles recorded.

The same journey runs in two places:

* ``tests/test_api/test_dispatch_journey.py``: in-process ASGI app + real PostGIS
  (correctness gate inside Backend Tests);
* ``scripts/run_dispatch_journey.py``: a live uvicorn server over real HTTP, used by
  the ``Dispatch API end to end`` workflow to measure p50/p95/p99 latency.

All data is synthetic and generated deterministically from a seed.
"""

from src.dispatch_journey.invariants import check_route_plan
from src.dispatch_journey.scenario import Scenario, build_scenario
from src.dispatch_journey.stats import latency_summary, percentile

__all__ = [
    "Scenario",
    "build_scenario",
    "check_route_plan",
    "latency_summary",
    "percentile",
]
