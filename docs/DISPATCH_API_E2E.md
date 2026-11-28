# Dispatch API end to end: seeded journey and latency

This page covers what the dispatch journey proves, how it is measured and
where it stops. All data is **synthetic**: a seeded generator places drops
around two depot anchors (Glasgow and Edinburgh city centres). No real
customers, routes or demand are involved.

## The journey

`backend/src/dispatch_journey/journey.py` drives the public API in this order,
through any `httpx.AsyncClient`:

1. `POST /api/v1/orders` x 24. No `depot_id` is sent, so the API must choose
   the **nearest active depot**, and the journey checks every assignment.
   Two negative probes check the error codes: an inverted window gets 422 and
   an unknown depot gets 404.
2. `GET /api/v1/routes?date=` returns 0 routes, then each depot gets an
   `optimise` preview with both solver strategies, plus repeated previews for
   latency. A second listing still returns 0 routes, because a preview is
   read-only.
3. `POST /optimization/routes/plan` for each depot persists `planned` routes.
   Planning the same depot again returns **409**.
4. `GET /routes?status=planned` returns exactly the planned route ids. Each
   `GET /routes/{id}` is checked against the **rows stored in PostGIS**.
5. `approve` -> `start` -> complete stop 1 -> `progress` for every route.
6. Read latency: 100 rounds of `list_routes`, `list_orders` and `get_route`,
   after 5 warm-up rounds that are not recorded.
7. Concurrent reads: 500 `GET /routes/{id}` requests at concurrency 8.

Every solver response and every persisted plan goes through
`check_route_plan` (`invariants.py`), which re-derives feasibility from the
submitted scenario rather than reusing the API's own validation. It checks:

- every order is visited exactly once;
- no van is used twice;
- vans stay inside the depot fleet;
- stop sequences are contiguous;
- arrivals fall inside the delivery windows;
- loads stay within capacity.

Each depot's demand (about 375 kg) is larger than its biggest van (300 kg), so a
valid plan must use at least two vans.

## Where it runs

| Where | Client | Purpose |
| :--- | :--- | :--- |
| `tests/test_api/test_dispatch_journey.py` (Backend Tests and the dispatch workflow) | in-process ASGI, real PostGIS, Kafka stubbed | correctness gate |
| `backend/scripts/run_dispatch_journey.py` in `.github/workflows/dispatch-e2e.yml` | real HTTP to `uvicorn src.main:app`, real PostGIS and Redpanda | latency and throughput |

The workflow posts a PR comment with test counts, coverage and the latency
tables. On failure the comment includes the pytest, journey and API log
tails. The JSON report is uploaded as the `dispatch-journey-report` artifact.

## Measured results

[Run 46188554818](https://github.com/HuLaxx/FleetFlow/actions/runs/46188554818)
on head commit `ec26142` (PR #38).

**Conditions:** GitHub-hosted ubuntu-24.04 runner (4 vCPU), Python 3.11.18, a
single uvicorn worker, a PostGIS 15 service container, and the client on the
same host. Requests are sequential unless stated. Latency is client-observed
wall time, and the percentiles are nearest-rank: when n < 100, p99 is the
largest observed sample.

| Endpoint | n | p50 ms | p95 ms | p99 ms |
| :--- | ---: | ---: | ---: | ---: |
| `POST /orders` | 24 | 5.7 | 7.8 | 29.2 |
| `GET /routes` (list) | 103 | 3.4 | 4.1 | 9.8 |
| `GET /orders` (list) | 100 | 4.2 | 4.7 | 5.1 |
| `GET /routes/{id}` | 104 | 3.7 | 4.4 | 7.1 |
| optimise preview, `local_optimum` | 22 | 15.2 | 22.7 | 34.4 |
| optimise preview, `guided_local_search` (5 s budget) | 2 | 5010.1 | 5010.4 | 5010.4 |
| `POST /plan` (`local_optimum`) | 2 | 29.1 | 95.7 | 95.7 |
| approve / start / complete stop / progress | 4 each | 6.5 / 6.5 / 5.8 / 3.6 | 16.6 / 13.0 / 13.8 / 8.3 | = p95 |

**Concurrent reads:** 500 `GET /routes/{id}` requests at concurrency 8 gave
361 req/s with 0 failures (p50 20.2 ms, p95 25.2 ms, p99 99.3 ms).

**Solver trade-off** (same 12 orders per depot, 3 vans; distances are
Haversine straight-line estimates, not road distances):

| Depot | `local_optimum` | `guided_local_search` 5 s | Distance gap | Server solve time |
| :--- | ---: | ---: | ---: | ---: |
| Glasgow | 49.437 km | 45.337 km | +9.0% | 11 ms vs 5002 ms |
| Edinburgh | 40.574 km | 37.006 km | +9.6% | 7 ms vs 5002 ms |

Guided local search never stops early, so the default preview always costs its
full budget, which was 5 s before this change. Greedy descent answers in about
15 ms at the p50. The request field `strategy` now lets a caller pick between
them, and `time_limit_ms` (100-30000) bounds the budget. The defaults are
unchanged.

**How much longer the greedy routes are depends on the run.** The API loads
orders sorted by random UUID, which changes the order the solver sees the
nodes in. Guided search returned the same distances in all three runs, but
greedy descent did not:

| Run | Glasgow | Edinburgh |
| :--- | ---: | ---: |
| 46188234626 | 49.437 km (+9.0%) | 40.264 km (+8.8%) |
| 46188554818 | 49.437 km (+9.0%) | 40.574 km (+9.6%) |
| 46188959605 | 45.595 km (+0.6%) | 40.574 km (+9.6%) |

So the gap ranges from 0.6% to 9.6% on this instance. Three runs are too few
to give an average.

## Defects this journey found and fixed

- `POST /orders` always used the **first** active depot, although its comment
  said "nearest". It now orders active depots by PostGIS `ST_Distance` from the
  drop, or uses an explicit `depot_id`.
- `GET /routes/{id}/progress` returned **HTTP 500 for every existing route**,
  because a joined eager load of a collection needs `Result.unique()`. Stops
  now load with `selectinload`. No test had ever called this endpoint.
- Timezone-aware delivery windows are now stored as naive UTC, the schema's
  convention. Inverted windows and malformed dates return 422 instead of 500.

## Limits

- One runner, one worker and the client on the same host, so this is not a
  capacity plan. Network latency to a remote client is not included.
- Kafka is stubbed in the in-process test. The live run has a real Redpanda
  broker, but no outbox worker publishes the events.
- 24 orders is a small instance. Solver latency grows with problem size, and
  the routing benchmark workflow covers larger instances separately.
- `POST /orders` is still unauthenticated, as before. That is out of scope here
  and recorded as a follow-up.
