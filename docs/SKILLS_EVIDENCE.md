# Skills evidence

Each skill below points to the code that implements it and the evidence that it works.

- **verified** means a CI run on this repository exercised it.
- **implemented** means the code exists, but no run proves it end to end.
- **planned** means it is not built yet.

All data in these runs is synthetic. This is a personal project, and none of it describes work done for an employer.

Open PRs #38, #39, #40, #42 and #43 each extend this table; rows for another PR's work are listed as open until it merges.

| Skill | Where in the code | Evidence | Status |
| :--- | :--- | :--- | :--- |
| MLOps: champion/challenger promotion gate run in CI (baselines, champion on the same holdout, bias, latency) | [`gate.py`](../ml/mlops/fleetflow_mlops/gate.py) · [`pipeline.py`](../ml/mlops/fleetflow_mlops/pipeline.py) · [`scenario.sh`](../ml/mlops/ci/scenario.sh) · [`mlops-forecast.yml`](../.github/workflows/mlops-forecast.yml) | PR #43, [run 49025399206](https://github.com/HuLaxx/FleetFlow/actions/runs/49025399206): gbm promoted with holdout MAE 3.439 vs 4.173 for the best seasonal-naive baseline; a deliberately bad challenger (MAE 5.178) was rejected and the champion did not move | verified |
| Model registry (MLflow versions, `champion` / `previous_champion` aliases, rejected versions kept for audit) | [`registry.py`](../ml/mlops/fleetflow_mlops/registry.py) · [`registry_audit.py`](../ml/mlops/ci/registry_audit.py) | Same run, MLflow 3.18.1 on SQLite: 3 versions tagged passed / rejected / passed, champion -> v3, previous_champion -> v1; register -> load round trip tested for the gbm model | verified |
| Model monitoring: data and prediction drift (PSI, KS), live MAE vs promotion MAE, Prometheus alerts | [`drift.py`](../ml/mlops/fleetflow_mlops/drift.py) · [`report.py`](../ml/mlops/fleetflow_mlops/report.py) · [`model_alerts.yml`](../monitoring/alerts/model_alerts.yml) | Same run: after a synthetic demand shift the live MAE ratio was 2.620 and target PSI 0.929; a live Prometheus fired the degradation and drift alerts, and they resolved after retraining (ratio 0.992). 6 rules unit-tested with promtool | verified |
| Time-series forecasting: one-step-ahead, past-only features, leakage and train/serve skew tests, latency | [`features.py`](../ml/mlops/fleetflow_mlops/features.py) · [`modeling.py`](../ml/mlops/fleetflow_mlops/modeling.py) | Same run: 54 unit tests, 98% line+branch coverage. Single-request latency p50 1.550 ms, p95 1.612 ms, p99 2.255 ms (in-process, synthetic data). Not served by the API yet | verified (synthetic) |
| Streaming: Kafka + Spark Structured Streaming, watermarks, exactly-once file sink | [`data-engineering/streaming/`](../data-engineering/streaming/) · [`spark-streaming.yml`](../.github/workflows/spark-streaming.yml) | PR #33 (merged), against a real broker: 1,000 events plus 100 duplicates and 20 invalid events gave 1,000 silver rows and 20 quarantined. Synthetic benchmark: 15,414 events/s | verified |
| Kubernetes deployment tested in kind | [`k8s/`](../k8s/) · [`k8s-kind.yml`](../.github/workflows/k8s-kind.yml) | PR #32 (merged): the overlay was deployed to kind with PostGIS and Redpanda. Checks covered readiness, non-root read-only pods and self-healing after pod deletion | verified |
| Data observability: run metrics, dbt source freshness, alerts | [`data-engineering/observability/`](../data-engineering/observability/) · [`observability.yml`](../.github/workflows/observability.yml) | 87 tests, 98% coverage. A real `dbt source freshness` run went from stale to recovered, and Prometheus alerts fired and then resolved ([log](IMPROVEMENT_LOG.md)) | verified |
| Lakehouse: PySpark silver, dbt star schema, Airflow | [`data-engineering/lakehouse/`](../data-engineering/lakehouse/) · [`lakehouse.yml`](../.github/workflows/lakehouse.yml) | PR #28 (merged), CI-green on main | verified |
| Terraform (Azure lakehouse, AWS analytics) | [`infra/`](../infra/) | Only `terraform validate` and plan-review workflows; nothing is provisioned | implemented |
| Azure Databricks running the dbt models | [`data-engineering/databricks/`](../data-engineering/databricks/) | No workspace is configured | planned |
| Frontend loading, empty and error states; accessibility pass gated by axe-core | open PR #42 | Green in CI on PR #42 (axe-core: 0 violations on 10 audited views); moves to verified when it merges | implemented |
| Dispatch API end to end with p50/p95/p99 latency | open PR #38 | Green in CI on PR #38; moves to verified when it merges | implemented |
| Stream-to-lakehouse join (Kafka GPS silver in dbt) | open PR #39 | Green in CI on PR #39; moves to verified when it merges | implemented |
| Snowflake-compatible dbt (dbt-snowflake emulator build + DuckDB parity) | open PR #40 | Green in CI on PR #40; moves to verified when it merges. Not run on a live Snowflake account | implemented |
