"""Command line for the Delta lake: ingest from Kafka, refresh gold, run maintenance.

    python -m fleetflow_delta.cli ingest --root /tmp/lake --bootstrap 127.0.0.1:9092
    python -m fleetflow_delta.cli gold --root /tmp/lake
    python -m fleetflow_delta.cli maintain --root /tmp/lake --vacuum-hours 168

On Databricks, ``run_pipeline.py`` calls ``main`` with the job's parameters and the
cluster's existing Spark session.
"""
from __future__ import annotations

import argparse
import json
import sys


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fleetflow-delta", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest", help="Kafka -> bronze/quarantine/silver until caught up")
    ingest.add_argument("--root", required=True)
    ingest.add_argument("--bootstrap", required=True)
    ingest.add_argument("--topic", default="gps.location")
    ingest.add_argument("--max-offsets-per-trigger", type=int, default=None)
    gold = sub.add_parser("gold", help="refresh gold from silver's change data feed")
    gold.add_argument("--root", required=True)
    gold.add_argument("--full", action="store_true", help="recompute every vehicle-hour")
    maintain = sub.add_parser("maintain", help="OPTIMIZE ZORDER BY vehicle_id, then VACUUM")
    maintain.add_argument("--root", required=True)
    maintain.add_argument("--vacuum-hours", type=float, default=168.0)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    from fleetflow_delta.lake import LakePaths, spark_session

    paths = LakePaths(args.root)
    spark = spark_session("fleetflow-delta-cli", kafka=args.command == "ingest")
    if args.command == "ingest":
        from fleetflow_delta.ingest import run_stream

        result = {"batches": run_stream(spark, paths, bootstrap=args.bootstrap, topic=args.topic,
                                        max_offsets_per_trigger=args.max_offsets_per_trigger)}
    elif args.command == "gold":
        from fleetflow_delta.gold import refresh_gold

        result = refresh_gold(spark, paths, full=args.full)
    else:
        from fleetflow_delta.maintenance import optimize_zorder, vacuum

        result = {"optimize": optimize_zorder(spark, paths.silver)}
        if "://" not in paths.root:  # file counts need a local path
            result["vacuum"] = vacuum(spark, paths.silver, args.vacuum_hours)
        else:
            from delta.tables import DeltaTable

            DeltaTable.forPath(spark, paths.silver).vacuum(args.vacuum_hours)
            result["vacuum"] = {"retention_hours": args.vacuum_hours}
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
