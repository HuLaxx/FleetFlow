# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context: a stack of open PRs (#1-#23) and the lakehouse PR (#25) already cover
the Backend Tests/lint fix (#1), the routing benchmark (#11, #20), Kafka
ingestion (#2, #7, #8) and the dispatch API (#4-#6). Entries here avoid
duplicating them.

## 2026-11-28 - Dispatch API end to end: seeded journey, p50/p95/p99 latency

**Branch:** `improve/dispatch-api-e2e-20261128` (PR #38, backlog item 1)

**What changed**

- `backend/src/dispatch_journey/`: a deterministic **synthetic** scenario
  (2 depots, 6 vans, 24 orders; each depot's demand is larger than its biggest
  van), an independent plan-invariant checker, nearest-rank latency stats, a
  Markdown report, and a journey runner. The runner drives `POST /orders` ->
  optimise preview (both strategies) -> `/plan` -> routes list/detail ->
  approve -> start -> complete stop -> progress through any `httpx.AsyncClient`.
- Orders API: nearest active depot via PostGIS `ST_Distance` (it previously
  took the first active depot) or an explicit `depot_id`; timezone-aware
  windows stored as naive UTC; 422 for inverted windows and bad dates.
- Optimiser: `time_limit_ms` (100-30000) and `strategy`
  (`guided_local_search`, the default, or `local_optimum` greedy descent);
  responses report the server solve time. Defaults are unchanged.
- **Bug found by the journey:** `GET /routes/{id}/progress` returned HTTP 500
  for every existing route (joined eager load of a collection without
  `unique()`). Fixed with `selectinload`.
- Tests: 22 unit tests (stats, scenario, invariants, report), 6 real OR-Tools
  strategy tests, 5 PostGIS API tests including the full journey.
- `.github/workflows/dispatch-e2e.yml` runs the tests, then the same journey
  against a live uvicorn server, with real PostGIS and Redpanda. It posts the
  results as a PR comment, with log tails on failure.
- `docs/DISPATCH_API_E2E.md` (method and results) and `docs/SKILLS_EVIDENCE.md`
  (new).

**Evidence**

- Local (Python 3.13, no PostGIS/OR-Tools/FastAPI in the sandbox): 22 unit
  tests passed; ruff 0.16.9 and black 26.5.1 clean on new code (3 ruff
  findings already on main remain in `vehicles.py` and `benchmark.py`).
- CI run 46188234626 (first push) failed on purpose: the journey hit the
  `progress` 500 in both the PostGIS test and the live run. The PR comment
  carried the traceback.
- CI [run 46188554818](https://github.com/HuLaxx/FleetFlow/actions/runs/46188554818)
  on head `ec26142` (GitHub-hosted ubuntu-24.04, 4 vCPU, Python 3.11.18,
  single uvicorn worker, PostGIS 15, client on the same host; data synthetic):
  - pytest: 45 passed, 0 failed, 0 skipped. This covers the new tests plus the
    existing `test_dispatch_planning.py` and `test_orders.py`. Coverage of
    `src/dispatch_journey` is 93%.
  - Live journey: PASSED, with 388 checks and 0 plan violations.
  - Sequential client latency (p50 / p95 / p99 ms):
    - `GET /routes/{id}`, n=104: 3.7 / 4.4 / 7.1
    - `GET /routes`, n=103: 3.4 / 4.1 / 9.8
    - `GET /orders`, n=100: 4.2 / 4.7 / 5.1
    - `POST /orders`, n=24: 5.7 / 7.8 / 29.2
    - `local_optimum` preview, n=22: 15.2 / 22.7 / 34.4
    - guided-search preview with a 5 s budget, n=2: 5010 / 5010 / 5010
  - Concurrent reads: 500 `GET /routes/{id}` at concurrency 8 gave 361 req/s
    with 0 failures; p50 20.2 / p95 25.2 / p99 99.3 ms.
  - Solver trade-off (Haversine km): Glasgow 49.437 vs 45.337 (+9.0%),
    Edinburgh 40.574 vs 37.006 (+9.6%), for local optimum vs 5 s guided search.
    The greedy result depends on the order orders are loaded (random UUIDs).
    Across runs 46188234626, 46188554818 and 46188959605 the gap was 0.6% to
    9.6%; guided search was identical every time.
  - Every other check on the PR was green, including Backend Tests (`test`,
    `lint`).
  - The commit after `ec26142` changes documentation only (this entry, the
    README ledger row, `DISPATCH_API_E2E.md`, `SKILLS_EVIDENCE.md`).

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:** single-host measurement, not a capacity plan;
Kafka is stubbed in the in-process test and no outbox worker runs in the live
run; 24 orders is a small instance; `POST /orders` is still unauthenticated
(pre-existing, follow-up).

## 2026-11-23 - Pipeline observability: run metrics, dbt source freshness, failure alerts

**Branch:** `improve/pipeline-observability-20261123` (backlog item 4)

**What changed**

- `data-engineering/observability/`: stdlib-only package `fleetflow_observability`
  - run store (JSONL; SQL via DB-API with upsert, tested on SQLite and PostgreSQL),
    `track_run` context manager and `track -- <cmd>` CLI that record duration,
    rows, status and error, and alert on failure without masking it;
  - parser for dbt `sources.json` that independently recomputes every freshness
    verdict from the timestamps and thresholds (dbt's exclusive `>` rule);
  - Prometheus text exposition (atomic textfile writes for node_exporter);
  - alerts: Slack-compatible webhook with retry/backoff (no retry on 4xx except
    429), http(s)-only URL validation, JSON-state de-duplication window, log sink;
  - Airflow `on_failure_callback` / `on_success_callback` (no Airflow import).
- `data-engineering/dbt/models/schema.yml`: freshness SLAs + `loaded_at_field` on
  `orders`, `drivers`, `routes`, `route_stops`; reference tables explicitly have none.
- `monitoring/alerts/pipeline_alerts.yml` (5 rules) + `promtool` unit tests;
  `prometheus.yml` loads them; `docker-compose.yml` mounts them and adds
  node_exporter with the textfile collector.
- Airflow DAGs `daily_optimization` and `hourly_forecast` wire the callbacks via
  an optional import.
- `.github/workflows/observability.yml`: unit tests + lint, promtool, a real
  `dbt source freshness` run against PostGIS with a **synthetic** stale ->
  recovered scenario, webhook delivery check, and a live node_exporter +
  Prometheus run asserting alerts fire and then resolve; results posted as a PR
  comment with log tails on failure.

**Evidence**

- Local (Python 3.13, sandbox without network; no dbt/PostGIS/Docker available):
  `pytest` 86 passed, 1 skipped (PostgreSQL store test needs a DSN); ruff and
  black clean.
- CI, workflow `Pipeline observability`, run 45093416417 on commit `9e1efe0`
  (GitHub-hosted ubuntu-latest, Python 3.11; all data **synthetic**):
  - `unit`: 87 passed, 0 failed, 0 skipped (including the PostgreSQL 16 run-store
    test); line+branch coverage of `fleetflow_observability` 98%; ruff 0.16.9 and
    black 26.5.1 clean; both DAG files compile.
  - `promtool` (Prometheus v2.53.2): `check config`, `check rules` and
    `test rules` passed (4 rule-test groups, 5 rules).
  - `e2e`: real `dbt source freshness` (dbt-core 1.8.8, dbt-postgres 1.8.2,
    PostGIS 15-3.3). Stale scenario: dbt exited 1 with orders=pass, routes=pass,
    drivers=warn (30 h old), route_stops=error (50 h old); every verdict matched
    the independent recomputation. After real `UPDATE`s fired the schema's
    `updated_at` triggers, all 4 sources passed and dbt exited 0. The webhook
    receiver got exactly 3 alerts (failed dbt run, drivers warn, route_stops error).
    In a live node_exporter v1.8.2 + Prometheus v2.53.2 run, the stale metrics fired
    `FleetflowPipelineRunFailed` and `FleetflowSourceFreshnessError{table="route_stops"}`,
    left `FleetflowSourceFreshnessWarn{table="drivers"}` pending (15 m `for`), and
    did not fire for orders. After the recovered metrics were swapped in, no
    alerts were active.
  - The first CI run failed only on black formatting (CI pinned black 24 while
    local used 26). Fixed by pinning the linters to the local versions.

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:** no real paging endpoint is configured; Airflow
callbacks are tested with Airflow-shaped context objects, not a running
Airflow; SLA values are reasonable defaults, not agreed with an operations team.
