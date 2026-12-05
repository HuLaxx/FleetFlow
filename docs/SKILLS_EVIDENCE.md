# Skills evidence

Each skill below points to the code that implements it and the evidence that it works.

- **verified** means a CI run on this repository exercised it.
- **implemented** means the code exists, but no run proves it end to end.
- **planned** means it is not built yet.

All data in these runs is synthetic. This is a personal project, and none of it describes work done for an employer.

| Skill | Where in the code | Evidence | Status |
| :--- | :--- | :--- | :--- |
| Snowflake-compatible dbt: portable macros, the dbt-snowflake adapter in CI, and row-level parity with DuckDB | [`portable_dates.sql`](../data-engineering/dbt_warehouse/macros/portable_dates.sql) · [`portable_numbers.sql`](../data-engineering/dbt_warehouse/macros/portable_numbers.sql) · [`warehouse_portability/`](../data-engineering/warehouse_portability/) · [`warehouse-portability.yml`](../.github/workflows/warehouse-portability.yml) | PR #40, [run 47568817283](https://github.com/HuLaxx/FleetFlow/actions/runs/47568817283) (pinned toolchain: dbt-snowflake 1.12.6, fakesnow 0.13.2, sqlglot 30.35.0): the same 14-day synthetic silver data was built with dbt-duckdb and with dbt-snowflake against the fakesnow emulator. Both the full build and the incremental re-run passed all 44 nodes. sqlglot parsed all 44 compiled files as Snowflake with 0 findings. 0 of 100,826 gold cells differed. The first run ([47567460293](https://github.com/HuLaxx/FleetFlow/actions/runs/47567460293)) found 3 differing KPI cells, which were fixed with fixed-point rounding | verified (emulator) |
| Data quality as code: SQL portability lint in CI | [`lint.py`](../data-engineering/warehouse_portability/lint.py) | Same run: 64 unit tests passed, 89% line+branch coverage. 16 model and test files scanned, 0 findings. The tests show that the pre-PR `dim_date` and KPI SQL is flagged on the exact lines | verified |
| Snowflake on a live account | [`profiles.yml`](../data-engineering/dbt_warehouse/profiles.yml) (`snowflake` target) · `live` job in [`warehouse-portability.yml`](../.github/workflows/warehouse-portability.yml) | The job is wired up but skipped in every run so far, because no `SNOWFLAKE_*` repository secrets exist. Nothing has run on Snowflake's own engine | planned |
| Streaming: Kafka + Spark Structured Streaming, watermarks, exactly-once file sink | [`data-engineering/streaming/`](../data-engineering/streaming/) · [`spark-streaming.yml`](../.github/workflows/spark-streaming.yml) | PR #33 (merged), against a real broker: 1,000 events plus 100 duplicates and 20 invalid events gave 1,000 silver rows and 20 quarantined. Late events and replays were dropped. Synthetic benchmark: 15,414 events/s (from the PR #33 job summary) | verified |
| Kubernetes deployment tested in kind | [`k8s/`](../k8s/) · [`k8s-kind.yml`](../.github/workflows/k8s-kind.yml) | PR #32 (merged): overlay deployed to kind with PostGIS and Redpanda. Checks covered readiness, non-root read-only pods and self-healing after pod deletion | verified |
| Data observability: run metrics, dbt source freshness, alerts | [`data-engineering/observability/`](../data-engineering/observability/) · [`observability.yml`](../.github/workflows/observability.yml) | PR #29 (merged): 87 tests, 98% coverage. A real `dbt source freshness` run went from stale to recovered, and Prometheus alerts fired and then resolved ([log](IMPROVEMENT_LOG.md)) | verified |
| Lakehouse: PySpark silver, dbt star schema, Airflow | [`data-engineering/lakehouse/`](../data-engineering/lakehouse/) · [`dbt_warehouse/`](../data-engineering/dbt_warehouse/) · [`lakehouse.yml`](../.github/workflows/lakehouse.yml) | PR #28 (merged). Still green on PR #40: 148,506 silver rows reconcile to 148,506 gold rows, and dbt passes 44/44 on both the full and the incremental build | verified |
| Terraform (Azure lakehouse, AWS analytics) | [`infra/`](../infra/) | Only `terraform validate` and plan-review workflows; nothing is provisioned | implemented |
| Azure Databricks running the dbt models | [`data-engineering/databricks/`](../data-engineering/databricks/) | No workspace is configured | planned |
| Dispatch API end to end with p50/p95/p99 latency | open PR #38 | Green in CI on PR #38; this row moves to verified when it merges | implemented |
| Stream-to-lakehouse join (Kafka GPS silver in dbt) | open PR #39 | Green in CI on PR #39; this row moves to verified when it merges | implemented |
