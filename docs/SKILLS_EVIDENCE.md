# Skills evidence

Each skill below points to the code that implements it and the evidence that it works.

- **verified** means a CI run on this repository exercised it.
- **implemented** means the code exists, but no run proves it end to end.
- **planned** means it is not built yet.

All data in these runs is synthetic. This is a personal project, and none of it describes work done for an employer.

Open PRs #38, #39 and #40 each extend this table; rows for their work are listed as open until they merge.

| Skill | Where in the code | Evidence | Status |
| :--- | :--- | :--- | :--- |
| Frontend reliability: explicit loading, empty, error and filtered-empty states (no fabricated zeros) | [`ui-state.ts`](../frontend/src/lib/ui-state.ts) · [`async-state.tsx`](../frontend/src/components/ui/async-state.tsx) · [`orders-panel.tsx`](../frontend/src/components/dashboard/orders-panel.tsx) · [`ui-states.spec.ts`](../frontend/e2e/ui-states.spec.ts) | PR #42, [run 48402387192](https://github.com/HuLaxx/FleetFlow/actions/runs/48402387192): 6 unit tests and 7 Chromium tests passed against the production build. One of them runs with the API really offline, with no mocks | verified |
| Web accessibility (WCAG 2.1 A/AA): keyboard focus management, landmarks, ARIA state, reduced motion | [`optimize-routes-dialog.tsx`](../frontend/src/components/dashboard/optimize-routes-dialog.tsx) · [`site-header.tsx`](../frontend/src/components/site/site-header.tsx) · [`a11y-audit.spec.ts`](../frontend/e2e/a11y-audit.spec.ts) · [`frontend-ux-a11y.yml`](../.github/workflows/frontend-ux-a11y.yml) | Same run: axe-core 4.10.3 found 0 violations on 10 audited views, and serious or critical findings now fail CI. The first run ([48401715678](https://github.com/HuLaxx/FleetFlow/actions/runs/48401715678)) caught 1 serious rule on `/`, which was fixed. No manual screen-reader test has been done | verified (automated) |
| CI that reports to the PR: test results, audit table, log tails | [`render_ux_report.py`](../frontend/e2e/ci/render_ux_report.py) | The comment is posted and updated on PR #42 by every run | verified |
| Streaming: Kafka + Spark Structured Streaming, watermarks, exactly-once file sink | [`data-engineering/streaming/`](../data-engineering/streaming/) · [`spark-streaming.yml`](../.github/workflows/spark-streaming.yml) | PR #33 (merged), against a real broker: 1,000 events plus 100 duplicates and 20 invalid events gave 1,000 silver rows and 20 quarantined. Synthetic benchmark: 15,414 events/s | verified |
| Kubernetes deployment tested in kind | [`k8s/`](../k8s/) · [`k8s-kind.yml`](../.github/workflows/k8s-kind.yml) | PR #32 (merged): the overlay was deployed to kind with PostGIS and Redpanda. Checks covered readiness, non-root read-only pods and self-healing after pod deletion | verified |
| Data observability: run metrics, dbt source freshness, alerts | [`data-engineering/observability/`](../data-engineering/observability/) · [`observability.yml`](../.github/workflows/observability.yml) | 87 tests, 98% coverage. A real `dbt source freshness` run went from stale to recovered, and Prometheus alerts fired and then resolved ([log](IMPROVEMENT_LOG.md)) | verified |
| Lakehouse: PySpark silver, dbt star schema, Airflow | [`data-engineering/lakehouse/`](../data-engineering/lakehouse/) · [`lakehouse.yml`](../.github/workflows/lakehouse.yml) | PR #28 (merged), CI-green on main | verified |
| Terraform (Azure lakehouse, AWS analytics) | [`infra/`](../infra/) | Only `terraform validate` and plan-review workflows; nothing is provisioned | implemented |
| Azure Databricks running the dbt models | [`data-engineering/databricks/`](../data-engineering/databricks/) | No workspace is configured | planned |
| Dispatch API end to end with p50/p95/p99 latency | open PR #38 | Green in CI on PR #38; moves to verified when it merges | implemented |
| Stream-to-lakehouse join (Kafka GPS silver in dbt) | open PR #39 | Green in CI on PR #39; moves to verified when it merges | implemented |
| Snowflake-compatible dbt (dbt-snowflake emulator build + DuckDB parity) | open PR #40 | Green in CI on PR #40; moves to verified when it merges. Not run on a live Snowflake account | implemented |
