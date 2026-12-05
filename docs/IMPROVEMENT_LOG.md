# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context: a stack of open PRs (#1-#23) and the lakehouse PR (#25) already cover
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
- Open PR #39 builds date keys with `replace(cast(... as varchar), '-', '')` and uses
  `round(sum(...))`. Whichever of #39 and #40 merges second will need those lines switched
  to `date_key` / `round_fixed`, or the WP003/WP006 lint fails.
