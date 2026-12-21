# Stream to lakehouse: Kafka GPS joined with delivery attempts in dbt

The batch lakehouse knows every delivery attempt (vehicle, time, status). The
streaming job knows where each van was, ping by ping. This change joins the two
in the dbt warehouse, so each attempt can be checked against GPS: did the van
actually stop at the drop?

All data is **synthetic** and generated in CI. Nothing runs in the cloud.

```
 lakehouse bronze ──▶ quality gate ──▶ Spark silver deliveries ─────────────┐
 (generate.py)                                                              ▼
                                                                  dbt_warehouse (DuckDB)
 stream_to_lakehouse plan ──▶ Kafka topic ──▶ Spark Structured   ──▶  fct_gps_pings (incremental)
 (pings for the same vehicles     (real broker)   Streaming silver      fct_delivery_telematics
  and attempts, in 3 waves)                       + quarantine          fct_vehicle_daily_telematics
                                                                                 │
                                              Python oracle ◀────────────────────┘  verify after each wave
```

## What is built

| Piece | File | Notes |
| :--- | :--- | :--- |
| Ingest time on streaming silver | [`gps_structured_stream.py`](../data-engineering/streaming/gps_structured_stream.py) | Kafka record timestamp kept as `ingested_at`, used for dbt source freshness |
| GPS source | [`models/sources.yml`](../data-engineering/dbt_warehouse/models/sources.yml) | `silver.gps_events` reads the stream's Parquet; freshness SLA warn 30 min, error 2 h |
| Gold ping fact | [`fct_gps_pings.sql`](../data-engineering/dbt_warehouse/models/telematics/fct_gps_pings.sql) | Incremental, `unique_key=event_id`, `delete+insert`, 3-day lookback for late pings |
| Attempt × GPS join | [`fct_delivery_telematics.sql`](../data-engineering/dbt_warehouse/models/telematics/fct_delivery_telematics.sql) | One row per attempt: pings within ±15 min, stop ping within ±2 min below 5 km/h, status |
| Vehicle-day mart | [`fct_vehicle_daily_telematics.sql`](../data-engineering/dbt_warehouse/models/telematics/fct_vehicle_daily_telematics.sql) | Haversine km between consecutive pings, attempts, GPS-confirmed rate |
| dbt tests | [`telematics/schema.yml`](../data-engineering/dbt_warehouse/models/telematics/schema.yml), 4 singular tests in [`tests/`](../data-engineering/dbt_warehouse/tests/) | Unique / not-null / relationships to `dim_vehicle`, `dim_date`, `fct_deliveries`; silver↔gold reconciliation; grain and status consistency |
| Waves, oracle, verifier | [`stream_to_lakehouse.py`](../data-engineering/streaming/stream_to_lakehouse.py) | Pure-Python plan and oracle; Spark and DuckDB only in the `wave` and `verify` commands |
| CI | [`stream-lakehouse.yml`](../.github/workflows/stream-lakehouse.yml) | Real Kafka broker, Spark 3.5.3, dbt-duckdb 1.9.1; PR comment with log tails on failure |

The SQL uses only cross-database macros (`dbt.dateadd`, `dbt.datediff`, and the
project's `date_key`, `fixed_sum` and `round_fixed`) and
functions that exist in both DuckDB and Snowflake (`asin`, `radians`, `power`,
window `lag`). It has **not** been run on Snowflake.

Batch-only runs (the `Lakehouse pipeline` workflow and the `lakehouse_daily`
Airflow DAG) exclude everything downstream of the GPS source with
`--exclude "source:silver.gps_events+"`, so they still work without a stream.

## The three waves

`stream_to_lakehouse plan` reads the lakehouse bronze CSVs and emits GPS pings
for the same vehicles around each attempt: two approach pings, a stop ping
(0-3 km/h, within ±60 s of the attempt) and a departure ping. About 10% of
attempts get no GPS and about 10% get pings but no stop, so all three outcomes
occur.

| Wave | Sent to Kafka | The stream must |
| :--- | :--- | :--- |
| 1 | Pings before the last delivery day, every 25th ping twice, 12 invalid events | Keep each ping once, quarantine the 12 |
| 2 | Last-day pings; 20 pings 2-4 min behind the wave-1 maximum (inside the 10-min watermark); 15 pings hours behind it; 30 replays of wave-1 ids; 8 invalid | Keep the 20 late pings, drop the 15 too-late ones, not duplicate replays, quarantine the 8 |
| 3 | Nothing | Change nothing, in silver or gold |

After each wave CI runs `dbt build` (full, then incremental twice) and
`stream_to_lakehouse verify`, which recomputes every attempt's telematics row
and every vehicle-day distance in Python and compares them with the gold tables.

## Results

CI run [46966885724](https://github.com/HuLaxx/FleetFlow/actions/runs/46966885724)
on commit `d7c7525` (GitHub-hosted ubuntu-latest, Python 3.11, Spark 3.5.3
`local[2]`, Kafka 3.9.1 service container, dbt-duckdb 1.9.1 / DuckDB 1.1.3;
3 days × 400 synthetic orders):

| Wave | Published | Silver rows (total) | Quarantine (total) | Gold pings = expected | Late pings kept | Too-late in gold | Oracle mismatches | dbt build |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| 1 | 2,867 | 2,745 | 12 | 2,745 | - | 0 | 0 | 62 of 62 passed |
| 2 | 1,477 | 4,169 | 20 | 4,169 | 20 | 0 | 0 | 62 of 62 passed (incremental) |
| 3 | 0 | 4,169 | 20 | 4,169 | 20 | 0 | 0 | 62 of 62 passed |

- **Join:** 1,190 attempts in the delivery fact: 954 confirmed stop, 161 GPS
  without a stop, 75 without GPS (GPS-confirmed rate 80.2%, a property of the
  synthetic generator, not a finding). Every row matched the oracle.
- **Distance:** 180 vehicle-days; the largest difference between dbt's haversine
  km and the Python value was 0.0005 km (dbt rounds to 3 dp).
- **Freshness:** `dbt source freshness` on `silver.gps_events` passed.
- **Watermark:** 2026-01-02 19:57:49 UTC after wave 1, i.e. the wave-1 maximum
  minus 10 minutes, as configured.
- **Timings:** dbt full build 6.0 s; incremental build after wave 2 4.7 s;
  wave 2 publish → stream → gold 16.6 s, most of it Spark JVM start-up.
- **Tests:** 18 streaming tests passed (including the real-broker test);
  `stream_to_lakehouse.py` line coverage 80% under pytest (the `wave` and
  `verify` commands are exercised by the workflow steps, not under coverage).

## Limits

- DuckDB reads the stream's Parquet with a glob, not through Spark's
  `_spark_metadata` commit log. A file from a batch that crashed before commit
  could be read; Spark (and a Snowflake external table built from the commit
  log) would not see it. A production reader should use the commit log or a
  table format such as Delta.
- Pings later than the watermark are dropped by the stream, by design. The
  workflow proves they are dropped; it does not route them anywhere for repair.
- Single runner, small synthetic dataset: the timings are for comparing
  changes, not a capacity figure.
- GPS km is straight-line distance between pings, a lower bound on road distance.
