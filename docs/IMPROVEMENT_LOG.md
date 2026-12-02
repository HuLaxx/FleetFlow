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
