# Skills evidence

Each skill below points to the code that implements it and the evidence that
it works. **verified** means a CI run on this repository exercised it.
**implemented** means the code exists but no run proves it end to end.
**planned** means it is not built yet. All data in these runs is synthetic.
This is a personal project: none of it describes work done for an employer.

| Skill | Where in the code | Evidence | Status |
| :--- | :--- | :--- | :--- |
| REST API integration testing, seeded end-to-end journey | [`dispatch_journey/journey.py`](../backend/src/dispatch_journey/journey.py) · [`test_dispatch_journey.py`](../backend/tests/test_api/test_dispatch_journey.py) · [`dispatch-e2e.yml`](../.github/workflows/dispatch-e2e.yml) | PR #38, [run 46188554818](https://github.com/HuLaxx/FleetFlow/actions/runs/46188554818): 45 tests passed; live journey 388 checks, 0 plan violations; `dispatch_journey` coverage 93% | verified |
| Measured API performance (p50/p95/p99, throughput) | [`stats.py`](../backend/src/dispatch_journey/stats.py) · [`run_dispatch_journey.py`](../backend/scripts/run_dispatch_journey.py) | Same run: `GET /routes/{id}` p50 3.7 / p95 4.4 / p99 7.1 ms (n=104, sequential); 361 req/s at concurrency 8 (p99 99.3 ms); [details](DISPATCH_API_E2E.md) | verified |
| Optimisation latency vs quality trade-off (OR-Tools CVRPTW) | [`route_optimizer.py`](../backend/src/optimization/route_optimizer.py) · [`test_search_strategies.py`](../backend/tests/test_optimization/test_search_strategies.py) | Same run: greedy descent preview p50 15.2 ms vs guided local search 5010 ms; greedy routes 0.6% to 9.6% longer (Haversine) across 3 CI runs | verified |
| Geospatial SQL (PostGIS) | [`orders.py` `_resolve_depot`](../backend/src/api/routes/orders.py) | Nearest-depot assignment checked for all 24 synthetic orders in run 46188554818 | verified |
| Data contracts / independent invariant checks | [`invariants.py`](../backend/src/dispatch_journey/invariants.py) | Unit tests cover each violation type; checked against PostGIS rows in run 46188554818 | verified |
| Streaming: Kafka + Spark Structured Streaming, watermarks, exactly-once file sink | [`data-engineering/streaming/`](../data-engineering/streaming/) · [`spark-streaming.yml`](../.github/workflows/spark-streaming.yml) | PR #33 (merged): real broker; 1,000 events + 100 duplicates + 20 invalid gave 1,000 silver / 20 quarantine; late events and replays dropped; 15,414 events/s synthetic benchmark (figure from the PR #33 job summary) | verified |
| Kubernetes deployment tested in kind | [`k8s/`](../k8s/) · [`k8s-kind.yml`](../.github/workflows/k8s-kind.yml) | PR #32 (merged): overlay deployed to kind with PostGIS and Redpanda; readiness, non-root read-only pods, self-healing after pod deletion | verified |
| Data observability: run metrics, dbt source freshness, alerts | [`data-engineering/observability/`](../data-engineering/observability/) · [`observability.yml`](../.github/workflows/observability.yml) | PR #29: 87 tests, 98% coverage; real `dbt source freshness` stale-to-recovered scenario; Prometheus alerts fire and resolve ([log](IMPROVEMENT_LOG.md)) | verified |
| Lakehouse: PySpark silver, dbt star schema, Airflow | [`data-engineering/lakehouse/`](../data-engineering/lakehouse/) · [`dbt_warehouse/`](../data-engineering/dbt_warehouse/) · [`lakehouse.yml`](../.github/workflows/lakehouse.yml) | PR #28 (merged, CI green) | verified |
| Kafka transactional outbox, replay and quarantine | [`reliability/`](../backend/src/reliability/) · [`kafka-replay.yml`](../.github/workflows/kafka-replay.yml) | "Real broker, consumer restart and durable quarantine" check green on PR #38 | verified |
| Terraform (Azure lakehouse, AWS analytics) | [`infra/`](../infra/) | `terraform validate` / plan-review workflows only; nothing provisioned | implemented |
| Azure Databricks running the dbt models | [`data-engineering/databricks/`](../data-engineering/databricks/) | No workspace configured | planned |
| Snowflake running the dbt models | [`dbt_warehouse/`](../data-engineering/dbt_warehouse/) | SQL written to be Snowflake-compatible; no account configured | planned |
| Stream-to-lakehouse join (streaming silver feeding dbt) | - | Next backlog item | planned |
