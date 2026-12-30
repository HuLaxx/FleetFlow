# Telemetry anomaly detection: stateful Spark Structured Streaming

FleetFlow's GPS stream already had a stateless Spark job ([PR #33](https://github.com/HuLaxx/FleetFlow/pull/33)), which validates fixes, removes duplicates and writes Parquet. This adds the stateful step that operations actually need: noticing, per vehicle and while it happens, that a vehicle's position jumped, its speed reading is wrong, or it has gone silent.

All data in this document is **synthetic** and every number comes from a CI run linked below. This is a personal project, and nothing here describes work done for an employer.

## Data flow

```
Kafka gps.location (keyed by vehicle_id, 3 partitions)
  └─ parse()                      shared GPS v1 contract from streaming/gps_structured_stream.py;
  │                               invalid records never reach the detectors
  └─ withWatermark(event_time, 2 minutes)
  └─ groupBy(vehicle_id)
     .applyInPandasWithState(detect, ALERT_SCHEMA, STATE_SCHEMA, "append", EventTimeTimeout)
  │     state per vehicle (RocksDB state store): last fix, accepted anchor, EWMA mean/var,
  │     reject counter, "gap already reported" marker, late and processed counters
  │     timeout = last fix + 5 min  →  signal_lost while the vehicle is still silent
  └─ foreachBatch → alerts/batch_id=N   (mode overwrite: a replayed batch rewrites its own rows)
```

Code: [`stream.py`](../data-engineering/telemetry_anomaly/fleetflow_anomaly/stream.py) (Spark), [`detectors.py`](../data-engineering/telemetry_anomaly/fleetflow_anomaly/detectors.py) (the rules, pure Python).

## Detectors

| Alert | Rule (defaults) | Why this design |
| :--- | :--- | :--- |
| `gps_teleport` | Distance from the last *accepted* fix, minus both fixes' reported accuracy radii, implies more than 250 km/h | The bad fix is rejected, so the anchor does not move and the return to the true track does not raise a second alert. After 3 consecutive rejections the new position is accepted, so a real relocation (a GPS restart, a ferry) stops alerting |
| `speed_spike` | Reported speed ≥ 100 km/h, EWMA z-score ≥ 4 against the vehicle's own baseline, **and** ≥ 40 km/h above the speed implied by the GPS track; 160 km/h alerts on its own | Alerted values do not update the baseline, so one glitch cannot mask the next. The track cross-check separates a sensor glitch from a vehicle joining a motorway (see below) |
| `signal_lost` | More than 5 minutes without a fix | Raised by an event-time timeout while the vehicle is silent; if the timeout has not fired yet, the next fix raises it instead. The state records that the gap was reported, and the alert id is derived from the last fix, so both paths give the same alert, once |

**A design flaw the evaluation caught.** The first spike detector used only the z-score. On a 60-vehicle, 120-minute synthetic development set it raised 34 false alerts, all on motorway vehicles: once the first fast reading was flagged, the baseline stopped learning, never caught up and kept flagging. The fix compares the reported speed with the speed implied by the GPS track. A glitch reports 150 km/h while the positions move at 35; a motorway vehicle's positions move at 110. The threshold sweep in CI measures the effect: with the cross-check disabled (margin −1000), the false positives come back.

## Order, lateness and why parity is exact

Each vehicle's fixes are processed in **log order** (Kafka partition, offset). The producer keys by vehicle, so one vehicle lives in one partition. A fix whose event time is not after the last one seen is out of order or a duplicate: it is counted and skipped, never used for distances or baselines. This rule depends only on log order, not on where micro-batch boundaries fall. That is what makes a strong test possible: the streaming output must **equal** a single pass over the same log ([`reference.py`](../data-engineering/telemetry_anomaly/fleetflow_anomaly/reference.py)), however Spark batches it.

The reference does not call Spark. It reads the log back from Kafka with partition and offset, re-implements the GPS v1 contract check in plain Python, and runs the same detector functions. Only the detection metadata (`detected_via`, `detected_at_ms`) is allowed to differ, because it depends on batch timing.

Events later than the 2-minute watermark are dropped by Spark before the detectors run. The synthetic out-of-order fixes and duplicates arrive at most 60 s late, so none are dropped. Any drop would show up as a parity failure.

