-- The telematics fact keeps the delivery grain: one row per attempt, none added or lost by the join.
{{ config(tags=['telematics']) }}
select d.n as attempts, t.n as telematics_rows
from (select count(*) as n from {{ ref('fct_deliveries') }}) d
cross join (select count(*) as n from {{ ref('fct_delivery_telematics') }}) t
where d.n <> t.n
