# Forecast MLOps: promotion gate, model registry, drift monitoring

`fleetflow_mlops` is the part of FleetFlow that decides whether a new hourly
demand forecaster may replace the one in service, and notices when the one in
service stops being good enough. It implements the acceptance rules written
down in [`ml/EVALUATION_V2.md`](../EVALUATION_V2.md): reject models that do not
beat the baseline, and track drift before trusting a model.

**All data here is synthetic** (seeded Poisson counts with daily and weekly
seasonality, a slow trend and an optional regime shift; see
[`synthetic.py`](fleetflow_mlops/synthetic.py)). None of the numbers below
describe real FleetFlow orders, and none of this work was done for an employer.

## What it does

```
             +-----------------+    chronological holdout (last 168 h, one-step-ahead)
 hourly  --> | past-only       | --> candidate (gbm / ridge / mean) ----+
 counts      | features        |     4 seasonal-naive baselines --------+--> promotion gate --> registry
             | (train & serve  |     current champion, same holdout ----+    (6 checks)         new version,
             |  paths tested   |                                                                 'champion' alias
             |  for skew)      |                                                                 moves only on pass
             +-----------------+
                                         champion + reference profile
 latest labelled week ------------------------------------------------> monitor
                                                                         PSI / KS per column, live MAE vs
                                                                         promotion MAE --> Prometheus textfile
                                                                         --> monitoring/alerts/model_alerts.yml
```

| Piece | File | Notes |
| :--- | :--- | :--- |
| Features | [`features.py`](fleetflow_mlops/features.py) | Lags 1/2/24/48/168, rolling 24 h and 168 h stats, calendar. A single-request path and a batch path, tested to agree row for row (train/serve skew) and to ignore every count at or after the forecast hour (leakage). |
| Models and evaluation | [`modeling.py`](fleetflow_mlops/modeling.py) | scikit-learn `HistGradientBoostingRegressor` (Poisson loss), ridge, and a training-mean model that exists only to prove the gate blocks bad challengers. Baselines are the same four rules as [`ml/evaluation/demand_baselines.py`](../evaluation/demand_baselines.py) (a test checks they match). |
| Promotion gate | [`gate.py`](fleetflow_mlops/gate.py) | Valid predictions; >= 168 holdout hours; MAE at least 5% below the best baseline; at least 2% below the champion **re-scored on the same holdout**; absolute bias <= 10%; single-request p99 latency <= 50 ms. |
| Registry | [`registry.py`](fleetflow_mlops/registry.py) | `MlflowRegistry`: each candidate is an MLflow run (params, metrics, model, drift reference profile, gate report) registered as a model version; the `champion` alias moves only when the gate passes, the old champion becomes `previous_champion`, rejected versions stay tagged `gate=rejected` for audit. MLflow 3 stores scikit-learn models with skops; the one type it will not load by default (HistGradientBoosting tree nodes) is allowed by name because the registry only loads models it trained itself. `LocalRegistry`: same interface on a directory, for laptops and tests. |
| Drift | [`drift.py`](fleetflow_mlops/drift.py) | PSI (decile edges stored at promotion) and two-sample KS for every feature, the target and the predictions. PSI >= 0.10 warns, >= 0.25 alerts. Rolling aggregates are exported but never alert: on a normal week their PSI was above 7 because they barely vary within a week. |
| Metrics and alerts | [`report.py`](fleetflow_mlops/report.py), [`model_alerts.yml`](../../monitoring/alerts/model_alerts.yml) | Prometheus textfiles written with the existing [`fleetflow_observability`](../../data-engineering/observability/) writer. Six alert rules (degradation, significant/moderate drift, gate rejected, slow inference, monitor not running), unit-tested with `promtool test rules`. |

## Run it

```bash
pip install -e data-engineering/observability -e "ml/mlops[mlflow,test]"
cd ml/mlops
python -m pytest                                    # unit tests (MLflow test skips if mlflow is absent)
bash ci/scenario.sh /tmp/mlops /tmp/mlops/registry  # local directory registry
bash ci/scenario.sh /tmp/mlops sqlite:////tmp/mlops/mlflow.db   # MLflow registry
```

`ci/scenario.sh` is the end-to-end story CI runs:

1. Train a gradient-boosting model on weeks 1-8: promoted as the first champion.
2. Train the training-mean model on the same data: rejected, champion unchanged.
3. Monitor the champion on week 9 (same regime): performance ok, no drift alert.
4. Monitor it on week 10, after demand jumps 35% and a late-evening peak appears:
   MAE degradation and drift alerts on the target and the recent lags.
5. Retrain on the 14 post-shift days: beats the degraded champion on the same
   holdout and is promoted.
6. Monitor the new champion on the following week: healthy again.

Each `--expect` flag turns a step into an assertion, so a gate that stops
blocking bad models, or a monitor that stops seeing the shift, fails CI.

## CI

[`.github/workflows/mlops-forecast.yml`](../../.github/workflows/mlops-forecast.yml)
runs lint and the unit tests (the MLflow registry test is required, not
skippable), `promtool check rules` / `test rules`, the scenario against an
MLflow registry on SQLite, an audit of the resulting registry, and a live
node_exporter + Prometheus run that checks the model alerts fire in step 4 and
resolve after step 6. Results are posted on the pull request. Measured numbers
are recorded in [`docs/IMPROVEMENT_LOG.md`](../../docs/IMPROVEMENT_LOG.md).

## Limits

- Synthetic data only. The regime shift is one designed scenario, not a study
  of real demand changes.
- The champion is not yet served by the FastAPI backend; the latency figure is
  an in-process benchmark of feature building plus `predict`, not an HTTP
  round trip.
- No scheduler runs the monitor; the Airflow wiring is the next step. The
  `FleetflowModelMonitorNotRunning` rule is there for when it does.