## Guarantees and the tests that check them

| Guarantee | Test |
| :--- | :--- |
| Same alerts however the stream is batched | `test_alerts_equal_the_single_pass_reference_however_the_stream_is_batched` (1 and 12 micro-batches); the Kafka scenario (about 30 batches of 500 records, then a second wave) |
| Exactly-once alerts after a crash | A crash is injected after the sink writes batch N, before Spark commits it. The restart re-runs batch N, and the alerts equal the reference with no repeated alert id. Covered by a unit test and by the Kafka scenario |
| A naive sink would not be exactly once | `test_a_naive_append_sink_duplicates_alerts_on_the_same_replay`: the same crash with an append sink leaves duplicates |
| State survives restarts | Two waves in separate runs; the second resumes from the first's checkpoint and state; the alerts equal the reference over the whole log |
| Idle re-run is a no-op | A re-run with no new data reads 0 rows and changes no alerts |
| Silence is detected while it lasts | At least one `signal_lost` comes from the timeout, with `detected_at_ms` later than the last fix + 5 min |
| Invalid records never reach the detectors | The count of quarantined records equals the number of injected invalid records |
| Detector rules | 19 unit tests, including teleport anchoring, re-anchoring, accuracy allowance, warm-up, the motorway ramp, late and duplicate fixes, null speeds, both gap paths, and state round-trips through Spark's tuple form |

## Evaluation method

[`synthetic.py`](../data-engineering/telemetry_anomaly/fleetflow_anomaly/synthetic.py) generates a seeded fleet around Glasgow (one fix about every 30 s) and injects:

- **Labelled anomalies:** teleports of 1-25 km; speed glitches of 85-175 km/h; silences of 6-20 min. The ranges deliberately cross the thresholds: a 1.5 km jump in 30 s (about 180 km/h) and a 90 km/h glitch are expected misses, so recall below 1 is the honest result.
- **Hard negatives:** motorway stretches at 105-118 km/h, poor-accuracy GPS (30-70 m), 2-4 min gaps, out-of-order fixes, duplicates up to 60 s late, and contract-invalid records.

An alert is a true positive when its (vehicle, type, anchor fix) matches a label. [`gate.json`](../data-engineering/telemetry_anomaly/gate.json) sets the CI floors for the default thresholds. They are a regression guard on this seeded data, not a claim about real fleets.

## Results

