from pathlib import Path

import pytest

from warehouse_portability import lint

PROJECT = Path(__file__).resolve().parents[2] / "dbt_warehouse"

# The pre-change KPI model: 3 of 840 cells differed between DuckDB and the Snowflake build in CI.
OLD_KPIS = """\
select
    round(avg(case when f.is_delivered then 1.0 else 0.0 end), 4)   as success_rate,
    round(avg(f.lateness_minutes), 1)                               as avg_lateness_minutes,
    round(sum(f.distance_km), 1)                                    as total_distance_km
from {{ ref('fct_deliveries') }} f
"""

# dim_date as it was before this change: builds on both warehouses, disagrees on three columns.
OLD_DIM_DATE = """\
with days as (
    select distinct delivery_date as date_day from {{ ref('stg_deliveries') }}
)
select
    cast(replace(cast(date_day as varchar), '-', '') as integer) as date_key,
    date_day,
    year(date_day)      as year,
    monthname(date_day) as month_name,
    dayofweek(date_day) as day_of_week,
    dayname(date_day)   as day_name
from days
"""


def codes(findings):
    return [f.code for f in findings]


def test_old_dim_date_is_flagged_on_the_right_lines():
    found = lint.lint_sql(OLD_DIM_DATE, "dim_date.sql")
    assert [(f.line, f.code) for f in found] == [(5, "WP003"), (8, "WP001"), (9, "WP002"), (10, "WP001")]
    assert "date_key" in found[0].message
    assert found[1].snippet.startswith("monthname(date_day)")


def test_old_kpi_rounding_is_flagged():
    assert [(f.line, f.code) for f in lint.lint_sql(OLD_KPIS)] == [(2, "WP006"), (3, "WP006"), (4, "WP006")]


@pytest.mark.parametrize(
    "sql, code",
    [
        ("select dayname(d) from t", "WP001"),
        ("select MONTHNAME (d) from t", "WP001"),
        ("select weekday(d) from t", "WP002"),
        ("select extract(dow from d) from t", "WP002"),
        ("select extract( DayOfWeek from d) from t", "WP002"),
        ("select replace(cast(d as string), '-', '') from t", "WP003"),
        ("select * from read_parquet('x/*.parquet')", "WP004"),
        ("select strftime(d, '%Y') from t", "WP004"),
        ("select date_diff('day', a, b) from t", "WP004"),
        ("select iff(a, 1, 0) from t", "WP005"),
        ("select dayofweekiso(d) from t", "WP005"),
        ("select * from t, lateral flatten(input => t.v)", "WP005"),
        ("select round(avg(lateness_minutes), 1) from t", "WP006"),
        ("select ROUND( sum(distance_km), 1) from t", "WP006"),
    ],
)
def test_each_rule_fires(sql, code):
    assert codes(lint.lint_sql(sql)) == [code]


@pytest.mark.parametrize(
    "sql",
    [
        "select extract(isodow from d), extract(day from d) from t",  # ISO is portable
        "select {{ dbt.datediff('a', 'b', 'day') }} from t",  # macros are fine
        "{# monthname(d) in a Jinja comment #} select 1",
        "{% set x = 'dayname(d)' %} select 1",
        "-- dayname(d) in a SQL comment\nselect 1",
        "/* strftime(d, '%Y')\n spans lines */ select 1",
        "select 'call dayname(d) later' as note",  # inside a string literal
        "select my_dayname(d), daynames from t",  # word boundaries
        "select replace(name, '-', '') from t",  # replace without a cast to text
        "select round(a * 1.0 / b, 4), {{ round_fixed(fixed_sum('x'), 1) }} from t",
    ],
)
def test_portable_or_non_code_text_is_not_flagged(sql):
    assert lint.lint_sql(sql) == []


def test_line_numbers_survive_multiline_jinja_and_comments():
    sql = "{{ config(\n  materialized='table'\n) }}\n/* a\n b */\nselect\n  dayname(d)\nfrom t\n"
    [finding] = lint.lint_sql(sql)
    assert finding.line == 7


def test_strip_non_sql_keeps_length_and_lines():
    sql = "select {{ x }} -- c\n'it''s' /* y */"
    cleaned = lint.strip_non_sql(sql)
    assert len(cleaned) == len(sql)
    assert cleaned.count("\n") == sql.count("\n")
    assert "x" not in cleaned and "it" not in cleaned and "select" in cleaned


def test_repository_models_and_tests_are_portable():
    files = lint.iter_sql_files(PROJECT)
    assert len(files) >= 10, "expected the dbt_warehouse models and tests to be scanned"
    assert all("macros" not in f.parts for f in files)
    assert lint.lint_project(PROJECT) == [], lint.format_findings(lint.lint_project(PROJECT))


def test_macros_dir_is_not_scanned(tmp_path):
    (tmp_path / "macros").mkdir()
    (tmp_path / "macros" / "m.sql").write_text("{% macro snowflake__x(c) %}dayofweekiso({{ c }}){% endmacro %}")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "a.sql").write_text("select 1\n")
    assert lint.lint_project(tmp_path) == []


def test_cli_exit_codes_and_json(tmp_path, capsys):
    (tmp_path / "models").mkdir()
    bad = tmp_path / "models" / "bad.sql"
    bad.write_text("select monthname(d) from t\n")
    out = tmp_path / "report.json"
    assert lint.main([str(tmp_path), "--json-out", str(out)]) == 1
    report = __import__("json").loads(out.read_text())
    assert report["source_files_scanned"] == 1
    assert report["findings"][0]["path"] == "models/bad.sql"
    assert "models/bad.sql:1: WP001" in capsys.readouterr().err

    bad.write_text("select {{ month_name('d') }} from t\n")
    assert lint.main([str(tmp_path)]) == 0


def test_check_compiled_parses_snowflake_and_rejects_duckdb_only(tmp_path):
    pytest.importorskip("sqlglot")
    compiled = tmp_path / "compiled"
    (compiled / "models").mkdir(parents=True)
    (compiled / "models" / "ok.sql").write_text(
        "select dayofweekiso(d) as dow, md5(cast(id as varchar)) as k,\n"
        "  dateadd(day, -3, max(d)) as since from FLEETFLOW.silver.deliveries group by id, d"
    )
    (compiled / "models" / "leak.sql").write_text("select * from read_parquet('silver/*.parquet')")
    (compiled / "models" / "broken.sql").write_text("select from where (")
    parsed, findings = lint.check_compiled(compiled, "snowflake")
    assert parsed == 3
    by_file = {(f.path, f.code) for f in findings}
    assert ("models/leak.sql", "WP004") in by_file
    assert ("models/broken.sql", "WP900") in by_file
    assert not any(f.path == "models/ok.sql" for f in findings)


def test_cli_fails_when_compiled_dir_is_empty(tmp_path):
    pytest.importorskip("sqlglot")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "a.sql").write_text("select 1")
    (tmp_path / "compiled").mkdir()
    assert lint.main([str(tmp_path), "--compiled", str(tmp_path / "compiled")]) == 1
