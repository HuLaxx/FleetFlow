"""Command line: ``python -m fleetflow_aws_lake <command>``.

    scenario   end-to-end acceptance run (crash/replay, fencing, dedupe, catalog, curated)
    bench      produce + drain N synthetic events; throughput and p50/p95/p99 batch latency
    consume    drain every shard once (operational entry point)
    bootstrap  create resources with boto3 instead of Terraform (local emulator only)

Resource names come from ``--terraform-outputs`` (``terraform output -json``)
or the FLEETFLOW_* environment variables; ``AWS_ENDPOINT_URL`` selects an emulator.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .bootstrap import ensure_resources
from .config import LakeConfig
from .scenario import Lake, run_benchmark, run_scenario


def _config(args) -> LakeConfig:
    if args.terraform_outputs:
        return LakeConfig.from_terraform_outputs(args.terraform_outputs, region=args.region)
    return LakeConfig.from_env()


def _write(payload: dict, path: Path | None) -> None:
    text = json.dumps(payload, indent=2, default=str, sort_keys=True)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleetflow-aws-lake", description=__doc__.splitlines()[0])
    parser.add_argument("--terraform-outputs", type=Path, help="JSON from `terraform output -json`")
    parser.add_argument("--region", help="override the region from the outputs")
    parser.add_argument("--batch-size", type=int, default=250, help="GetRecords limit per batch")
    sub = parser.add_subparsers(dest="command", required=True)

    sc = sub.add_parser("scenario")
    sc.add_argument("--valid", type=int, default=3000)
    sc.add_argument("--duplicates", type=int, default=150)
    sc.add_argument("--invalid", type=int, default=25)
    sc.add_argument("--late", type=int, default=40)
    sc.add_argument("--report", type=Path)

    bench = sub.add_parser("bench")
    bench.add_argument("--events", type=int, default=20000)
    bench.add_argument("--report", type=Path)

    consume = sub.add_parser("consume")
    consume.add_argument("--report", type=Path)

    boot = sub.add_parser("bootstrap")
    boot.add_argument("--shards", type=int, default=2)

    args = parser.parse_args(argv)
    cfg = _config(args)

    if args.command == "bootstrap":
        if not cfg.endpoint_url:
            parser.error("bootstrap only runs against an emulator; set AWS_ENDPOINT_URL (use Terraform for AWS)")
        ensure_resources(cfg, shards=args.shards)
        print(json.dumps(asdict(cfg), indent=2))
        return 0

    lake = Lake(cfg, batch_size=args.batch_size)
    if args.command == "scenario":
        report = run_scenario(lake, valid=args.valid, duplicates=args.duplicates, invalid=args.invalid, late=args.late)
        _write(report.as_dict(), args.report)
        for check in report.checks:
            print(f"{'PASS' if check.passed else 'FAIL'}  {check.name}  ({check.detail})", file=sys.stderr)
        return 0 if report.passed else 1
    if args.command == "bench":
        _write(run_benchmark(lake, events=args.events), args.report)
        return 0
    runs = lake.consumer().consume_all()
    _write({"shards": [{**asdict(r), "event_dates": sorted(r.event_dates)} for r in runs]}, args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
