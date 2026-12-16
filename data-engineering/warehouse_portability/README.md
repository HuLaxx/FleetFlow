# Warehouse portability (DuckDB ⇄ Snowflake)

The `dbt_warehouse` models run on DuckDB locally and in CI, and are written for Snowflake too.
This package keeps that claim honest. Before it existed, `dim_date` built on both warehouses
but returned different values on each: full vs abbreviated month and day names, day numbers
that depended on Snowflake's `WEEK_START`, and a date key that depended on
`DATE_OUTPUT_FORMAT`. When the first parity run compared the builds, it also found KPI cells
that differed by one unit in the last decimal.

| Module | What it does |
| --- | --- |
| `lint.py` | Fails on SQL whose result differs between the warehouses (rules WP001–WP006) in `models/`, `tests/` and `analyses/`, with `file:line` output. Jinja, comments and string literals are ignored. With `--compiled`, it also parses the compiled Snowflake SQL with sqlglot. |
| `snowflake_load.py` | Loads the Spark silver Parquet into a Snowflake `SILVER` schema through the connector, then checks the row counts it reads back. It runs against a real account or the fakesnow emulator. |
| `parity.py` | Compares every gold table from the DuckDB build with the Snowflake build, row by row on the primary key, with a float tolerance. |
| `ci_report.py` | Builds the PR comment for `.github/workflows/warehouse-portability.yml`. |

The portable SQL lives in `dbt_warehouse/macros/portable_dates.sql` and `portable_numbers.sql`:

| Macro | Instead of |
| --- | --- |
| `date_key`, `iso_day_of_week`, `month_name`, `day_name` | `replace(cast(d as varchar), '-', '')`, `dayofweek`, `monthname`, `dayname` |
| `fixed_sum`, `fixed_avg`, `round_fixed` | `round(sum(double), n)`, `round(avg(double), n)` |

## Evidence

CI run [47568817283](https://github.com/HuLaxx/FleetFlow/actions/runs/47568817283) used synthetic data: 14 days × 300 orders/day.

- dbt-snowflake on the emulator passed 44/44 nodes on both the full build and the incremental build.
- sqlglot parsed all 44 compiled files as Snowflake.
- 0 of 100,826 gold cells differed from the DuckDB build.

The first run found 3 KPI cells that differed by one unit in the last decimal. That led to the fixed-point rounding macros. Details are in [docs/IMPROVEMENT_LOG.md](../../docs/IMPROVEMENT_LOG.md).

## Run it

```bash
export PYTHONPATH=data-engineering
python -m pytest data-engineering/warehouse_portability/tests -v
python -m warehouse_portability.lint data-engineering/dbt_warehouse

# Snowflake emulator, after building the silver layer (see ../lakehouse/README.md):
pip install -r data-engineering/warehouse_portability/requirements-snowflake.txt
fakesnow -s -p 64616 &
python -m warehouse_portability.snowflake_load --silver-dir data/lakehouse/silver --target emulator
(cd data-engineering/dbt_warehouse && dbt build --profiles-dir . --target snowflake_emulator --target-path target-sf \
  --exclude 'source:silver.gps_events+')
python -m warehouse_portability.parity --duckdb-dir data/lakehouse/gold_duckdb --target emulator
```

To use a real Snowflake account, set `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PASSWORD`
and optionally `SNOWFLAKE_ROLE`, `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_DATABASE`. Then use
`--target live` and dbt `--target snowflake`. In CI, the `live` job runs only when those exist as
repository secrets.

The excluded models (`models/telematics`) read the Kafka stream's silver, which a batch run does
not produce. The source lint covers their SQL, but this gate does not build them. On a branch
without those models the selector matches nothing and dbt prints a warning.

## What the emulator does and does not prove

fakesnow implements the Snowflake connector's HTTP protocol and translates Snowflake SQL to DuckDB
with sqlglot. A green emulator run proves four things:

- the real dbt-snowflake adapter builds every model and test,
- the incremental `delete+insert` re-run works,
- the compiled SQL parses as Snowflake,
- the results match the DuckDB build cell by cell.

It does not prove anything about Snowflake's own engine, its numeric types or its session
parameters. Only the `live` job can prove that, and it has not run, because no account is
configured. All data is synthetic.
