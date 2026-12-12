"""Prometheus textfile metrics and Markdown summaries for gate and monitor runs.

Metrics reuse the exposition writer of ``data-engineering/observability`` so
model health lands in the same node_exporter textfile directory, Prometheus
and alert rules (``monitoring/alerts/model_alerts.yml``) as pipeline health.
"""

from __future__ import annotations

from fleetflow_observability.metrics import MetricFamily, render

from .drift import STATUS_CODE


def gate_metrics(report: dict) -> str:
    model = {"model": report["model_name"]}
    passed = MetricFamily("fleetflow_model_gate_passed", "1 if the latest candidate passed the promotion gate, else 0.")
    passed.add({**model, "model_kind": report["model_kind"]}, 1 if report["gate"]["promote"] else 0)
    ts = MetricFamily("fleetflow_model_gate_last_run_timestamp_seconds", "Unix time the latest gate run finished.")
    ts.add(model, report["finished_at_unix"])
    champion = MetricFamily("fleetflow_model_champion_version", "Registry version currently aliased 'champion'.")
    if report.get("champion_after"):
        champion.add(model, float(report["champion_after"]))
    mae = MetricFamily("fleetflow_model_candidate_holdout_mae", "Holdout MAE (orders/hour) of the latest candidate.")
    mae.add(model, report["candidate"]["mae"])
    base = MetricFamily("fleetflow_model_best_baseline_holdout_mae", "Holdout MAE of the best seasonal-naive baseline.")
    base.add({**model, "baseline": report["best_baseline"]}, report["baselines"][report["best_baseline"]]["mae"])
    lat = MetricFamily(
        "fleetflow_model_inference_latency_seconds",
        "Single-request latency of the latest candidate (feature build + predict), by benchmark percentile.",
    )
    # A gauge, not a summary: the percentiles come from one offline benchmark, so the
    # label is `percentile` (promtool reserves `quantile` for summaries).
    for pct in ("50", "95", "99"):
        lat.add({**model, "percentile": pct}, report["latency"][f"p{pct}_ms"] / 1000.0)
    return render([f for f in (passed, ts, champion, mae, base, lat) if f.samples])


def monitor_metrics(report: dict) -> str:
    model = {"model": report["model_name"]}
    mv = {**model, "version": str(report["champion_version"])}
    ts = MetricFamily(
        "fleetflow_model_monitor_last_run_timestamp_seconds", "Unix time the latest monitor run finished."
    )
    ts.add(model, report["finished_at_unix"])
    live = MetricFamily("fleetflow_model_live_mae", "Champion MAE on the latest labelled window.")
    live.add(mv, report["live"]["mae"])
    promo = MetricFamily("fleetflow_model_promotion_mae", "Holdout MAE the champion had when it was promoted.")
    promo.add(mv, report["promotion_mae"])
    ratio = MetricFamily("fleetflow_model_mae_degradation_ratio", "Live MAE divided by promotion MAE.")
    ratio.add(mv, report["mae_degradation_ratio"])
    psi = MetricFamily("fleetflow_model_drift_psi", "Population Stability Index vs the promotion reference profile.")
    ks = MetricFamily("fleetflow_model_drift_ks", "Two-sample Kolmogorov-Smirnov D vs the reference sample.")
    status = MetricFamily("fleetflow_model_drift_status_code", "Drift status per column: 0 ok, 1 warn, 2 alert.")
    for col in report["drift"]:
        labels = {**mv, "column": col["column"], "alerting": "true" if col["alerting"] else "false"}
        psi.add(labels, col["psi"])
        ks.add(labels, col["ks"])
        status.add(labels, STATUS_CODE[col["status"]])
    return render([ts, live, promo, ratio, psi, ks, status])


def gate_markdown(report: dict) -> str:
    gate = report["gate"]
    verdict = "PROMOTED to champion" if gate["promote"] else "REJECTED (champion unchanged)"
    w = report["window"]
    lines = [
        f"**`{report['model_kind']}` candidate -> v{report['registered_version']}: {verdict}**"
        f" (champion now v{report['champion_after'] or '-'})",
        "",
        f"Synthetic data. Train origins {w['train_start_utc'][:10]} to {w['train_end_utc'][:10]}"
        f" ({w['train_rows']} rows); holdout {w['holdout_start_utc'][:16]} to {w['holdout_end_utc'][:16]}"
        f" ({w['holdout_rows']} one-step-ahead forecasts).",
        "",
        "| Forecaster | MAE | RMSE | WAPE % | bias % |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    c = report["candidate"]
    lines.append(f"| **candidate ({report['model_kind']})** | {c['mae']:.3f} | {c['rmse']:.3f} | "
                 f"{c['wape_pct']:.2f} | {c['bias_pct']:+.2f} |")  # fmt: skip
    if report.get("champion_before"):
        ch = report["champion_before"]
        lines.append(f"| champion v{ch['version']} | {ch['mae']:.3f} | {ch['rmse']:.3f} | "
                     f"{ch['wape_pct']:.2f} | {ch['bias_pct']:+.2f} |")  # fmt: skip
    for name, m in sorted(report["baselines"].items(), key=lambda kv: kv[1]["mae"]):
        lines.append(f"| baseline {name} | {m['mae']:.3f} | {m['rmse']:.3f} | {m['wape_pct']:.2f} | "
                     f"{m['bias_pct']:+.2f} |")  # fmt: skip
    lat = report["latency"]
    lines += [
        "",
        f"Single-request latency over {lat['single_calls']} calls: p50 {lat['p50_ms']:.3f} ms, "
        f"p95 {lat['p95_ms']:.3f} ms, p99 {lat['p99_ms']:.3f} ms; batch {lat['batch_rows_per_s']:,.0f} rows/s.",
        "",
        "| Gate check | Result | Observed | Threshold |",
        "| --- | --- | ---: | ---: |",
    ]
    for chk in gate["checks"]:
        obs = "" if chk["observed"] is None else f"{chk['observed']:.4g}"
        thr = "" if chk["threshold"] is None else f"{chk['threshold']:.4g}"
        lines.append(f"| {chk['name']} | {'pass' if chk['passed'] else '**FAIL**'} | {obs} | {thr} |")
    return "\n".join(lines) + "\n"


def monitor_markdown(report: dict) -> str:
    w = report["window"]
    lines = [
        f"**Champion v{report['champion_version']} on {w['start_utc'][:16]} to {w['end_utc'][:16]}"
        f" ({w['hours']} h, synthetic): performance {report['performance'].upper()}**",
        "",
        f"Live MAE {report['live']['mae']:.3f} vs {report['promotion_mae']:.3f} at promotion: ratio "
        f"{report['mae_degradation_ratio']:.3f} (limit {report['degradation_limit']}).",
        "",
        "| Column | PSI | KS D | ref mean | live mean | status |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for col in report["drift"]:
        flag = col["status"] if col["status"] == "ok" else f"**{col['status']}**"
        if not col["alerting"]:
            flag += " (informational)"
        lines.append(f"| {col['column']} | {col['psi']:.3f} | {col['ks']:.3f} | {col['reference_mean']:.2f} | "
                     f"{col['current_mean']:.2f} | {flag} |")  # fmt: skip
    return "\n".join(lines) + "\n"
