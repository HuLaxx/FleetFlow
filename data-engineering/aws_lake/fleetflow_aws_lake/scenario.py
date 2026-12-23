"""End-to-end acceptance scenario and benchmark, shared by the tests and the CLI.

Runs against whatever the clients point at: moto in-process in unit tests, a
moto server with Terraform-created resources in CI. All traffic is SYNTHETIC.
"""

from __future__ import annotations

import gzip
import hashlib
import math
import statistics
import time
from dataclasses import asdict, dataclass, field

from . import synthetic
from .catalog import Catalog
from .checkpoint import Checkpoint, CheckpointStore, StaleCheckpoint
from .config import LakeConfig
from .consumer import ShardConsumer, ShardRun, SimulatedCrash
from .curate import CURATED_PREFIX, curate
from .producer import put_events
from .sink import CLEAN_PREFIX, LakeSink


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    facts: dict = field(default_factory=dict)

    def check(self, name: str, passed: bool, detail: str) -> bool:
        self.checks.append(Check(name, bool(passed), detail))
        return bool(passed)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    def as_dict(self) -> dict:
        return {"passed": self.passed, "checks": [asdict(c) for c in self.checks], "facts": self.facts}


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100); 0.0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(q / 100 * len(ordered))))
    return ordered[rank - 1]


def latency_summary(values: list[float]) -> dict:
    return {
        "count": len(values),
        "p50": round(percentile(values, 50), 2),
        "p95": round(percentile(values, 95), 2),
        "p99": round(percentile(values, 99), 2),
        "mean": round(statistics.fmean(values), 2) if values else 0.0,
    }


