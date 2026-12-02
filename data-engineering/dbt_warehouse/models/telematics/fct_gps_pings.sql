-- Grain: one row per GPS ping (event_id) that reached streaming silver.
-- Incremental with the same contract as fct_deliveries: re-process the trailing
-- `lookback_days` of event dates so pings that arrive late (but inside the stream's
-- watermark) are merged into their own day; unique_key makes re-runs idempotent.
{{ config(
    materialized='incremental',
    unique_key='event_id',
    incremental_strategy='delete+insert',
    on_schema_change='fail'
) }}

select
    g.event_id,
    cast(replace(cast(g.event_date as varchar), '-', '') as integer) as date_key,
    {{ surrogate_key('g.vehicle_id') }} as vehicle_key,
    g.driver_id,
    g.event_time,
    g.event_date,
    g.latitude,
    g.longitude,
    g.speed_kmh,
    g.is_moving,
    g.kafka_partition,
    g.kafka_offset,
    g.ingested_at
from {{ ref('stg_gps_events') }} g
{% if is_incremental() %}
where g.event_date >= (
    select {{ dbt.dateadd('day', -var('lookback_days'), 'max(event_date)') }} from {{ this }}
)
{% endif %}
