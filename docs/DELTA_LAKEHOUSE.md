# Delta Lake medallion: Kafka → bronze / silver / gold

**Status: verified in CI on open-source Delta Lake (Spark 3.5.3, delta-spark 3.2.1)
with a real Kafka broker. Not run on Databricks or any cloud account. All data is
synthetic.**

Code: [`data-engineering/delta_lake/`](../data-engineering/delta_lake/) ·
CI: [`delta-lakehouse.yml`](../.github/workflows/delta-lakehouse.yml)

## Why it exists

The existing Spark Structured Streaming job
([`gps_structured_stream.py`](../data-engineering/streaming/gps_structured_stream.py))
writes Parquet with Spark's file sink. That is exactly once, but append-only:

- duplicates are removed only while their id is still in watermark state;
- late events beyond the watermark are lost;
- nothing downstream is corrected when a late event arrives.

This module puts the same GPS v1 contract onto Delta Lake tables and adds what Delta
makes possible:

- MERGE-based de-duplication across all history;
- per-batch transaction ids, so a replayed batch cannot be written twice;
- a change data feed that drives incremental, late-data-aware gold;
- constraints, compaction, vacuum and time travel.

Delta is the table format Databricks runs on. The same code is wired into the
Databricks bundle, but it has not been run there.

## Data flow

```text
Kafka gps.location (3 partitions)
  └─ Spark readStream (availableNow, maxOffsetsPerTrigger) ── checkpoint
       └─ foreachBatch(BronzeSilverWriter), per micro-batch, in this order:
            1. bronze      append raw records             txnAppId/txnVersion = (stream id, batch id)
            2. quarantine  append contract violations     same txn tagging
                           + new events beyond lateness
            3. silver      insert-only MERGE on event_id  same txn tagging (session confs)
                           target bounded to the batch's event-time span (file skipping)
  silver (CDF on, generated event_date partition, CHECK constraints)
       └─ refresh_gold: read CDF since the last processed version
            → touched (vehicle, hour) keys → recompute them from a silver snapshot
            → MERGE into gold.vehicle_hourly (txn = consumer, silver version)
            → record the silver version in _state/pipeline
  maintenance: OPTIMIZE ZORDER BY vehicle_id, VACUUM, time travel (versionAsOf)
```

## Guarantees and how each is tested

| Guarantee | Mechanism | Test |
| :-- | :-- | :-- |
| A crash at any point in a micro-batch never duplicates or loses rows | Spark replays the uncommitted batch with the same `batch_id`. Every Delta write carries (stream app id, batch id), and Delta skips a write it has already committed. Writes run on the batch's own session, so the confs reach the MERGE. | Scenario: crash after the silver commit (all 3 writes skipped on replay) and after the quarantine commit (bronze and quarantine skipped, silver written). Unit tests: the same two cases plus a replay with no crash |
| No duplicate events in silver, however far apart they arrive | Insert-only MERGE on `event_id`, with first-seen order within a batch | delta-rs: 0 duplicate ids. 300 in-wave duplicates and 50 cross-wave replays are removed |
| Late data handled, not lost | A new event older than (latest silver event time − 2 h) is quarantined as `beyond_allowed_lateness`. A late copy of a known event is dropped as a duplicate. Late events inside the bound are merged | 25/25 too-late events quarantined. 60 late events merged into hours that already existed in gold |
| Gold is correct after late data | The CDF gives the changed rows; their (vehicle, hour) keys are recomputed from a fixed snapshot and MERGEd | Wave 2: 560 CDF rows, 20 keys recomputed (10 of them hours corrected only by late data). Incremental gold = full rebuild = oracle |
| Maintenance never changes data | OPTIMIZE commits have `dataChange=false`, so no CDF rows are produced | After OPTIMIZE the row count is unchanged and the next gold refresh reports `no_data_change` |
| Tables are valid Delta for any reader | delta-rs (a Rust implementation sharing no code with Spark) reads every table | 8 delta-rs checks after each stage, including after VACUUM |
| Impossible rows are rejected even if a writer bypasses the stream | CHECK constraints on latitude, longitude and speed; schema enforcement | Unit tests: a latitude of 123 fails on the constraint; an unknown column fails schema enforcement |

## Independent verification

Two pieces of the check share no code with the Spark pipeline:

- **Oracle** ([`oracle.py`](../data-engineering/delta_lake/fleetflow_delta/oracle.py)):
  computes the expected bronze count, silver rows, quarantine reasons and gold
  aggregates from the produced events alone. It uses a pure-Python copy of the
  contract ([`contract.py`](../data-engineering/delta_lake/fleetflow_delta/contract.py)).
  A Spark test checks that both copies give the same reason for every event.
  Spark judges lateness per micro-batch, so the oracle checks each event against the
  lowest and the highest watermark its wave could see. If the two verdicts differ,
  the result would depend on batch boundaries, and the oracle raises
  `AmbiguousScenario` rather than produce a fragile expectation. It caught exactly
  that in the first draft of the scenario.
