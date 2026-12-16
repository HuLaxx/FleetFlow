# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context on 2026-11-23: a stack of PRs (#1-#23, merged that day through #27) and the
lakehouse PR (#25, merged as #28) already cover
the Backend Tests/lint fix (#1), the routing benchmark (#11, #20), Kafka
ingestion (#2, #7, #8) and the dispatch API (#4-#6). Entries here avoid
duplicating them.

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

## 2026-12-02 - Stream to lakehouse: Kafka GPS silver joined with delivery attempts in dbt

**Branch:** `improve/stream-lakehouse-join-20261202` (PR #39, backlog item 2).
Branched from `main` at `71bccc6`; independent of the open PR #38.

**What changed**

- Streaming silver keeps the Kafka record timestamp as `ingested_at`.
- `dbt_warehouse/models/telematics/`: source `silver.gps_events` over the
  stream's Parquet (freshness SLA warn 30 min / error 2 h), incremental
  `fct_gps_pings` (`unique_key`, `delete+insert`, 3-day lookback for late
  pings), `fct_delivery_telematics` (each attempt joined to the same vehicle's
  pings within ±15 min; stop ping within ±2 min below 5 km/h; status
  `confirmed_stop` / `gps_no_stop` / `no_gps`) and
  `fct_vehicle_daily_telematics` (haversine km, GPS-confirmed rate). Generic
  tests plus 4 singular tests (silver↔gold reconciliation, attempt grain,
  status consistency, vehicle-day grain). Cross-database macros only.
- `streaming/stream_to_lakehouse.py`: deterministic **synthetic** GPS waves for
  the lakehouse's own vehicles and attempts (initial load; late-but-in-watermark,
  too-late, replayed and invalid events; an empty re-run), an independent Python
  oracle for the join and distances, and a verifier for the DuckDB gold layer.
- `.github/workflows/stream-lakehouse.yml`: real Kafka broker -> Spark ->
  dbt build x3 -> verify x3 -> `dbt source freshness`; PR comment with the
  results and log tails on failure. Ivy cache for the Spark Kafka connector.
- Batch-only runs (`lakehouse.yml`, `lakehouse_daily` DAG) exclude
  `source:silver.gps_events+` so they do not need a stream.

**Evidence** (CI run 46966885724, commit `d7c7525`, GitHub-hosted runner,
Spark 3.5.3 local[2], Kafka 3.9.1, dbt-duckdb 1.9.1; all data **synthetic**,
3 days x 400 orders)

- Streaming tests: 18 passed (including the real-broker exactly-once test);
  `stream_to_lakehouse.py` line coverage 80% under pytest.
- Wave 1: 2,867 events published -> 2,745 silver, 12 quarantined; gold 2,745 =
  expected. Wave 2: 1,477 published -> silver 4,169 total, 20 quarantined;
  all 20 late-but-in-watermark pings in gold, 0 of 15 too-late pings, replays
  not duplicated. Wave 3: nothing published, nothing changed.
- dbt build 62 of 62 nodes passed after each wave (full, then incremental twice).
- Join: 1,190 attempts (954 confirmed stop, 161 GPS without a stop, 75 no GPS);
  0 rows differ from the oracle. 180 vehicle-days; max km difference 0.0005 km.
- `dbt source freshness` on `silver.gps_events`: PASS.
- Timings: dbt full build 6.0 s, incremental 4.7 s; wave 2 publish -> gold 16.6 s.
- Batch `Lakehouse pipeline` workflow still green with the exclusion.
- The pre-existing `Spark Structured Streaming` job failed once on this PR
  because Maven Central returned "module not found" for the Spark Kafka
  connector (no code involved; the same connector resolved in the new workflow
  minutes later). The Ivy cache was added in response. On the next commit
  (`7e4d4c1`, run 46967947558) that job passed, every check on the PR was green,
  and the stream-to-lakehouse counts were identical (timings: dbt full 5.7 s,
  incremental 5.3 s, publish -> gold 16.8 s).

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:** not run on Snowflake; DuckDB globs the Parquet
rather than reading Spark's `_spark_metadata` commit log; pings behind the
watermark are dropped, not repaired; single-runner timings. Details in
[STREAM_TO_LAKEHOUSE.md](STREAM_TO_LAKEHOUSE.md).

## 2026-12-05 - Snowflake portability: portable macros, dbt-snowflake on an emulator, row-level parity with DuckDB

**Branch:** `improve/snowflake-portability-20261205` (backlog item 3, PR #40)

No Snowflake trial account is configured as repository secrets. The backlog says that in
that case the SQL should stay Snowflake-compatible and the PR should say so. This PR makes
that claim checkable instead of assumed.

**What changed**

- Found that `dim_date` built on both warehouses but disagreed on three columns:
  - `monthname`/`dayname` return full names on DuckDB but 3-letter names on Snowflake;
  - `dayofweek` follows Snowflake's `WEEK_START`;
  - the date key came from `cast(date as varchar)`, which follows `DATE_OUTPUT_FORMAT`.
- Added `dbt_warehouse/macros/portable_dates.sql`: `date_key`, `iso_day_of_week`
  (`adapter.dispatch`: `extract(isodow …)` by default, `dayofweekiso` on Snowflake),
  `month_name` and `day_name`. Also added `portable_numbers.sql`: `fixed_sum`, `fixed_avg`
  and `round_fixed`, which round through DECIMAL. `dim_date`, `fct_deliveries` and
  `fct_daily_depot_kpis` use them.
  - `day_of_week` is now ISO (1 = Monday). The names are full English names.
  - New `accepted_values` tests and a singular consistency test cover them.
- New package `data-engineering/warehouse_portability/`:
  - `lint.py` has 6 rules (WP001-WP006) over model and test SQL. It ignores Jinja,
    comments and strings, and reports `file:line`. With `--compiled`, it also parses the
    compiled SQL with sqlglot.
  - `snowflake_load.py` loads silver Parquet through the Snowflake connector and checks
    the counts it reads back.
  - `parity.py` compares the gold tables cell by cell, by primary key, with a float
    tolerance.
  - `ci_report.py` builds the PR comment.
- New `snowflake_emulator` dbt target: dbt-snowflake pointed at a local fakesnow server.
- New `.github/workflows/warehouse-portability.yml`. The `unit` job runs pytest, ruff,
  black and the source lint. The `emulated` job:
  - builds synthetic silver data (generate, quality gate, Spark);
  - builds it with dbt-duckdb and exports gold to Parquet;
  - loads the same silver into fakesnow and runs dbt-snowflake twice (full, then
    incremental);
  - parses the compiled SQL as Snowflake and checks parity.

  A `live` job does the same on a real account only when `SNOWFLAKE_*` secrets exist. One
  PR comment reports everything, with log tails for any failed job.
- The dbt-snowflake toolchain is pinned in `requirements-snowflake.txt`. Unpinned, pip had
  resolved dbt-core to the pre-release 1.13.0b1; it is pinned as tested.
- The README files now say "Snowflake via emulator in CI, live account not configured"
  instead of "same SQL runs on Snowflake".

**Evidence** (GitHub-hosted ubuntu-latest, Python 3.11; all data **synthetic**: 14 days x
300 orders/day, seed 42, 4,160 silver delivery rows)

- The first CI run, [47567460293](https://github.com/HuLaxx/FleetFlow/actions/runs/47567460293)
  on `85aae43`, **failed the parity gate**. dbt-snowflake passed 44/44 nodes on both the
  full and the incremental build, but 3 of 840 `fct_daily_depot_kpis` cells differed by one
  unit in the last decimal. Examples: `avg_lateness_minutes` -11.5 (DuckDB) vs -11.4;
  `total_distance_km` 536.4 vs 536.5. Cause: `round()` of a DOUBLE `avg`/`sum` depends on
  summation order and binary halfway values. Fixed with fixed-point rounding and lint rule
  WP006.
- Final run, [47568817283](https://github.com/HuLaxx/FleetFlow/actions/runs/47568817283)
  on `0e80530`, with the pinned toolchain (dbt-snowflake 1.12.6, dbt-core 1.13.0b1,
  snowflake-connector-python 5.2.0, fakesnow 0.13.2, sqlglot 30.35.0, duckdb 2.0.1 in the
  emulator venv; dbt-duckdb 1.9.1 for the DuckDB build):
  - `unit`: 64 passed, 0 skipped; 89% line+branch coverage of `warehouse_portability`;
    ruff and black clean. The source lint scanned 16 SQL files and found 0 problems.
  - `emulated`: dbt-duckdb passed 44/44 nodes (6.28 s). 9,295 silver rows were loaded into
    the emulator in 17.72 s, and the read-back counts matched. dbt-snowflake passed 44/44
    on the full build (6.7 s) and 44/44 on the incremental re-run (5.4 s). sqlglot parsed
    all 44 compiled files as Snowflake with 0 findings.
  - Parity: **7 gold tables, 9,379 rows and 100,826 cells compared, 0 different**.
  - `live`: skipped, because no `SNOWFLAKE_*` secrets exist.
  - The existing `Lakehouse pipeline` workflow is still green on this PR: dbt 44/44 on the
    full and the incremental build, and 148,506 silver rows reconcile to 148,506 gold rows.
- Run [47568418423](https://github.com/HuLaxx/FleetFlow/actions/runs/47568418423)
  (unpinned toolchain, same versions resolved) gave the same parity result.

**Status:** COMPLETED & VERIFIED (against the emulator). Running on a live Snowflake
account is **BLOCKED** until a trial account is added as repository secrets. After that,
the `live` job needs no code change.

**Not done / honest limits:**

- fakesnow executes Snowflake-dialect SQL on DuckDB. A green run proves the dbt-snowflake
  adapter path, the materialisations, the incremental `delete+insert` and the Snowflake
  dialect. It does not prove Snowflake's own engine, numeric types or session behaviour.
- The loader inserts rows through the connector. It is fine for CI-sized data, but a
  production load would use an external stage and `COPY INTO`.
- The telematics models from PR #39 need the Kafka stream's silver, so this gate excludes
  them and they have not been built through dbt-snowflake. The source lint does cover them.
  See the 2026-12-16 entry.

## 2026-12-09 - Frontend: honest loading, empty and error states and an accessibility pass

**Branch:** `improve/frontend-states-a11y-20261209` (backlog item 4) · PR #42

**What changed**

- `frontend/src/lib/ui-state.ts` (new, dependency-free): one resolver for
  `loading | error | empty | filtered-empty | ready`, in which an error always
  wins over stale data. `formatStat` never renders a made-up 0.
  `describeQueryError` produces one plain sentence with no stack, URL or SQL.
  The retry policy is one retry for transient errors and none for 4xx.
- `frontend/src/components/ui/async-state.tsx` (new): shared skeleton
  (`role=status`, `aria-busy`), error (`role=alert` + working retry) and empty
  or filtered-empty surfaces.
- Operator dashboard `/demo/live`:
  - Orders, drivers and stat tiles use the new states. Before this change an
    API outage showed "No orders found", zeros, and a hard-coded "System Online".
  - Header status is now the real `/api/health` probe, shared with the demo
    banner through React Query. Refresh re-fetches every query.
  - The search box, notification bell and date picker were removed: none of
    them was backed by a feature. Sidebar links now go to real pages.
  - The layout is responsive. It used a fixed 12-column grid on every screen.
- Optimization dialog: `role=dialog`/`aria-modal`, labelled fields, focus
  moves in, Tab is trapped, Escape closes, and focus returns to the opener.
  Errors are in plain language, with no `alert()` and no `console.log`.
- Site-wide:
  - a skip link and one `<main id="main-content">` per page;
  - `aria-current`, named nav landmarks, and a mobile menu with
    `aria-expanded`, `aria-controls` and a label;
  - decorative icons hidden from assistive technology, and "opens in a new
    tab" text on external links;
  - a global `:focus-visible` ring and Framer Motion `reducedMotion="user"`;
  - contrast fixes, and new `not-found.tsx` and `error.tsx` pages.
- Tests:
  - `e2e/ui-state.spec.ts`: 6 unit tests;
  - `e2e/ui-states.spec.ts`: 7 browser tests. The offline-API test uses no
    mocks, because no FastAPI runs in CI;
  - `e2e/a11y-audit.spec.ts`: axe-core 4.10.3 WCAG 2.1 A/AA audit of 10 views.
- New workflow `.github/workflows/frontend-ux-a11y.yml`: type-check, eslint on
  the touched files, `next build` plus the standalone server, the three specs,
  and a PR comment with per-test results, the axe table and per-step log tails.

**Evidence**

- Local (no network, no `node_modules`): the 6 `ui-state` unit tests passed
  under `tsx` with a minimal `@playwright/test` shim, and `tsc --strict` was
  clean on `ui-state.ts`. Nothing else could run locally.
- CI, workflow `Frontend UX and accessibility`,
  [run 48402387192](https://github.com/HuLaxx/FleetFlow/actions/runs/48402387192)
  on commit `3caa82d` (ubuntu-24.04, Node 24, Chromium, production
  `next build` standalone server, no FastAPI; browser fixtures are **synthetic**):
  - type-check, lint and build all passed;
  - Playwright: **23 passed, 0 failed, 0 flaky** in 89.8 s;
  - axe: **0 serious/critical and 0 moderate/minor violations** on all 10
    audited views. These are the dashboard (offline, with data, empty), the
    404 page, `/`, `/demo`, `/tracking`, `/architecture`, `/tech-stack` and
    `/portfolio`.
  - The whole offline-API test took 4.1 s. That covers page load, the error
    state appearing after the single 750 ms retry, and a manual retry. The
    error state therefore appears within seconds; the old default retry policy
    waited about 7 s. This is a CI observation, not a benchmark.
- The first CI run
  ([48401715678](https://github.com/HuLaxx/FleetFlow/actions/runs/48401715678),
  commit `467c3b3`) passed all 23 tests but failed for two reasons:
  - eslint found 3 unused imports in `driver-assignment.tsx`, a file that
    already existed;
  - axe found 1 serious rule on `/` (`aria-prohibited-attr`, 3 nodes: an
    `aria-label` on role-less spans in `routing-proof.tsx`).

  Both were fixed, and the audit was then made blocking for every page.
- The existing `FleetFlow frontend quality` workflow (all e2e specs on
  `next dev`) also passed on this PR.

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:**

- axe finds about a third to half of WCAG issues. No screen-reader session
  (NVDA/VoiceOver) and no manual zoom/reflow check was done.
- The audit covers Chromium desktop only. The mobile check is limited to the
  menu button state.
- The dashboard still has no data in the public deployment, because FastAPI is
  not hosted. That is now shown honestly as "API offline" instead of as zeros.

## 2026-12-12 - Forecast MLOps: champion/challenger gate, MLflow registry, drift monitoring

**Branch:** `improve/forecast-mlops-gate-20261212` · PR #43

**Why this item:** the four backlog items are all in open, CI-green PRs (#38, #39,
#40, #42), so this run took the next gap from the skill targets: MLOps (model
registry, evaluation gate in CI, drift and performance monitoring) on top of the
existing time-series forecasting code. It implements acceptance gates 4 and 6 of
`ml/EVALUATION_V2.md`.

**What changed**

- `ml/mlops/` (package `fleetflow_mlops`, new):
  - past-only hourly features with a single-request (serving) path and a batch
    (training) path, tested to agree row for row, plus a leakage test;
  - candidates (`HistGradientBoostingRegressor` with Poisson loss, ridge, and a
    training-mean model that exists only to prove the gate blocks bad models),
    scored one step ahead on a chronological 168 h holdout against the four
    seasonal-naive rules of `ml/evaluation/demand_baselines.py` (a test asserts
    they match);
  - a six-check promotion gate (valid predictions, holdout size, MAE >= 5% below
    the best baseline, >= 2% below the champion re-scored on the same holdout,
    |bias| <= 10%, single-request p99 <= 50 ms);
  - an MLflow model registry (run per candidate with params, metrics, model, drift
    reference profile and gate report; `champion` / `previous_champion` aliases;
    rejected versions kept with `gate=rejected`) and a directory registry with the
    same interface;
  - PSI and KS drift per feature, target and prediction against the profile stored
    at promotion, live MAE vs promotion MAE, Prometheus textfile metrics through
    the existing `fleetflow_observability` writer.
- `monitoring/alerts/model_alerts.yml`: 6 rules (performance degraded, significant
  and moderate drift, gate rejected, slow inference, monitor not running) and
  `promtool` unit tests in `monitoring/alerts/tests/model_alerts_test.yml`.
- `.github/workflows/mlops-forecast.yml`: lint and unit tests (MLflow registry
  tests required, not skippable), promtool, an end-to-end scenario against MLflow
  on SQLite, a registry audit and a live node_exporter + Prometheus check; results
  posted on the PR with log tails on failure.
- `data-engineering/observability/ci/assert_prometheus_alerts.py`: the printed
  alert summary now also shows model labels (no behaviour change).

**Evidence**

- CI, workflow `Forecast MLOps (gate, registry, drift)`,
  [run 49025399206](https://github.com/HuLaxx/FleetFlow/actions/runs/49025399206)
  on commit `dbe6510` (GitHub-hosted ubuntu-latest, Python 3.12.16, MLflow 3.18.1,
  scikit-learn 1.10.0, numpy 2.5.5, pandas 3.1.2; all data **synthetic**):
  - `unit`: 54 passed, 0 failed, 0 skipped (both MLflow registry tests ran);
    line+branch coverage of `fleetflow_mlops` 98%; ruff 0.16.9 and black 26.5.1 clean.
  - `promtool` (Prometheus v2.53.2): `check config`, `check rules` and
    `test rules` passed (4 test groups, 6 rules).
  - `e2e` scenario (98 synthetic days, demand x1.35 plus a 20:00-23:59 peak from day 63):

    | Step | Result |
    | :--- | :--- |
    | 1. gbm v1, weeks 1-8 | promoted: holdout MAE 3.439 vs best baseline (same hour last week) 4.173, 17.6% lower; bias -9.3% |
    | 2. training-mean v2 | rejected: MAE 5.178 failed `beats_best_baseline` and `beats_champion`; champion stayed v1 |
    | 3. monitor v1, week 9 | ok: live MAE 3.394, ratio 0.987; no alerting column drifted (target PSI 0.054) |
    | 4. monitor v1, week 10 (shifted) | degraded: live MAE 9.009, ratio 2.620; PSI target 0.929, lag_1 0.896; prediction PSI only 0.158 |
    | 5. gbm v3, 14 post-shift days | promoted: MAE 4.784 vs v1 9.386 on the same holdout and best baseline 5.286 |
    | 6. monitor v3, week 14 | ok: ratio 0.992; target PSI 0.058 |

  - Registry audit (MLflow on SQLite): versions 1-3 tagged passed / rejected /
    passed, `champion` -> v3, `previous_champion` -> v1.
  - Single-request latency of gbm v1 (feature build + predict, 1,000 calls,
    in-process): p50 1.550 ms, p95 1.612 ms, p99 2.255 ms; batch predict 66,306
    rows/s. Runner noise is large: the same model measured p99 5.507 ms and
    2.262 ms in earlier runs of this PR.
  - Live node_exporter v1.8.2 + Prometheus v2.53.2: stage A fired only
    `FleetflowModelGateRejected`; stage B fired `FleetflowModelPerformanceDegraded`
    and `FleetflowModelDriftSignificant` for target, lag_1, lag_2, lag_24 and
    lag_48, not for the informational `mean_168`, with `FleetflowModelDriftModerate`
    pending for prediction; stage C resolved them all, leaving only a pending
    moderate-drift alert on v3's predictions (PSI 0.104).
  - Fixed on the way: MLflow 3.18 saves scikit-learn models with skops and refused
    the HistGradientBoosting tree type (now trusted by name, with a gbm
    register -> load round-trip test); MLflow 3 returns integer versions (audit
    compared strings); `promtool check metrics` rejects a `quantile` label on a
    gauge (renamed to `percentile`).
- Local (Python 3.13, scikit-learn 1.9.1, no MLflow): 52 passed, 2 skipped (the
  MLflow cases); `ci/scenario.sh` with the directory registry gave the same MAE
  and PSI values as CI.
- The `Pipeline observability` workflow also ran (shared script touched) and passed.

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:** synthetic data only, and the shift is one designed
scenario. The gbm under-forecasts by about 8-9% on rising demand (trees do not
extrapolate a trend); the gate allows up to 10%. The champion is not served by
the FastAPI backend yet, so latency is an in-process benchmark, not an HTTP round
trip. No scheduler runs the monitor yet. Rolling-aggregate features are exported
but not alerted on, because their PSI was above 7 on a week with no change.

## 2026-12-16 - Make the five open PRs mergeable in any order, and working once combined

**Branches:** PRs #38, #39, #40, #42 and #43 (this entry is identical in all five)

**Why this item:** every backlog item already had an open, CI-green PR, so this run
finished those PRs instead of opening a sixth. Each was green on its own, but together
they were not safe to merge.

**What was wrong**

- Every pair of PRs conflicted in `docs/SKILLS_EVIDENCE.md`, and most also in this log.
  #39 and #40 also conflicted in `README.md`. After any first merge, the others were blocked.
- #39 and #40 broke each other with no text conflict to warn about it. On a local merge
  of both:
  - the portability lint from #40 failed with 3 findings in the telematics models of #39
    (WP003 twice, WP006 once);
  - #40's parity job failed at `dbt build` (44 passed, 1 error, 23 skipped), because
    `stg_gps_events` reads streaming silver that a batch-only job does not produce.

**What changed**

- #39: the telematics models use `date_key`, `fixed_sum` and `round_fixed`. The two macro
  files are byte-identical to the ones in #40, so git merges them cleanly. `gps_km` and
  `gps_confirmation_rate` are cast back to DOUBLE, so their column types do not change.
- #40: every dbt build in `warehouse-portability.yml` excludes `source:silver.gps_events+`,
  as `lakehouse.yml` already does in #39. Without #39 the selector matches nothing, and dbt
  only prints a warning.
- All five: this log and the skills table are identical in every branch, and the README rows
  no longer touch the same lines. #38, #39 and #40 were brought up to date with `main`.
- README (#38): the verification ledger still said the engineering work was in unmerged
  draft PRs. #1-#23 were merged through PR #27 on 2026-11-23, so it now says that.

**Evidence** (local sandbox, 2 vCPU, Python 3.11, Java 21; all data **synthetic**)

- Merge simulation with `git merge-tree`, all 120 orders of the five PRs, as squash merges
  and as merge commits: before, 240 of 240 sequences hit a conflict. After, 0 of 240 did,
  and every order ended in the same file tree.
- On that combined tree:
  - the lint scanned 24 SQL files and found 0 problems;
  - the parity job's steps, 14 days x 300 orders/day: dbt-duckdb passed 44/44 nodes,
    dbt-snowflake on the fakesnow emulator passed 44/44 on the full and the incremental
    build, and 0 of 100,826 gold cells differed;
  - telematics, 3 days x 400 orders/day: dbt passed 68/68 nodes after each of the 3 waves,
    with 0 of 1,190 attempts different from the Python oracle and a largest distance error
    of 0.0005 km. Maven Central is not reachable from the sandbox, so there was no Kafka
    here: the job's own `parse()` and `silver()` ran in batch mode, and the too-late and
    replayed events were filtered out beforehand. The real broker run is the
    `Stream to lakehouse` check on #39;
  - one-off check, not in CI yet: the telematics models also built through dbt-snowflake on
    the emulator (68/68, full and incremental), and 0 of 74,207 cells in the 3 telematics
    facts differed from DuckDB;
  - tests: lakehouse 15 passed; streaming 17 passed and 1 skipped (needs a broker);
    portability 64 passed; MLOps 54 passed; observability 86 passed and 1 skipped (needs
    PostgreSQL).
- CI for each branch is in the checks and comments on its PR.

**Status:** COMPLETED & VERIFIED (combined tree locally, each branch by its own CI)

**Not done / honest limits:** the combined tree has not run in GitHub Actions, because that
needs the merges. The workflows with a `push` trigger on `main` (lakehouse, streaming,
portability, dispatch, frontend) run it after each merge; MLOps and observability run on
pull requests only. Next: add the telematics facts to the parity gate in CI.
