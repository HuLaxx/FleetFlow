-- One row per calendar day present in the delivery fact.
-- Built only from the portable macros in macros/portable_dates.sql, so DuckDB and Snowflake
-- return identical rows (checked row by row in .github/workflows/warehouse-portability.yml).
with days as (
    select distinct delivery_date as date_day from {{ ref('stg_deliveries') }}
)
select
    {{ date_key('date_day') }}                               as date_key,
    date_day,
    cast(extract(year from date_day) as integer)             as year,
    cast(extract(quarter from date_day) as integer)          as quarter,
    cast(extract(month from date_day) as integer)            as month,
    {{ month_name('date_day') }}                             as month_name,
    {{ iso_day_of_week('date_day') }}                        as day_of_week,
    {{ day_name('date_day') }}                               as day_name,
    {{ iso_day_of_week('date_day') }} in (6, 7)              as is_weekend
from days
