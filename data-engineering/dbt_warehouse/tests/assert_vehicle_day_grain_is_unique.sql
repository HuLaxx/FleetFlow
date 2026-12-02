-- One row per vehicle and day; GPS distance and confirmation rate stay in range.
{{ config(tags=['telematics']) }}
select vehicle_key, activity_date, count(*) as n
from {{ ref('fct_vehicle_daily_telematics') }}
group by vehicle_key, activity_date
having count(*) > 1
    or min(gps_km) < 0
    or min(gps_confirmation_rate) < 0
    or max(gps_confirmation_rate) > 1
