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

## 2026-12-12 - Forecast MLOps: champion/challenger gate, MLflow registry, drift monitoring

**Branch:** `improve/forecast-mlops-gate-20261212` · PR #43

**Why this item:** the four backlog items are all in open, CI-green PRs (#38, #39,
#40, #42), so this run took the next gap from the skill targets: MLOps (model
registry, evaluation gate in CI, drift and performance monitoring) on top of the
existing time-series forecasting code. It implements acceptance gates 4 and 6 of
`ml/EVALUATION_V2.md`.

**What changed**

- `ml/mlops/` (package `fleetflow_mlops`, new):
  - past-only hourly features with a single-request (serving) path and a batch
    (training) path, tested to agree row for row, plus a leakage test;
  - candidates (`HistGradientBoostingRegressor` with Poisson loss, ridge, and a
    training-mean model that exists only to prove the gate blocks bad models),
    scored one step ahead on a chronological 168 h holdout against the four
    seasonal-naive rules of `ml/evaluation/demand_baselines.py` (a test asserts
    they match);
  - a six-check promotion gate (valid predictions, holdout size, MAE >= 5% below
    the best baseline, >= 2% below the champion re-scored on the same holdout,
    |bias| <= 10%, single-request p99 <= 50 ms);
  - an MLflow model registry (run per candidate with params, metrics, model, drift
    reference profile and gate report; `champion` / `previous_champion` aliases;
    rejected versions kept with `gate=rejected`) and a directory registry with the
    same interface;
  - PSI and KS drift per feature, target and prediction against the profile stored
    at promotion, live MAE vs promotion MAE, Prometheus textfile metrics through
    the existing `fleetflow_observability` writer.
- `monitoring/alerts/model_alerts.yml`: 6 rules (performance degraded, significant
  and moderate drift, gate rejected, slow inference, monitor not running) and
  `promtool` unit tests in `monitoring/alerts/tests/model_alerts_test.yml`.
- `.github/workflows/mlops-forecast.yml`: lint and unit tests (MLflow registry
  tests required, not skippable), promtool, an end-to-end scenario against MLflow
  on SQLite, a registry audit and a live node_exporter + Prometheus check; results
  posted on the PR with log tails on failure.
- `data-engineering/observability/ci/assert_prometheus_alerts.py`: the printed
  alert summary now also shows model labels (no behaviour change).

**Evidence**

- CI, workflow `Forecast MLOps (gate, registry, drift)`,
  [run 49025399206](https://github.com/HuLaxx/FleetFlow/actions/runs/49025399206)
  on commit `dbe6510` (GitHub-hosted ubuntu-latest, Python 3.12.16, MLflow 3.18.1,
  scikit-learn 1.10.0, numpy 2.5.5, pandas 3.1.2; all data **synthetic**):
  - `unit`: 54 passed, 0 failed, 0 skipped (both MLflow registry tests ran);
    line+branch coverage of `fleetflow_mlops` 98%; ruff 0.16.9 and black 26.5.1 clean.
  - `promtool` (Prometheus v2.53.2): `check config`, `check rules` and
    `test rules` passed (4 test groups, 6 rules).
  - `e2e` scenario (98 synthetic days, demand x1.35 plus a 20:00-23:59 peak from day 63):

    | Step | Result |
    | :--- | :--- |
    | 1. gbm v1, weeks 1-8 | promoted: holdout MAE 3.439 vs best baseline (same hour last week) 4.173, 17.6% lower; bias -9.3% |
    | 2. training-mean v2 | rejected: MAE 5.178 failed `beats_best_baseline` and `beats_champion`; champion stayed v1 |
    | 3. monitor v1, week 9 | ok: live MAE 3.394, ratio 0.987; no alerting column drifted (target PSI 0.054) |
    | 4. monitor v1, week 10 (shifted) | degraded: live MAE 9.009, ratio 2.620; PSI target 0.929, lag_1 0.896; prediction PSI only 0.158 |
    | 5. gbm v3, 14 post-shift days | promoted: MAE 4.784 vs v1 9.386 on the same holdout and best baseline 5.286 |
    | 6. monitor v3, week 14 | ok: ratio 0.992; target PSI 0.058 |

  - Registry audit (MLflow on SQLite): versions 1-3 tagged passed / rejected /
    passed, `champion` -> v3, `previous_champion` -> v1.
  - Single-request latency of gbm v1 (feature build + predict, 1,000 calls,
    in-process): p50 1.550 ms, p95 1.612 ms, p99 2.255 ms; batch predict 66,306
    rows/s. Runner noise is large: the same model measured p99 5.507 ms and
    2.262 ms in earlier runs of this PR.
  - Live node_exporter v1.8.2 + Prometheus v2.53.2: stage A fired only
    `FleetflowModelGateRejected`; stage B fired `FleetflowModelPerformanceDegraded`
    and `FleetflowModelDriftSignificant` for target, lag_1, lag_2, lag_24 and
    lag_48, not for the informational `mean_168`, with `FleetflowModelDriftModerate`
    pending for prediction; stage C resolved them all, leaving only a pending
    moderate-drift alert on v3's predictions (PSI 0.104).
  - Fixed on the way: MLflow 3.18 saves scikit-learn models with skops and refused
    the HistGradientBoosting tree type (now trusted by name, with a gbm
    register -> load round-trip test); MLflow 3 returns integer versions (audit
    compared strings); `promtool check metrics` rejects a `quantile` label on a
    gauge (renamed to `percentile`).
- Local (Python 3.13, scikit-learn 1.9.1, no MLflow): 52 passed, 2 skipped (the
  MLflow cases); `ci/scenario.sh` with the directory registry gave the same MAE
  and PSI values as CI.
- The `Pipeline observability` workflow also ran (shared script touched) and passed.

**Status:** COMPLETED & VERIFIED

**Not done / honest limits:** synthetic data only, and the shift is one designed
scenario. The gbm under-forecasts by about 8-9% on rising demand (trees do not
extrapolate a trend); the gate allows up to 10%. The champion is not served by
the FastAPI backend yet, so latency is an in-process benchmark, not an HTTP round
trip. No scheduler runs the monitor yet. Rolling-aggregate features are exported
but not alerted on, because their PSI was above 7 on a week with no change.
