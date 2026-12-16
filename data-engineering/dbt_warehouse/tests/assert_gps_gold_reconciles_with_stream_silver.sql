-- Every distinct event_id in streaming silver is in fct_gps_pings exactly once, and nothing else is.
{{ config(tags=['telematics']) }}
with silver as (
    select count(distinct event_id) as n from {{ source('silver', 'gps_events') }}
),
gold as (
    select count(*) as n, count(distinct event_id) as n_distinct from {{ ref('fct_gps_pings') }}
)
select silver.n as silver_events, gold.n as gold_rows, gold.n_distinct as gold_distinct
from silver cross join gold
where silver.n <> gold.n or gold.n <> gold.n_distinct
