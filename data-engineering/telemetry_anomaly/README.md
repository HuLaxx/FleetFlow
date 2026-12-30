# Telemetry anomaly detection (stateful Spark Structured Streaming)

Package `fleetflow_anomaly`. It reads the Kafka `gps.location` stream, keeps per-vehicle state in Spark's RocksDB state store and raises three kinds of alert:

- **`gps_teleport`**: a fix implies more than 250 km/h from the last accepted fix, after subtracting both fixes' accuracy radii.
- **`speed_spike`**: the reported speed is ≥ 100 km/h, at least 4 EWMA standard deviations above the vehicle's own baseline, and at least 40 km/h above the speed implied by its GPS track. A speed of 160 km/h alerts on its own.
- **`signal_lost`**: no fix for more than 5 minutes. An event-time timeout raises it while the vehicle is still silent; if the timeout has not fired yet, the next fix raises it instead.

Design, guarantees, measured results and limits: [docs/TELEMETRY_ANOMALY_DETECTION.md](../../docs/TELEMETRY_ANOMALY_DETECTION.md).

| Module | What it does |
| :--- | :--- |
| [`detectors.py`](fleetflow_anomaly/detectors.py) | The three detectors as pure functions over a flat per-vehicle state |
| [`stream.py`](fleetflow_anomaly/stream.py) | Kafka/file source → shared GPS v1 contract (`streaming.gps_structured_stream.parse`) → watermark → `applyInPandasWithState` with `EventTimeTimeout` → `foreachBatch` sink that overwrites its own batch directory |
| [`reference.py`](fleetflow_anomaly/reference.py) | Single-pass reference over the log as stored (partition, offset), with an independent Python contract check |
| [`synthetic.py`](fleetflow_anomaly/synthetic.py) | **Synthetic** fleet with labelled injected anomalies and hard negatives (motorway driving, poor GPS, short gaps, out-of-order fixes, duplicates, invalid records) |
| [`evaluate.py`](fleetflow_anomaly/evaluate.py) · [`gate.json`](gate.json) | Precision / recall / F1, threshold sweeps, CI gate |
| [`scenario.py`](fleetflow_anomaly/scenario.py) · [`bench.py`](fleetflow_anomaly/bench.py) | Real-broker scenario (crash and replay, two waves, gate) and benchmark |

## Run it

Needs Python 3.11, Java 17 and `pip install -r requirements-ci.txt`.

```bash
cd data-engineering/telemetry_anomaly
export PYTHONPATH=$PWD:$PWD/..
python -m pytest tests                       # 40 tests; the Spark ones use a file source, no broker needed
python -m fleetflow_anomaly.scenario --backend file --root /tmp/anomaly --output scenario.json
# With a broker on 127.0.0.1:9092 (the Kafka connector is fetched from Maven on first use):
python -m fleetflow_anomaly.scenario --root /tmp/anomaly --output scenario.json
python -m fleetflow_anomaly.bench --events 200000 --vehicles 200 --max-offsets 10000
```

CI: [`.github/workflows/telemetry-anomaly.yml`](../../.github/workflows/telemetry-anomaly.yml). It runs the tests with Spark required, then a real Kafka 3.9.1 broker scenario and two benchmarks, and posts the results on the pull request. When a job fails, the comment includes its log tails.