- **delta-rs verifier** ([`verify.py`](../data-engineering/delta_lake/fleetflow_delta/verify.py)):
  reads the tables Spark wrote and compares them with the oracle, row by row and
  column by column. Gold is checked twice: against the oracle, and against an
  aggregate of silver recomputed in Python.

## Measured results

All numbers come from a shared GitHub-hosted runner: single-node Spark `local[2]`, a
local Kafka broker and synthetic events. They are not cluster or Databricks
performance.

Benchmark settings: 200,000 events, 3 partitions,
[run 52009411897](https://github.com/HuLaxx/FleetFlow/actions/runs/52009411897).

| Measure | Result |
| :-- | --: |
| Ingest, 5,000 offsets per trigger (40 batches) | 1,421 events/s |
| Batch commit, all three tables: p50 / p95 / p99 | 2,932 / 4,582 / 5,345 ms |
| Median per stage: bronze / classify / quarantine / silver MERGE | 573 / 396 / 460 / 1,233 ms |
| Same records, 20,000 offsets per trigger | 4,527 records/s |
| Gold full build (100 vehicle-hours) | 3.3 s |
| Gold incremental after a 5,000-event late wave (all 100 keys touched) | 5.0 s |
| OPTIMIZE ZORDER BY vehicle_id | 41 → 1 files |

What the numbers say:

- **Fixed cost per commit dominates small batches.** Each micro-batch makes three
  Delta commits and several small Spark jobs. Four times the batch size gives 3.2
  times the throughput. In production, the trigger size is the main lever for
  throughput against latency.
- **The first run's overhead was cut.** Before, the benchmark gave 1,203 events/s
  and p50 3,602 ms (run 52007284679). Three changes followed: commit versions read
  from the log listing, the watermark kept on the driver, and one aggregate for the
  counts. Shared runners vary by about 20% between runs, so treat the gain as
  indicative.
- **Incremental gold is not faster at this size.** The late wave touched every key,
  and the change-feed read and join cost more than they save on 205,000 rows.
  Incremental refresh bounds the work by the keys touched, not by table size. That
  pays off once gold is large and late data touches a few keys, but this run does
  not demonstrate it.

The [improvement log](IMPROVEMENT_LOG.md) has the full scenario evidence.

## Run it locally

Needs Java 17. Spark fetches the Delta and Kafka connector jars from Maven Central on
first use.

```bash
pip install -r data-engineering/delta_lake/requirements-ci.txt
export PYTHONPATH=$PWD/data-engineering:$PWD/data-engineering/delta_lake
cd data-engineering/delta_lake && FLEETFLOW_REQUIRE_SPARK=1 python -m pytest tests && cd -
# Against a broker on 127.0.0.1:9092 (ci/start_kafka.sh starts one without Docker):
python -m fleetflow_delta.scenario --root /tmp/fleetflow-delta
python -m fleetflow_delta.bench --events 200000 --batch 5000
# Operate a lake:
python -m fleetflow_delta.cli gold --root /tmp/fleetflow-delta
python -m fleetflow_delta.cli maintain --root /tmp/fleetflow-delta --vacuum-hours 168
```

## Databricks

[`databricks.yml`](../data-engineering/databricks/databricks.yml) defines the job
`fleetflow_delta_gold`. It runs
[`run_pipeline.py`](../data-engineering/delta_lake/run_pipeline.py) `gold`, then
`maintain`, against `${var.delta_root}` (a Unity Catalog Volume path). Databricks
runtimes ship Delta Lake, so `spark_session()` reuses the cluster's session.

A test checks that the job's script exists and that its parameters parse with the
CLI. `databricks bundle validate` and an actual workspace run have **not** been
done, because no workspace is configured. Do not claim Databricks execution until a
run is recorded in [EVIDENCE_REGISTER.md](EVIDENCE_REGISTER.md).

## Limits (honest)

- Single-node Spark on a CI runner. The benchmark measures this code path, not a
  cluster.
- Gold assumes silver is insert-only. A delete in silver would need a
  `whenNotMatchedBySource` delete scoped to the touched keys.
- The lateness bound uses the latest event time in silver at the start of each
  micro-batch. Events are not reordered across batches.
- File skipping in the silver MERGE relies on micro-batches arriving roughly in
  event-time order, which is normal for telemetry. A batch that spans a wide time
  range reads more files, but the result is still correct.
- The stream app id lives next to the checkpoint (`_checkpoints/ingest.appid`).
  Delete both together, or the new stream's first batches would be skipped as
  already written.
- `VACUUM` with zero retention is run only in the scenario, to show it working. The
  CLI defaults to Delta's 7-day retention.
