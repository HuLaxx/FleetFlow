-- Streaming silver GPS pings, typed. One row per event_id (Spark de-duplicates on event_id
-- within the watermark; fct_gps_pings enforces uniqueness again with its unique key).
{{ config(materialized='view') }}

select
    event_id,
    cast(event_time as timestamp)   as event_time,
    cast(event_date as date)        as event_date,
    vehicle_id,
    driver_id,
    route_id,
    cast(latitude as double)        as latitude,
    cast(longitude as double)       as longitude,
    cast(speed_kmh as double)       as speed_kmh,
    cast(heading as double)         as heading,
    cast(accuracy_m as double)      as accuracy_m,
    is_moving,
    cast(kafka_partition as integer) as kafka_partition,
    cast(kafka_offset as bigint)    as kafka_offset,
    cast(ingested_at as timestamp)  as ingested_at
from {{ source('silver', 'gps_events') }}
