"""Keep the dbt_warehouse models portable between DuckDB and Snowflake, and prove it.

* ``lint``           - flags SQL whose result differs between the two warehouses
* ``snowflake_load`` - loads the Spark silver Parquet into a Snowflake SILVER schema
* ``parity``         - compares every gold table built on DuckDB and on Snowflake row by row
* ``ci_report``      - renders the CI results as a PR comment
"""