**CI, [run 52842262618](https://github.com/HuLaxx/FleetFlow/actions/runs/52842262618) on commit `39770ab`** (GitHub-hosted runner, Python 3.11, Temurin 17, Spark 3.5.3 `local[2]`, RocksDB state store, **real Kafka 3.9.1 broker** with 3-partition topics):

- **Tests:** 40 passed and 0 skipped. Line+branch coverage 85.1% from the tests, 95.8% with the Kafka scenario and benchmarks.
- **Scenario:** 11/11 checks passed, with the same 140 = 140 alerts and the same scores as the local run below. Timeout alerts came p50 460 s / p95 509 s after the last fix.
- **Benchmarks:**

| run | records | micro-batches | records/s | micro-batch p50 / p95 / p99 ms | parity |
| :--- | ---: | :--- | ---: | :--- | :--- |
| throughput (200 vehicles) | 201,619 | 21 × ~9,601 | **4,082** | 2,025 / 2,666 / 5,665 | equal |
| latency (100 vehicles) | 39,434 | 40 × ~986 | 562 | 1,577 / 2,003 / 4,270 | equal |

Fixed per-batch cost dominates small batches: checkpointing, the state-store commit and the round trip to the Python workers. The single-threaded Python reference processed the same log at 38,215 records/s. These are single-node numbers on a shared runner.

The detailed figures below are from the local run on 2026-12-30, which replayed the same Kafka-shaped log from files.

**Tests:** 40 passed, none skipped (`FLEETFLOW_REQUIRE_SPARK=1`); 85% line+branch coverage of `fleetflow_anomaly`; ruff clean.

**Scenario** (`--backend file`, seed 7: 60 vehicles, 180 min, 21,307 records over 3 partitions, about 500 records per micro-batch): 11/11 checks passed.

- **Crash and replay:** a crash was injected after batch 3's sink write, and the restart re-ran batch 3.
- **Parity:** after wave 1 (14,143 records) and after both waves, Spark produced 140 alerts and the reference 140, identical.
- **Idle re-run:** it read 0 rows.
- **Contract and lateness:** 85/85 injected invalid records were quarantined. 560 out-of-order or duplicate fixes were skipped.
- **Detection path:** 112 alerts came from fixes, 20 on resume and 8 from the event-time timeout.

| type | labels | TP | FP | FN | precision | recall | F1 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| gps_teleport | 67 | 64 | 0 | 3 | 1.000 | 0.955 | 0.977 |
| speed_spike | 58 | 48 | 0 | 10 | 1.000 | 0.828 | 0.906 |
| signal_lost | 28 | 28 | 0 | 0 | 1.000 | 1.000 | 1.000 |

The 13 misses are the ones the thresholds predict:

- 3 teleports of 1.27-1.65 km in about 30 s;
- 9 glitches of 85.6-97.2 km/h, below the 100 km/h floor;
- 1 glitch of 127.8 km/h on a vehicle already at motorway speed.

**Threshold sweeps** (same data, one parameter varied):

- `signal_lost` at 180 / 240 / **300** / 420 / 600 s: precision 0.651 / 0.849 / **1.000** / 1.000 / 1.000, recall 1.000 / 1.000 / **1.000** / 0.821 / 0.571. The short 2-4 minute gaps are what the lower settings wrongly flag.
- `speed_spike` floor at 80 / 90 / **100** / 110 / 120 km/h: recall 0.948 / 0.931 / **0.828** / 0.690 / 0.586, with precision 1.000 throughout (the track cross-check carries precision).
- Track cross-check margin disabled / 20 / **40** / 60 / 80 km/h: false positives 9 / 1 / **0** / 0 / 0, recall 0.828 until the margin reaches 80 km/h (0.672).
- `gps_teleport` at 150 / 200 / **250** / 300 / 400 km/h: recall 1.000 / 0.970 / **0.955** / 0.940 / 0.925, with 0 false positives on this seed. The return-leg false positive described under Limits appeared once on a different seed.

**Timeout detection latency:** the 8 `signal_lost` alerts raised while the vehicle was still silent came p50 405 s, p95 494 s and p99 508 s after the last fix. That is the 300 s rule, plus the 120 s watermark, plus the time each micro-batch covers.

**Benchmark** (`--backend file`, seed 11, 100 vehicles, 39,366 records, 20 micro-batches of about 2,000): 1,361 records/s end to end. Micro-batch p50 1,197 ms, p95 1,893 ms, p99 4,726 ms (with 20 batches the p99 is close to the slowest one, so it is indicative only). Peak state was 100 rows (one per vehicle). Spark's alerts equalled the reference's. The single-threaded Python reference processed the same log at 94,877 records/s. The gap is the price of the stream: checkpointing, the state store, Arrow transfers to the Python workers and per-batch scheduling. Single-node Spark on a sandbox VM, not cluster performance.

## Limits

- **Synthetic data only.** The scores show that the detectors find what the generator planted. Real GPS has failure modes it does not model, such as multipath in urban canyons with misreported accuracy, and tunnels.
- **Global watermark.** Spark's watermark is the maximum event time across all partitions, minus 2 minutes. If one partition lagged far behind the others, its vehicles could be reported silent early. The watermark delay bounds that risk but does not remove it. A per-partition watermark would need Spark 4's `transformWithState` or a custom source.
- **Return-leg false positive.** A jump just under the teleport threshold is accepted, and the vehicle's return to the true track can then be flagged. The evaluation shows this as the occasional teleport false positive.
- **Detection latency of `signal_lost`** is the 5-minute rule, plus the 2-minute watermark, plus up to one trigger interval.
- Single-node Spark (`local[2]`) on a shared GitHub runner, not cluster performance. Nothing is deployed. The alerts land in Parquet, with no paging or notification integration.

## Run it

See [`data-engineering/telemetry_anomaly/README.md`](../data-engineering/telemetry_anomaly/README.md). CI: [`telemetry-anomaly.yml`](../.github/workflows/telemetry-anomaly.yml).
