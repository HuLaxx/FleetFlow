{#
  Cross-warehouse date helpers. The marts call these instead of warehouse functions whose
  results differ between DuckDB (local and CI) and Snowflake:

    monthname / dayname  DuckDB returns 'January' / 'Monday'; Snowflake returns 'Jan' / 'Mon'.
    dayofweek            DuckDB: 0 = Sunday. Snowflake: depends on the WEEK_START session parameter.
    cast(date as varchar) Snowflake formats with the DATE_OUTPUT_FORMAT session parameter, so a
                          date key built with replace(cast(d as varchar), '-', '') can change
                          with a session setting.

  `warehouse_portability/lint.py` fails CI if a model calls any of those directly.
#}

{# yyyymmdd integer key, e.g. 2026-01-31 -> 20260131. Pure arithmetic, no session settings. #}
{% macro date_key(column) -%}
    cast(
        extract(year from {{ column }}) * 10000
        + extract(month from {{ column }}) * 100
        + extract(day from {{ column }})
    as integer)
{%- endmacro %}


{# ISO 8601 day of week: 1 = Monday ... 7 = Sunday, independent of WEEK_START. #}
{% macro iso_day_of_week(column) -%}
    {{ return(adapter.dispatch('iso_day_of_week', 'fleetflow_warehouse')(column)) }}
{%- endmacro %}

{% macro default__iso_day_of_week(column) -%}
    cast(extract(isodow from {{ column }}) as integer)
{%- endmacro %}

{% macro snowflake__iso_day_of_week(column) -%}
    dayofweekiso({{ column }})
{%- endmacro %}


{# Full English month name from the month number, so no locale or dialect is involved. #}
{% macro month_name(column) -%}
    case cast(extract(month from {{ column }}) as integer)
        {%- for name in ['January', 'February', 'March', 'April', 'May', 'June', 'July',
                         'August', 'September', 'October', 'November', 'December'] %}
        when {{ loop.index }} then '{{ name }}'
        {%- endfor %}
    end
{%- endmacro %}


{# Full English day name from the ISO day of week. #}
{% macro day_name(column) -%}
    case {{ iso_day_of_week(column) }}
        {%- for name in ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'] %}
        when {{ loop.index }} then '{{ name }}'
        {%- endfor %}
    end
{%- endmacro %}
