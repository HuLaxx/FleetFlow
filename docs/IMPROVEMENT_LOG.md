# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context: a stack of open PRs (#1-#23) and the lakehouse PR (#25) already cover
the Backend Tests/lint fix (#1), the routing benchmark (#11, #20), Kafka
ingestion (#2, #7, #8) and the dispatch API (#4-#6). Entries here avoid
duplicating them.

## 2026-12-30 - Streaming anomaly detection on GPS telemetry: stateful Spark, event-time timeouts, exactly-once alerts

**Branch:** `improve/telemetry-anomaly-20261230` (PR #47). All four backlog items
already had open, green PRs (#38, #39, #40, #42), and #43, #45 and #46 were also
open and green. None needed fixing, so this run took a gap that no branch covered:
FleetFlow had no anomaly detection, and no stateful streaming. Both appear in the
£70k+ data and ML engineering ads.

**What changed**

- `data-engineering/telemetry_anomaly/` (package `fleetflow_anomaly`):
  - `stream.py`: Kafka → the shared GPS v1 `parse()` → 2-minute watermark →
    `groupBy(vehicle_id).applyInPandasWithState` with `EventTimeTimeout` and the
    RocksDB state store → a `foreachBatch` sink that overwrites
    `alerts/batch_id=N`, so a replayed batch rewrites its own rows.
  - `detectors.py`, three pure detectors:
    - `gps_teleport`: implied speed net of accuracy radii, rejection of the bad
      fix, re-anchoring after 3 consecutive rejections;
    - `speed_spike`: EWMA z-score **and** a cross-check against the GPS track;
    - `signal_lost`: raised by the timeout while the vehicle is silent, or on
      resume, once, with the same alert id either way.
  - `reference.py`: a single pass over the log as stored (partition, offset), with
    an independent Python contract check. The stream must equal it exactly.
  - `synthetic.py`: a **synthetic** fleet with labelled anomalies whose magnitudes
    span the thresholds, plus hard negatives (motorway stretches, poor GPS, short
    gaps, out-of-order fixes, duplicates, invalid records).
  - `evaluate.py` + `gate.json`: precision, recall and F1, threshold sweeps, CI
    floors.
  - `scenario.py`, `bench.py`: a real-broker scenario (crash after batch 3,
    replay, idle re-run, second wave, gate) and a benchmark. Both also run on a
    file source.
- `.github/workflows/telemetry-anomaly.yml` has three jobs:
  - tests with Spark required, plus ruff and coverage;
  - a Kafka 3.9.1 service with three 3-partition topics, running the scenario
    and two benchmarks (200,000 records at 10,000 per batch; 40,000 at 1,000);
  - a job that combines coverage and posts one PR comment, with log tails on
    failure.
- Docs: [TELEMETRY_ANOMALY_DETECTION.md](TELEMETRY_ANOMALY_DETECTION.md), the
  package README, a README section, and skills evidence rows.

**Finding during the work:** the first spike detector (z-score only) raised 34
false alerts on a 60-vehicle, 120-minute synthetic set, all on motorway vehicles.
Once a reading was alerted, the baseline stopped learning and never caught up.
Adding the GPS-track cross-check took that to 0. The margin sweep keeps it
measured: on the CI scenario data, disabling the check gives 9 false positives.

**Evidence** (local, 2026-12-30: Python 3.11, OpenJDK 17, Spark 3.5.3 `local[2]`,
RocksDB state store, **file source replaying a Kafka-shaped log**; this sandbox
cannot reach a broker or Maven. All data **synthetic**.)

- Tests: 40 passed, 0 skipped with `FLEETFLOW_REQUIRE_SPARK=1`. They include
  parity at 1 and 12 micro-batches, crash and replay, an append-sink control that
  does duplicate, state across runs, and a timeout firing while a vehicle is
  silent. Line+branch coverage of `fleetflow_anomaly` is 85%. ruff is clean.
- Scenario (seed 7: 60 vehicles, 180 min, 21,307 records, about 500 per batch):
  11/11 checks passed.
  - A crash was injected after batch 3's sink write; the restart re-ran batch 3.
  - Spark produced 140 alerts and the reference 140, identical, after wave 1 and
    after both waves.
  - The idle re-run read 0 rows.
  - 85/85 invalid records were quarantined, and 560 late or duplicate fixes were
    skipped.
  - Scores:
    - teleport: P 1.000, R 0.955 (64/67);
    - spike: P 1.000, R 0.828 (48/58);
    - gap: P 1.000, R 1.000 (28/28).
  - All 13 misses are below the physical thresholds: jumps of 1.27-1.65 km and
    glitches of 85.6-97.2 km/h, plus one 127.8 km/h glitch on a vehicle already at
    motorway speed.
  - The timeout raised 8 of the 28 gaps while the vehicle was still silent, p50
    405 s / p95 494 s after its last fix.
- Benchmark (file source, 39,366 records, 100 vehicles, 20 batches of about
  2,000): 1,361 records/s. Micro-batch p50 1,197 / p95 1,893 / p99 4,726 ms. Peak
  state 100 rows. The alerts equal the reference. The single-threaded Python
  reference ran at 94,877 records/s on the same log.
- **CI, [run 52842262618](https://github.com/HuLaxx/FleetFlow/actions/runs/52842262618) on commit `39770ab`** (GitHub-hosted ubuntu-latest, Python 3.11,
  Temurin 17, Spark 3.5.3 `local[2]`, RocksDB state store, real Kafka 3.9.1 broker
  with 3-partition topics; synthetic data). The first run (52838865427) sat
  queued for about 2.5 h, as did every other workflow on the branch, and was then
  superseded and cancelled.
  - Tests: 40 passed, 0 failed, 0 skipped. Line+branch coverage is 85.1% from the
    tests and 95.8% combined with the Kafka scenario and benchmarks. ruff clean.
  - Real-broker scenario: 11/11 checks passed.
    - A crash was injected after batch 3's sink write; the restart re-ran batch 3.
    - Spark and the reference both produced 140 alerts, identical after wave 1
      and after both waves, with no alert id written twice.
    - The idle re-run read 0 rows.
    - 85/85 invalid records were quarantined, and 560 late or duplicate fixes
      were skipped (21,307 records over 3 partitions).
    - Detected via: fixes 112, resume 20, timeout 8.
    - Scores, identical to the local run:
      - teleport: P 1.000 / R 0.955 / F1 0.977;
      - spike: P 1.000 / R 0.828 / F1 0.906;
      - gap: P 1.000 / R 1.000 / F1 1.000.
    - Timeout alerts came p50 460 s / p95 509 s after the vehicle's last fix.
  - Benchmarks (Kafka → stateful detection → idempotent sink):
    - Throughput: 201,619 records over 200 vehicles, 21 batches of about 9,601:
      **4,082 records/s**. Micro-batch p50 2,025 / p95 2,666 / p99 5,665 ms; 200
      state rows; alerts equal the reference.
    - Latency: 39,434 records over 100 vehicles, 40 batches of about 986: 562
      records/s. Micro-batch p50 1,577 / p95 2,003 / p99 4,270 ms; alerts equal
      the reference.
    - Fixed per-batch overhead (checkpoint, state-store commit, Python worker
      round trip) dominates small batches.
    - The single-threaded Python reference ran at 38,215 records/s on the same
      log, without Kafka, the state store or checkpoints.

- Repeat on the docs commit `c55683d`
  ([run 52865428160](https://github.com/HuLaxx/FleetFlow/actions/runs/52865428160)):
  - The same 40 tests, 11/11 scenario checks and 140 = 140 alerts, with
    identical scores.
  - Throughput 3,395 records/s, micro-batch p50 2,372 / p95 3,240 / p99
    7,288 ms. Latency run: 496 records/s, p50 1,733 ms.
  - The Python reference ran at 30,590 records/s.
  - Throughput is about 17% below the first run on the same code path, which is
    shared-runner variance. Treat about 3,400-4,100 records/s as the range for
    this setup.

**Status:** COMPLETED & VERIFIED (real Kafka broker and Spark on a CI runner; synthetic data)

**Not done / honest limits:**

- Synthetic data only. The scores show the detectors find what the generator
  planted; they are not field accuracy.
- Spark's watermark is global, so heavy partition skew could raise `signal_lost`
  early. The 2-minute delay bounds that risk; it does not remove it.
- The alerts land in Parquet. They are not wired to the observability webhook
  sink or to Prometheus yet.
- Single-node Spark; not cluster numbers; nothing is deployed.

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
