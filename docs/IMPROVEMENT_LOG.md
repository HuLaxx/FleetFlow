# FleetFlow improvement log

One entry per improvement PR. Every number below comes from a run that was
actually executed (CI or local) and the conditions are stated; synthetic data is
labelled as such. Status is one of **COMPLETED & VERIFIED**, **IMPLEMENTED BUT
NOT VERIFIED** or **BLOCKED**.

Context: a stack of open PRs (#1-#23) and the lakehouse PR (#25) already cover
the Backend Tests/lint fix (#1), the routing benchmark (#11, #20), Kafka
ingestion (#2, #7, #8) and the dispatch API (#4-#6). Entries here avoid
duplicating them.

## 2026-12-23 - AWS lake on an emulator: Kinesis to S3 with an idempotent checkpointed sink, Terraform applied in CI

**Branch:** `improve/aws-lake-emulator-20261223` (PR #45). The four backlog items
already had open, green PRs (#38, #39, #40, #42), so this run took the next gap:
the AWS Terraform module had only ever been validated.

**What changed**

- `data-engineering/aws_lake/` (package `fleetflow_aws_lake`):
  - Kinesis producer: batched `PutRecords` that retries only the failed entries.
  - Per-shard consumer: `GetRecords` -> GPS v1 validation (the same rules and
    rejection reasons as the Spark path) -> S3 raw/clean/quarantine objects ->
    DynamoDB compare-and-set checkpoint.
  - Object keys come from the batch's first sequence number, so a crash replay
    overwrites them. Per-batch manifests let a shorter replay delete orphaned
    objects.
  - Glue tables are declared explicitly, and partition registration is
    idempotent.
  - Curated hourly per-vehicle aggregates are de-duplicated on `event_id` and
    rebuilt per partition, so late data is handled.
  - A scenario and benchmark CLI.
- `infra/terraform/aws-lakehouse/`: opt-in `enable_stream_ingest` (default
  false) adds:
  - a KMS-encrypted Kinesis stream;
  - an encrypted on-demand DynamoDB checkpoint table;
  - a least-privilege consumer IAM policy;
  - outputs.

  `ci/emulator_override.tf` points the provider at a local moto server, and
  only CI copies it in.
- `.github/workflows/aws-lake-emulator.yml` runs:
  - unit tests with coverage;
  - `terraform apply` to moto server, then a re-plan that must report no changes;
  - a boto3 read-back of security settings;
  - the 12-check scenario;
  - a 20,000-event benchmark.

  The results are posted as a PR comment, with log tails on failure.

**Evidence** (CI, workflow `FleetFlow AWS lake (emulator)`,
[run 51438445110](https://github.com/HuLaxx/FleetFlow/actions/runs/51438445110)
on commit `612fbb1`, GitHub-hosted ubuntu-latest, Python 3.12, Terraform
1.10.5, AWS provider 6.75.0, moto 5.2.7. All data **synthetic**; no AWS account
was used.)

- Unit tests (moto in-process): 47 passed, 0 failed; 94.3% line+branch coverage
  of `fleetflow_aws_lake`. ruff is clean. Local runs (Python 3.13) gave the
  same 47 passed.
- Terraform:
  - 18 resources applied.
  - The first re-plan wanted 4 in-place updates: `tags_all` on both buckets,
    plus the bucket policy and the IAM policy, whose documents depend on the
    buckets.
  - After one more apply, the re-plan reported `No changes`.
- Read-back: 13/13 checks passed. They cover SSE-S3, all four public-access
  blocks, versioning, the 7/30/90-day expiry rules, the TLS-only policy being
  present, ACLs disabled, the KMS-encrypted 2-shard stream with 24 h
  retention, the checkpoint table keys, and the IAM policy (17 actions,
  12 resources, no wildcards).
- Scenario: 12/12 checks passed on the Terraform-created resources.
  - 3,215 records were produced: 3,000 valid, 150 duplicates, 25 invalid and
    40 late.
  - A crash injected after the S3 write was replayed onto the same keys. The
    raw layer then held exactly 3,215 lines.
  - A zombie consumer was fenced, and an idle re-run wrote nothing.
  - Partition registration created 3 partitions, then 0. The late events
    landed in the 2026-10-30 partition.
  - The curated layer had 3,040 unique events (valid + late). All 150
    duplicates were removed exactly once, and the curated rebuild was
    byte-identical.
  - 25/25 invalid events were quarantined with a reason.
- Benchmark: 20,000 events, 2 shards, batch size 250, one thread per shard.
  - Producer: 5,647 records/s. Consumer: 6,072 records/s.
  - Batch commit latency: p50 76.1 ms, p95 87.6 ms, p99 111.4 ms (81 batches).
  - These are emulator-bound numbers on a shared runner, not AWS performance.
  - A repeat on the docs commit (`fea7b1d`,
    [run 51439437059](https://github.com/HuLaxx/FleetFlow/actions/runs/51439437059))
    gave producer 5,200 and consumer 5,128 records/s, with p50 91.1, p95 108.5
    and p99 136.9 ms. Run-to-run variation on shared runners is roughly 20%.
- Earlier runs on this PR failed on emulator wiring, never on the pipeline
  logic, and each failure was fixed:
  - S3 Control bucket-tag calls needed an account-prefixed hostname.
  - The first re-plan drifted, as described above.
  - moto returned 403 on every object call while the TLS-only bucket policy was
    in place.

**Status:** COMPLETED & VERIFIED (on an emulator)

**Not done / honest limits:**

- moto evaluates bucket policies without request context, so CI removes the
  TLS-only policy after reading it back. Real S3 would evaluate it.
- IAM identity policies, shard throughput limits and KMS cryptography are not
  enforced by the emulator.
- Athena SQL is not executed.
- Nothing has been applied to a real AWS account.
- There is one consumer thread per shard, with no lease rebalancing or
  resharding.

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
