-- The derived date parts must agree with each other and with date_key on every warehouse.
-- Returns offending rows; dbt fails the test if any come back.
select date_key, date_day, day_of_week, day_name, is_weekend
from {{ ref('dim_date') }}
where date_key <> year * 10000 + month * 100 + cast(extract(day from date_day) as integer)
   or (day_of_week in (6, 7)) <> is_weekend
   or (day_of_week = 1 and day_name <> 'Monday')
   or (day_of_week = 7 and day_name <> 'Sunday')
   or quarter <> floor((month + 2) / 3.0)
