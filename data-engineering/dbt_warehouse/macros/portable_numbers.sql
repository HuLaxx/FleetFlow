{#
  Deterministic rounding across warehouses.

  Summing DOUBLE values depends on the order rows are added, which differs between engines
  (and between parallel runs of the same engine), and a binary double such as -11.45 sits
  just below or above the halfway point. CI caught this: with raw doubles, 3 of 840 KPI
  cells differed by one unit in the last decimal between DuckDB and the Snowflake build.
  Aggregating and rounding through fixed-point DECIMAL makes both exact, so every warehouse
  rounds the same value the same way (half away from zero).
#}

{# Sum a floating-point measure as fixed-point DECIMAL: exact, so order no longer matters. #}
{% macro fixed_sum(expression, scale=3) -%}
    sum(cast({{ expression }} as decimal(38, {{ scale }})))
{%- endmacro %}

{# Average a floating-point measure as fixed-point DECIMAL. #}
{% macro fixed_avg(expression, scale=3) -%}
    avg(cast({{ expression }} as decimal(38, {{ scale }})))
{%- endmacro %}

{# Round through DECIMAL with 6 guard digits, so a ratio computed in DOUBLE on one engine and in
   exact NUMBER on another rounds to the same result. #}
{% macro round_fixed(expression, scale) -%}
    round(cast({{ expression }} as decimal(38, {{ scale + 6 }})), {{ scale }})
{%- endmacro %}
