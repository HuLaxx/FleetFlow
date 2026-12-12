"""Command line: ``python -m fleetflow_mlops {generate,train,monitor}``.

``--expect`` flags turn a run into an assertion (exit 1 on mismatch) so CI can
prove both that good models are promoted and that bad ones are blocked.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fleetflow_observability.metrics import write_textfile

from . import pipeline, report, synthetic
from .gate import GatePolicy
from .registry import open_registry


def _series(args):
    series = synthetic.read_jsonl(args.data)
    if args.use_days:
        if args.use_days * 24 > len(series):
            raise SystemExit(f"--use-days {args.use_days} exceeds the {len(series) // 24} days in {args.data}")
        series = series[: args.use_days * 24]
    return series


def _write(args, rep: dict, metrics_text: str, md: str) -> None:
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(rep, indent=2, sort_keys=True, default=str) + "\n")
    if args.metrics_out:
        write_textfile(args.metrics_out, metrics_text)
    if args.summary_md:
        Path(args.summary_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.summary_md).write_text(md)
    print(md)


def cmd_generate(args) -> int:
    shift = None
    if args.shift_from_day:
        shift = synthetic.ShiftSpec(args.shift_from_day, args.shift_level, args.shift_late_peak)
    rows = synthetic.generate(args.days, seed=args.seed, shift=shift)
    synthetic.write_jsonl(rows, args.out)
    note = f" (shift from day {shift.from_day})" if shift else ""
    print(f"wrote {len(rows)} synthetic hourly rows to {args.out}{note}")
    return 0


def cmd_train(args) -> int:
    registry = open_registry(args.registry, args.name)
    policy = GatePolicy(max_p99_latency_ms=args.max_p99_ms)
    rep = pipeline.train_and_gate(
        _series(args), registry, kind=args.model, holdout_hours=args.holdout_hours, seed=args.seed, policy=policy,
        latency_calls=args.latency_calls, train_window_days=args.train_window_days,
    )  # fmt: skip
    _write(args, rep, report.gate_metrics(rep), report.gate_markdown(rep))
    if args.expect:
        got = "promote" if rep["gate"]["promote"] else "reject"
        if got != args.expect:
            print(f"EXPECTATION FAILED: gate decided {got}, expected {args.expect}; failed={rep['gate']['failed']}")
            return 1
    if args.expect_champion and rep["champion_after"] != args.expect_champion:
        print(f"EXPECTATION FAILED: champion is v{rep['champion_after']}, expected v{args.expect_champion}")
        return 1
    return 0


def cmd_monitor(args) -> int:
    registry = open_registry(args.registry, args.name)
    rep = pipeline.monitor(_series(args), registry, window_hours=args.window_hours)
    _write(args, rep, report.monitor_metrics(rep), report.monitor_markdown(rep))
    problems = []
    if args.expect_performance and rep["performance"] != args.expect_performance:
        problems.append(f"performance is {rep['performance']}, expected {args.expect_performance}")
    for col in args.expect_drift_alert or []:
        if col not in rep["drift_alerts"]:
            problems.append(f"expected a drift alert on {col}; alerts={rep['drift_alerts']}")
    if args.expect_no_drift_alerts and rep["drift_alerts"]:
        problems.append(f"expected no drift alerts; got {rep['drift_alerts']}")
    for p in problems:
        print("EXPECTATION FAILED: " + p)
    return 1 if problems else 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fleetflow_mlops", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="write a synthetic hourly demand series (JSONL)")
    g.add_argument("--out", required=True)
    g.add_argument("--days", type=int, default=84)
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--shift-from-day", type=int, default=0, help="start of a demand regime shift (0 = none)")
    g.add_argument("--shift-level", type=float, default=1.35)
    g.add_argument("--shift-late-peak", type=float, default=14.0)
    g.set_defaults(func=cmd_generate)

    def common(p):
        p.add_argument("--data", required=True, help="JSONL with hour_utc and order_count")
        p.add_argument("--use-days", type=int, default=0, help="only use the first N days of --data")
        p.add_argument("--registry", required=True, help="sqlite:///mlflow.db (MLflow) or a directory (local)")
        p.add_argument("--name", default="fleetflow-demand-forecast")
        p.add_argument("--report")
        p.add_argument("--metrics-out", help="Prometheus textfile (*.prom) to write atomically")
        p.add_argument("--summary-md")

    t = sub.add_parser("train", help="train, evaluate, gate, register and maybe promote")
    common(t)
    t.add_argument("--model", default="gbm", choices=("gbm", "ridge", "mean"))
    t.add_argument("--holdout-hours", type=int, default=168)
    t.add_argument("--seed", type=int, default=42)
    t.add_argument("--train-window-days", type=int, default=0, help="train only on origins in the last N days")
    t.add_argument("--latency-calls", type=int, default=1000)
    t.add_argument("--max-p99-ms", type=float, default=GatePolicy.max_p99_latency_ms)
    t.add_argument("--expect", choices=("promote", "reject"))
    t.add_argument("--expect-champion", help="registry version expected to hold the champion alias afterwards")
    t.set_defaults(func=cmd_train)

    m = sub.add_parser("monitor", help="score the champion on the latest window and check drift")
    common(m)
    m.add_argument("--window-hours", type=int, default=168)
    m.add_argument("--expect-performance", choices=("ok", "degraded"))
    m.add_argument("--expect-drift-alert", action="append", metavar="COLUMN")
    m.add_argument("--expect-no-drift-alerts", action="store_true")
    m.set_defaults(func=cmd_monitor)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
