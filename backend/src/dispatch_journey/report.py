"""Render a journey report (dict form) as Markdown for PR comments and docs."""

from typing import Any


def _ms(summary: dict[str, Any], key: str) -> str:
    value = summary.get(key)
    return "-" if value is None else f"{value:.1f}"


def render_markdown(report: dict[str, Any], *, conditions: str = "") -> str:
    scenario = report["scenario"]
    result = "PASSED" if report["passed"] else "FAILED"
    checks = sum(step["ok"] for step in report["steps"])
    lines = [
        (
            f"**Result:** {result} - {checks} checks passed, "
            f"{len(report['violations'])} plan violations."
        ),
        "",
        (
            f"Synthetic scenario: seed {scenario['seed']}, route date {scenario['route_date']}, "
            f"{scenario['depots']} depots, {scenario['vehicles']} vans, "
            f"{scenario['orders']} orders."
        ),
    ]
    if conditions:
        lines.append(f"Conditions: {conditions}")
    if report.get("error"):
        lines += ["", f"**Error:** `{report['error']}`"]
    if report["violations"]:
        lines += ["", "**Plan violations:**", *[f"- {item}" for item in report["violations"][:20]]]

    lines += [
        "",
        "| Endpoint (sequential) | n | p50 ms | p95 ms | p99 ms | max ms |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, summary in report["latency"].items():
        lines.append(
            f"| `{name}` | {summary.get('n', 0)} | {_ms(summary, 'p50_ms')} | "
            f"{_ms(summary, 'p95_ms')} | {_ms(summary, 'p99_ms')} | {_ms(summary, 'max_ms')} |"
        )

    plans = report.get("plans") or {}
    if plans:
        lines += [
            "",
            "| Depot | Strategy | Budget ms | Server solve ms | Routes | Distance km |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
        ]
        for depot, plan in plans.items():
            for strategy, preview in plan.get("preview", {}).items():
                solver = preview.get("solver", {})
                lines.append(
                    f"| {depot} | {strategy} | {solver.get('time_limit_ms', '-')} | "
                    f"{solver.get('solve_ms', '-')} | {preview['routes']} | "
                    f"{preview['distance_km']} |"
                )

    load = report.get("load") or {}
    if load:
        summary = load.get("latency", {})
        lines += [
            "",
            (
                f"Concurrent reads `{load['endpoint']}`: {load['requests']} requests at "
                f"concurrency {load['concurrency']}, {load['failures']} failures, "
                f"{load['throughput_rps']} req/s; p50 {_ms(summary, 'p50_ms')} ms, "
                f"p95 {_ms(summary, 'p95_ms')} ms, p99 {_ms(summary, 'p99_ms')} ms."
            ),
        ]
    lines += [
        "",
        (
            "Percentiles are nearest-rank over client-observed wall time; with n < 100, "
            "p99 is the maximum observed sample."
        ),
    ]
    return "\n".join(lines) + "\n"
