-- Grain: one row per delivery attempt in fct_deliveries (batch lakehouse), enriched with
-- the GPS pings (streaming silver) of the same vehicle around `attempted_at`.
--   gps_pings_in_window   pings within +/- gps_match_window_seconds
--   stop_ping_offset_s    closest ping within +/- gps_stop_window_seconds and slower than
--                         gps_stop_speed_kmh, i.e. evidence the van stopped at the drop
--   telematics_status     confirmed_stop | gps_no_stop | no_gps
-- The same rules are implemented independently in streaming/stream_to_lakehouse.py and
-- compared row by row in CI.
{% set match_s = var('gps_match_window_seconds') %}
{% set stop_s = var('gps_stop_window_seconds') %}
{% set stop_kmh = var('gps_stop_speed_kmh') %}

with attempts as (
    select event_id, date_key, depot_key, vehicle_key, driver_key, delivery_date,
           attempted_at, status, is_delivered, is_on_time
    from {{ ref('fct_deliveries') }}
),

matched as (
    select
        a.event_id,
        p.speed_kmh,
        abs({{ dbt.datediff('a.attempted_at', 'p.event_time', 'second') }}) as offset_s
    from attempts a
    join {{ ref('fct_gps_pings') }} p
      on p.vehicle_key = a.vehicle_key
     and p.event_time between {{ dbt.dateadd('second', -match_s, 'a.attempted_at') }}
                          and {{ dbt.dateadd('second', match_s, 'a.attempted_at') }}
),

per_attempt as (
    select
        event_id,
        count(*)      as gps_pings_in_window,
        min(offset_s) as nearest_ping_offset_s,
        min(case when offset_s <= {{ stop_s }} and speed_kmh < {{ stop_kmh }} then offset_s end)
                      as stop_ping_offset_s
    from matched
    group by event_id
)

select
    a.event_id,
    a.date_key,
    a.depot_key,
    a.vehicle_key,
    a.driver_key,
    a.delivery_date,
    a.attempted_at,
    a.status,
    a.is_delivered,
    a.is_on_time,
    coalesce(m.gps_pings_in_window, 0)       as gps_pings_in_window,
    cast(m.nearest_ping_offset_s as integer) as nearest_ping_offset_s,
    cast(m.stop_ping_offset_s as integer)    as stop_ping_offset_s,
    m.stop_ping_offset_s is not null         as is_gps_confirmed,
    case
        when m.event_id is null then 'no_gps'
        when m.stop_ping_offset_s is not null then 'confirmed_stop'
        else 'gps_no_stop'
    end                                      as telematics_status
from attempts a
left join per_attempt m on m.event_id = a.event_id
