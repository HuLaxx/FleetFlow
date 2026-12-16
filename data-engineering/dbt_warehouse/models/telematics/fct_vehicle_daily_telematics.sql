-- Grain: one row per vehicle and UTC day with GPS activity or delivery attempts.
-- gps_km is the great-circle (haversine) distance between consecutive pings, a lower
-- bound on road distance; it is compared with an independent Python calculation in CI.
-- Legs are summed and rounded as fixed-point (macros/portable_numbers.sql), so the result does
-- not depend on the order an engine adds them; the output columns stay DOUBLE.
with ordered as (
    select
        vehicle_key,
        event_date,
        event_time,
        speed_kmh,
        latitude,
        longitude,
        lag(latitude)  over (partition by vehicle_key, event_date order by event_time, event_id) as prev_latitude,
        lag(longitude) over (partition by vehicle_key, event_date order by event_time, event_id) as prev_longitude
    from {{ ref('fct_gps_pings') }}
),

legs as (
    select
        vehicle_key,
        event_date,
        event_time,
        speed_kmh,
        case when prev_latitude is null then 0.0 else
            2 * 6371.0088 * asin(sqrt(
                power(sin(radians(latitude - prev_latitude) / 2), 2)
                + cos(radians(prev_latitude)) * cos(radians(latitude))
                * power(sin(radians(longitude - prev_longitude) / 2), 2)
            ))
        end as leg_km
    from ordered
),

gps as (
    select
        vehicle_key,
        event_date               as activity_date,
        count(*)                 as gps_pings,
        cast({{ round_fixed(fixed_sum('leg_km', 9), 3) }} as double) as gps_km,
        max(speed_kmh)           as max_speed_kmh,
        min(event_time)          as first_ping_at,
        max(event_time)          as last_ping_at
    from legs
    group by vehicle_key, event_date
),

attempts as (
    select
        vehicle_key,
        delivery_date                                               as activity_date,
        count(*)                                                    as attempts,
        sum(case when is_gps_confirmed then 1 else 0 end)           as gps_confirmed_attempts,
        sum(case when telematics_status = 'no_gps' then 1 else 0 end) as attempts_without_gps
    from {{ ref('fct_delivery_telematics') }}
    group by vehicle_key, delivery_date
)

select
    coalesce(g.vehicle_key, a.vehicle_key)                                   as vehicle_key,
    coalesce(g.activity_date, a.activity_date)                               as activity_date,
    {{ date_key('coalesce(g.activity_date, a.activity_date)') }}                as date_key,
    coalesce(g.gps_pings, 0)                                                 as gps_pings,
    coalesce(g.gps_km, 0.0)                                                  as gps_km,
    g.max_speed_kmh,
    g.first_ping_at,
    g.last_ping_at,
    coalesce(a.attempts, 0)                                                  as attempts,
    coalesce(a.gps_confirmed_attempts, 0)                                    as gps_confirmed_attempts,
    coalesce(a.attempts_without_gps, 0)                                      as attempts_without_gps,
    case when coalesce(a.attempts, 0) > 0
         then cast({{ round_fixed('a.gps_confirmed_attempts * 1.0 / a.attempts', 4) }} as double)
    end                                                                      as gps_confirmation_rate
from gps g
full outer join attempts a
  on a.vehicle_key = g.vehicle_key
 and a.activity_date = g.activity_date
