# Skills evidence

Each skill below points to the code that implements it and the evidence that
it works. **verified** means a CI run on this repository exercised it.
**implemented** means the code exists but no run proves it end to end.
**planned** means it is not built yet. All data in these runs is synthetic.
This is a personal project: none of it describes work done for an employer.

| Skill | Where in the code | Evidence | Status |
| :--- | :--- | :--- | :--- |
| Stream-to-lakehouse join: Kafka GPS silver feeding dbt, joined with batch delivery attempts | [`stream_to_lakehouse.py`](../data-engineering/streaming/stream_to_lakehouse.py) · [`models/telematics/`](../data-engineering/dbt_warehouse/models/telematics/) · [`stream-lakehouse.yml`](../.github/workflows/stream-lakehouse.yml) | PR #39, [run 46966885724](https://github.com/HuLaxx/FleetFlow/actions/runs/46966885724): 1,190 attempts joined to 4,169 pings, 0 rows differ from an independent Python oracle; dbt 62/62 nodes passed after each of 3 waves; [details](STREAM_TO_LAKEHOUSE.md) | verified |
| Late data and idempotent sinks across stream and warehouse (watermark, replays, incremental `unique_key` + lookback) | [`gps_structured_stream.py`](../data-engineering/streaming/gps_structured_stream.py) · [`fct_gps_pings.sql`](../data-engineering/dbt_warehouse/models/telematics/fct_gps_pings.sql) | Same run: 20/20 late-but-in-watermark pings reached gold, 0/15 too-late pings, 30 replays not duplicated, an empty re-run changed nothing | verified |
| Data quality in dbt: reconciliation, grain and relationship tests, source freshness on a stream | [`telematics/schema.yml`](../data-engineering/dbt_warehouse/models/telematics/schema.yml) · [`tests/`](../data-engineering/dbt_warehouse/tests/) · [`sources.yml`](../data-engineering/dbt_warehouse/models/sources.yml) | Same run: silver↔gold reconciliation test passed; `dbt source freshness` on `silver.gps_events` PASS (warn 30 min / error 2 h SLA) | verified |
| Streaming: Kafka + Spark Structured Streaming, watermarks, exactly-once file sink | [`data-engineering/streaming/`](../data-engineering/streaming/) · [`spark-streaming.yml`](../.github/workflows/spark-streaming.yml) | PR #33 (merged): real broker; 1,000 events + 100 duplicates + 20 invalid gave 1,000 silver / 20 quarantine; late events and replays dropped; 15,414 events/s synthetic benchmark (figure from the PR #33 job summary) | verified |
| Kubernetes deployment tested in kind | [`k8s/`](../k8s/) · [`k8s-kind.yml`](../.github/workflows/k8s-kind.yml) | PR #32 (merged): overlay deployed to kind with PostGIS and Redpanda; readiness, non-root read-only pods, self-healing after pod deletion | verified |
| Data observability: run metrics, dbt source freshness, alerts | [`data-engineering/observability/`](../data-engineering/observability/) · [`observability.yml`](../.github/workflows/observability.yml) | PR #29: 87 tests, 98% coverage; real `dbt source freshness` stale-to-recovered scenario; Prometheus alerts fire and resolve ([log](IMPROVEMENT_LOG.md)) | verified |
| Lakehouse: PySpark silver, dbt star schema, Airflow | [`data-engineering/lakehouse/`](../data-engineering/lakehouse/) · [`dbt_warehouse/`](../data-engineering/dbt_warehouse/) · [`lakehouse.yml`](../.github/workflows/lakehouse.yml) | PR #28 (merged, CI green); still green on PR #39 with the stream models excluded | verified |
| Terraform (Azure lakehouse, AWS analytics) | [`infra/`](../infra/) | `terraform validate` / plan-review workflows only; nothing provisioned | implemented |
| Azure Databricks running the dbt models | [`data-engineering/databricks/`](../data-engineering/databricks/) | No workspace configured | planned |
| Snowflake running the dbt models | [`dbt_warehouse/`](../data-engineering/dbt_warehouse/) | SQL uses cross-database macros and functions that exist on Snowflake; no account configured, never run there | planned |
| Dispatch API end to end with p50/p95/p99 latency | open PR #38 | Green in CI on PR #38; added to this table when it merges | implemented |