class Lake:
    """Clients and components wired from one config."""

    def __init__(self, cfg: LakeConfig, *, batch_size: int = 250):
        self.cfg = cfg
        self.s3 = cfg.client("s3")
        self.kinesis = cfg.client("kinesis")
        self.ddb = cfg.client("dynamodb")
        self.glue = cfg.client("glue")
        self.sink = LakeSink(self.s3, cfg.bucket)
        self.checkpoints = CheckpointStore(self.ddb, cfg.checkpoint_table, cfg.stream)
        self.catalog = Catalog(self.glue, cfg.glue_database, cfg.bucket)
        self.batch_size = batch_size

    def consumer(self, **kwargs) -> ShardConsumer:
        return ShardConsumer(
            self.kinesis, self.sink, self.checkpoints, self.cfg.stream, batch_size=self.batch_size, **kwargs
        )

    def keys(self, prefix: str) -> list[str]:
        keys, token = [], None
        while True:
            kwargs = {"Bucket": self.cfg.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            page = self.s3.list_objects_v2(**kwargs)
            keys += [o["Key"] for o in page.get("Contents", [])]
            token = page.get("NextContinuationToken")
            if not token:
                return sorted(keys)

    def quarantine_lines(self) -> list[str]:
        lines = []
        for key in self.keys("quarantine/gps_location/"):
            body = self.s3.get_object(Bucket=self.cfg.bucket, Key=key)["Body"].read().decode()
            lines += [line for line in body.splitlines() if line]
        return lines

    def raw_record_count(self) -> int:
        total = 0
        for key in self.keys("raw/gps_location/"):
            body = gzip.decompress(self.s3.get_object(Bucket=self.cfg.bucket, Key=key)["Body"].read())
            total += sum(1 for line in body.splitlines() if line)
        return total

    def digest(self, prefix: str) -> str:
        h = hashlib.sha256()
        for key in self.keys(prefix):
            h.update(key.encode())
            h.update(self.s3.get_object(Bucket=self.cfg.bucket, Key=key)["Body"].read())
        return h.hexdigest()


def _merge(runs: list[ShardRun]) -> dict:
    return {
        "batches": sum(r.batches for r in runs),
        "records": sum(r.records for r in runs),
        "clean_rows": sum(r.clean_rows for r in runs),
        "quarantined": sum(r.quarantined for r in runs),
        "duplicates_in_batch": sum(r.duplicates_in_batch for r in runs),
        "replayed_batches": sum(r.replayed_batches for r in runs),
        "orphans_deleted": sum(r.orphans_deleted for r in runs),
        "event_dates": sorted(set().union(*[r.event_dates for r in runs])) if runs else [],
    }


def run_scenario(lake: Lake, *, valid: int = 3000, duplicates: int = 150, invalid: int = 25, late: int = 40) -> Report:
    report = Report()
    events = (
        synthetic.valid_events(0, valid)
        + synthetic.valid_events(0, duplicates)  # producer retry: identical payloads again
        + synthetic.invalid_events(valid + late, invalid)
        + synthetic.late_events(valid, late)
    )
    produced = put_events(lake.kinesis, lake.cfg.stream, events)
    report.facts["produced"] = {"records": produced.sent, "calls": produced.calls, "retried": produced.retried_records}
    report.check("producer delivered every record", produced.sent == len(events), f"{produced.sent}/{len(events)}")

    # 1. Crash after the second batch of the first shard is written but before it is committed.
    shards = lake.consumer().shard_ids()
    first_shard = shards[0]
    crashing = lake.consumer(owner="consumer-crashes", crash_after_write=lambda s, i: s == first_shard and i == 1)
    crashed = False
    try:
        crashing.consume_shard(first_shard)
    except SimulatedCrash:
        crashed = True
    report.check("fault injected between S3 write and checkpoint", crashed, f"shard {first_shard}")
    objects_after_crash = len(lake.keys(f"{CLEAN_PREFIX}/"))

    # 2. Restarted consumer drains every shard.
    runs = lake.consumer(owner="consumer-restarted").consume_all()
    merged = _merge(runs)
    report.facts["consume"] = merged
    report.check(
        "restart replayed the uncommitted batch onto the same keys",
        merged["replayed_batches"] >= 1,
        f"replayed_batches={merged['replayed_batches']}, clean objects after crash={objects_after_crash}",
    )
    raw_records = lake.raw_record_count()
    report.check(
        "raw layer holds every produced record exactly once",
        raw_records == produced.sent,
        f"{raw_records} raw lines vs {produced.sent} produced",
    )

    # 3. A zombie consumer from the old position is fenced by the conditional checkpoint.
    fenced = False
    try:
        lake.consumer(owner="consumer-zombie").consume_shard(first_shard, max_batches=1, checkpoint=Checkpoint(None))
    except StaleCheckpoint:
        fenced = True
    report.check("zombie consumer fenced by conditional checkpoint", fenced, f"shard {first_shard}")

    # 4. Idle re-run: nothing new is written.
    clean_before = lake.digest(f"{CLEAN_PREFIX}/")
    idle = _merge(lake.consumer(owner="consumer-idle").consume_all())
    report.check(
        "idle re-run writes nothing",
        idle["batches"] == 0 and lake.digest(f"{CLEAN_PREFIX}/") == clean_before,
        f"batches={idle['batches']}",
    )

    # 5. Catalog: explicit tables; partition registration is idempotent.
    all_dates = {k.split("event_date=")[1].split("/")[0] for k in lake.keys(f"{CLEAN_PREFIX}/")}
    report.facts["catalog_tables"] = lake.catalog.ensure_tables()
    created = lake.catalog.register_partitions("gps_location_clean", all_dates)
    again = lake.catalog.register_partitions("gps_location_clean", all_dates)
    report.facts["clean_partitions"] = sorted(lake.catalog.partitions("gps_location_clean"))
    report.check(
        "partition registration is idempotent",
        set(created) == all_dates and again == [],
        f"first={len(created)} second={len(again)} dates={sorted(all_dates)}",
    )
    late_date = synthetic.late_events(valid, 1)[0]["timestamp"][:10]
    report.check("late events land in their own event_date partition", late_date in all_dates, f"late date {late_date}")

    # 6. Curated layer: dedupe on event_id, totals reconcile, rebuild is idempotent.
    parts = curate(lake.s3, lake.cfg.bucket, all_dates)
    curated_digest = lake.digest(f"{CURATED_PREFIX}/")
    curate(lake.s3, lake.cfg.bucket, all_dates)
    unique = sum(p.unique_events for p in parts)
    report.facts["curated"] = [asdict(p) for p in parts]
    lake.catalog.register_partitions("gps_vehicle_hourly", {p.event_date for p in parts})
    report.check("curated unique events == valid + late", unique == valid + late, f"{unique} vs {valid + late}")
    removed = sum(p.duplicates_removed for p in parts)
    in_batch = merged["duplicates_in_batch"]
    report.check(
        "every producer duplicate removed exactly once",
        removed + in_batch == duplicates,
        f"in-batch={in_batch} curated={removed} expected={duplicates}",
    )
    report.check(
        "curated rebuild is byte-identical",
        lake.digest(f"{CURATED_PREFIX}/") == curated_digest,
        "sha256 of curated objects",
    )
    quarantine = lake.quarantine_lines()
    report.check(
        "every invalid event quarantined with a reason", len(quarantine) == invalid, f"{len(quarantine)} vs {invalid}"
    )
    report.facts["objects"] = {
        prefix: len(lake.keys(prefix))
        for prefix in (
            "raw/gps_location/",
            "clean/gps_location/",
            "quarantine/gps_location/",
            "_manifests/gps_location/",
            "curated/",
        )
    }
    return report


def run_benchmark(lake: Lake, *, events: int = 20000, start_index: int = 1_000_000, parallel: bool = True) -> dict:
    """Produce then drain ``events`` SYNTHETIC events; throughput and per-batch latency."""
    produced = put_events(lake.kinesis, lake.cfg.stream, synthetic.valid_events(start_index, events))
    consumer = lake.consumer(owner="consumer-bench")
    started = time.perf_counter()
    runs = consumer.consume_all(parallel=parallel)
    seconds = time.perf_counter() - started
    records = sum(r.records for r in runs)
    latencies = [ms for r in runs for ms in r.batch_latency_ms]
    lags = [ms for r in runs for ms in r.ingest_lag_ms]
    return {
        "events": events,
        "shards": len(runs),
        "parallel_shard_workers": parallel,
        "batch_size": lake.batch_size,
        "produce_records_per_second": round(produced.records_per_second, 1),
        "consume_records": records,
        "consume_seconds": round(seconds, 3),
        "consume_records_per_second": round(records / seconds, 1) if seconds else 0.0,
        "batch_commit_latency_ms": latency_summary(latencies),
        "arrival_to_commit_ms": latency_summary(lags),  # includes backlog: everything is produced first
    }
