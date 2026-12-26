# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context: a stack of open PRs (#1-#23) and the lakehouse PR (#25) already cover
the Backend Tests/lint fix (#1), the routing benchmark (#11, #20), Kafka
ingestion (#2, #7, #8) and the dispatch API (#4-#6). Entries here avoid
duplicating them.

## 2026-12-26 - Delta Lake medallion: exactly-once Kafka micro-batches, change-feed gold, delta-rs verification

**Branch:** `improve/delta-lakehouse-20261226` (PR #46). All four backlog items already
had open, green PRs (#38, #39, #40, #42), so this run took the next priority gap: no
Delta Lake anywhere in the repository, and the Databricks path had never written a
Delta table.

**What changed**

- `data-engineering/delta_lake/` (package `fleetflow_delta`):
  - Kafka → Spark `foreachBatch` → Delta bronze, quarantine and silver. Every write
    carries Delta transaction ids (stream app id, batch id), so a batch Spark replays
    after a crash skips what it already committed. The appends use the
    `txnAppId`/`txnVersion` writer options and the MERGE uses the session confs, on the
    batch's own session. (A review before the first CI run caught that the
    streaming batch arrives on a cloned session, where confs set on the driver's
    session would not reach the appends.)
  - Silver is an insert-only MERGE on `event_id`. It is partitioned by a generated
    `event_date` column, has CHECK constraints and the change data feed on.
  - Late data, with a 2 h bound:
    - a new event beyond the bound is quarantined;
    - a late copy of an event already in silver is dropped as a duplicate;
    - a late event inside the bound is merged.
  - Gold vehicle-hours are refreshed from the change feed. Only the touched keys are
    recomputed from a fixed snapshot, and the MERGE is tagged with the silver version.
  - OPTIMIZE ZORDER, VACUUM, time travel, a CLI, and a Databricks bundle job
    (`fleetflow_delta_gold`).
  - Independent checks: a pure-Python oracle computes the expected lake from the
    produced events, and delta-rs (a second Delta engine) re-reads every table. The
    oracle refuses a scenario whose outcome would depend on micro-batch boundaries;
    it caught that in the first draft of the scenario.
- `.github/workflows/delta-lakehouse.yml` has three jobs:
  - Spark + Delta tests (they fail rather than skip without a JVM), ruff and coverage;
  - a real Kafka 3.9.1 broker (KRaft, downloaded and SHA-512-checked, no Docker Hub)
    running the scenario and the benchmark;
  - a job that combines coverage and posts one updated PR comment, with log tails on
    failure.
- Docs: [DELTA_LAKEHOUSE.md](DELTA_LAKEHOUSE.md), README row, skills evidence rows.

**Evidence** (CI, workflow `FleetFlow Delta Lake medallion`, GitHub-hosted
ubuntu-latest, Python 3.11, Java 17, Spark 3.5.3 `local[2]`, delta-spark 3.2.1,
deltalake 1.1.4. All data **synthetic**; no cloud account or Databricks workspace.)

- [Run 52009411897](https://github.com/HuLaxx/FleetFlow/actions/runs/52009411897) on
  commit `2ab3252`:
  - Tests: 54 passed, 0 failed, 0 skipped. Coverage of `fleetflow_delta` is 72.3% from
    the tests and 95.0% combined with the Kafka scenario and benchmark (line+branch).
    ruff is clean. Locally (Python 3.13, no JVM) the 33 pure-Python tests pass and
    the Spark module skips.
  - Scenario against the real broker: 42/42 checks.
    - Wave 1 had 3,360 records: 3,000 valid, 300 duplicates and 60 contract
      violations (10 of each of the six reasons).
    - A crash injected after batch 2's silver commit: on replay, all three writes were
      skipped.
    - An idle re-run processed 0 batches and changed no table version.
    - Wave 2 had 635 records: 500 new, 60 late inside the bound, 25 beyond it and 50
      replays. A crash injected after the quarantine commit of batch 7: on replay,
      bronze and quarantine were skipped and silver was written.
    - The incremental gold refresh read 560 CDF rows and recomputed 20 vehicle-hours,
      10 of them corrected only by late data. It equalled a full rebuild, 0 rows
      differing.
    - OPTIMIZE took silver from 9 files to 1. The row count was unchanged, and the
      next gold refresh reported `no_data_change`.
    - Time travel to v10 returned the 3,000 wave-1 rows. VACUUM took silver from 10
      data files to 1.
    - delta-rs checks after waves 1 and 2 and after maintenance: bronze 3,995 rows for
      3,995 records, 0 repeated Kafka offsets, silver 3,560 = oracle, 0 duplicates,
      every column equal, quarantine reasons equal (25 `beyond_allowed_lateness`), gold
      20 rows = oracle = Python re-aggregation of silver.
  - Benchmark: 200,000 events, 50 vehicles, 3 partitions, 5,000 offsets per trigger
    (40 batches).
    - 1,421 events/s end to end. Per-batch commit p50 2,932 ms, p95 4,582 ms, p99
      5,345 ms.
    - Median ms per stage: bronze 573, classify 396, quarantine 460, silver MERGE
      1,233, bookkeeping 113.
    - The same 205,000 records at 20,000 offsets per trigger ran at 4,527 records/s
      (commit p50 3,742 ms). Per-commit fixed overhead dominates at small batches.
    - Gold full build: 100 keys in 3.3 s. Incremental after a 5,000-event late wave:
      100 keys from 5,000 CDF rows in 5.0 s.
    - OPTIMIZE: 41 files to 1.
- Before/after on the ingest path (same benchmark):
  - [Run 52007284679](https://github.com/HuLaxx/FleetFlow/actions/runs/52007284679)
    on `1b6a2ba`: 1,203 events/s, p50 3,602 / p95 5,271 / p99 5,915 ms.
  - Three changes followed: commit versions read from the log listing, a
    driver-side watermark, and merged counts. Throughput rose 18% and p50 fell 19%.
    Shared-runner variance on earlier PRs was about 20%, so treat this as indicative.
- Repeat on the docs commit `f3dd1d0`
  ([run 52010552615](https://github.com/HuLaxx/FleetFlow/actions/runs/52010552615)):
  - 54 tests and 42/42 scenario checks passed again.
  - 1,481 events/s; p50 2,815 / p95 4,468 / p99 5,180 ms.
  - 4,723 records/s at 20,000 offsets per trigger.
  - Gold: full 3.0 s, incremental 4.2 s.
- [Run 52008307954](https://github.com/HuLaxx/FleetFlow/actions/runs/52008307954) on
  `34c1592` failed one test. It asserted MERGE file-skipping counts, which OSS Delta
  does not record in the commit history. The test and the claim were removed, not
  weakened.

**Status:** COMPLETED & VERIFIED (open-source Delta Lake on a CI runner)

**Not done / honest limits:**

- Nothing ran on Databricks. The bundle job's script and parameters are tested, but
  `databricks bundle validate` and a workspace run need a workspace.
- At this scale the incremental gold refresh was slower than a full build (5.0 s vs
  3.3 s). The late wave touched all 100 keys, and the change-feed read and join cost
  more than they save on 205,000 rows. The design bounds the work by the keys
  touched, not by table size, but that benefit is not demonstrated here.
- Single-node Spark on a shared runner; these are not cluster numbers.
- Gold assumes silver is insert-only. Deletes would need a scoped
  `whenNotMatchedBySource`.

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
