<div align="center">

<img src="docs/dispatch-atlas.svg" alt="Schematic of city routes, a depot and delivery stops" width="100%" />

# FleetFlow

Delivery dispatch for a small fleet: plan routes under real constraints, track vehicles as GPS events come in, and turn the delivery history into a warehouse you can actually query.

[Live site](https://fleet-flow-rho.vercel.app) · [Run it locally](#run-it-locally) · [Lakehouse pipeline](data-engineering/lakehouse/README.md) · [Case study](docs/FLEETFLOW_ENGINEERING_CASE_STUDY_2026.md)

</div>

## The problem

At the start of a shift a dispatcher has a pile of orders, a handful of vans with limited capacity, delivery windows that customers were promised, and a city in between. Somebody has to decide which orders go together, in what order, and what to do when a van runs late. FleetFlow is my attempt at the software behind that decision, plus the data platform that tells you afterwards how the day went.

It has three parts:

- **Dispatch.** A FastAPI backend with OR-Tools solving the vehicle routing problem with capacity and time windows. A route is previewed first, saved as planned, and only goes out once a dispatcher approves it.
- **Live tracking.** GPS events go through Kafka (Redpanda locally) into PostGIS, and out to the map over WebSockets.
- **Data platform.** A lakehouse: raw data, a quality gate, PySpark for the cleaned layer, and a dbt star schema on top. Airflow runs it daily, and Terraform describes how it would run on Databricks in Azure.

## How the pieces fit

<img src="docs/dispatch-decision-sheet.svg" alt="Orders flow into capacity and time-window constraints, then to an OR-Tools route plan" width="100%" />

| Area | Where to look |
|---|---|
| Orders, vehicles, drivers | [API routes](backend/src/api/routes/) · [models](backend/src/models/) |
| Route optimisation | [OR-Tools solver](ml/route_optimizer.py) · [optimisation API](backend/src/api/routes/optimization.py) |
| Events and tracking | [Kafka producer](backend/src/events/producer.py) · [GPS consumer](backend/src/consumers/gps_consumer.py) · [WebSocket server](backend/src/websocket_server.py) |
| Streaming | [Spark Structured Streaming from Kafka to Parquet](data-engineering/streaming/gps_structured_stream.py) |
| Lakehouse | [quality gate](data-engineering/lakehouse/quality.py) · [Spark job](data-engineering/lakehouse/spark_job.py) · [dbt star schema](data-engineering/dbt_warehouse/) · [Airflow DAG](data-engineering/airflow/dags/lakehouse_daily.py) |
| Forecasting | [demand forecasting](ml/forecasting/) |
| Infrastructure | [Azure lakehouse Terraform](infra/azure-lakehouse/) · [Kubernetes](k8s/) · [monitoring](monitoring/) |
| Frontend | Next.js 16, React 19, tRPC, MapLibre and deck.gl ([app](frontend/src/app/)) |

## Numbers

These come from CI runs on generated data. They're useful for comparing changes, not as production figures.

- The Spark batch job processes 148,506 GPS rows in 10.6 s from cold, and 2.5 s on an idempotent re-run.
- The quality gate reconciles Parquet at about 143k rows/s. The lakehouse package has 83% test coverage.
- All 38 dbt nodes (models and tests) pass on both full and incremental builds, and silver and gold row counts reconcile.
- Spark Structured Streaming handles 15,414 events/s on 200,000 generated GPS events. Duplicates, late events and replays are dropped.

Method and full tables are in the [lakehouse README](data-engineering/lakehouse/README.md).

## Tests and CI

Every pull request runs backend and frontend checks. Other workflows cover:

- the GPS journey from browser to API, Kafka, PostGIS and back over WebSocket, in Chromium against real services
- the lakehouse end to end, including an incremental dbt re-run
- Spark batch and streaming jobs against a real broker
- Airflow DAG parsing and a full DAG run
- routing baselines
- Terraform validation
- a deploy to a local kind cluster
- container builds

## Run it locally

You need Docker, Node 20+ with pnpm, and Python 3.11.

```bash
git clone https://github.com/HuLaxx/FleetFlow.git
cd FleetFlow
cp .env.example .env
./scripts/run-local.sh          # Windows: .\scripts\run-local.ps1
```

That starts the infrastructure, the API, the WebSocket server and the frontend. Use `./scripts/dev-up.sh` for the infrastructure alone. Ports can shift if something is already running, and the chosen ones are written to `.env.ports`. Real road distances need OSRM data, which is a separate step: `./scripts/osrm-bootstrap.sh`. More in [docs/local-stack.md](docs/local-stack.md).

To run just the lakehouse:

```bash
pip install "pyspark==3.5.3" "pandas==2.2.3" "numpy<2" pytest dbt-duckdb duckdb   # Spark needs Java 17
export PYTHONPATH=data-engineering
python -m lakehouse.generate --out data/lakehouse --days 30 --orders-per-day 2000
python -m lakehouse.quality --root data/lakehouse --min-pass-rate 0.95
python -m lakehouse.spark_job --root data/lakehouse --start-date 2026-01-01 --end-date 2026-01-30
(cd data-engineering/dbt_warehouse && dbt build --profiles-dir .)
```

## The live site

[fleet-flow-rho.vercel.app](https://fleet-flow-rho.vercel.app) is the frontend with sample routes and stops. The backend, Kafka and the data platform run locally and in CI, not behind the public site.

## What's next

- Compare planned routes against a simple baseline on distance, time and unassigned stops, using a fixed set of scenarios.
- Use OSRM road distances in every solver run instead of the straight-line approximation.
- Actually deploy the Azure lakehouse. The Terraform validates, but I haven't applied it, to avoid cloud costs.

---

Built by [Rahul Khanke](https://portfolio.hulax.uk/) · [GitHub](https://github.com/HuLaxx) · [LinkedIn](https://www.linkedin.com/in/rahulkhanke/)
