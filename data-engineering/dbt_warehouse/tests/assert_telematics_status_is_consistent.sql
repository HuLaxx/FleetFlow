-- Status, counts and offsets must agree with each other and with the configured windows.
{{ config(tags=['telematics']) }}
select event_id, telematics_status, gps_pings_in_window, nearest_ping_offset_s, stop_ping_offset_s
from {{ ref('fct_delivery_telematics') }}
where (telematics_status = 'no_gps' and (gps_pings_in_window <> 0 or nearest_ping_offset_s is not null))
   or (telematics_status <> 'no_gps' and gps_pings_in_window = 0)
   or (nearest_ping_offset_s > {{ var('gps_match_window_seconds') }})
   or (is_gps_confirmed <> (telematics_status = 'confirmed_stop'))
   or (is_gps_confirmed and (stop_ping_offset_s > {{ var('gps_stop_window_seconds') }}
                             or stop_ping_offset_s < nearest_ping_offset_s))
