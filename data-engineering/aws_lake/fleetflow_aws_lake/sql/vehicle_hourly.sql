-- Hourly per-vehicle GPS aggregates from the clean layer.
-- Input relation: clean_events (one event date). Duplicates across batches
-- (producer retries, or a zombie consumer's stray object) are removed on
-- event_id, keeping the earliest arrival.
-- Uses only functions shared by DuckDB and Athena (Trino); it is executed with
-- DuckDB here because Athena is not available in the emulator.
WITH ranked AS (
    SELECT
        *,
        row_number() OVER (
            PARTITION BY event_id
            ORDER BY arrival_time, shard_id, sequence_number
        ) AS rn
    FROM clean_events
),
deduped AS (
    SELECT * FROM ranked WHERE rn = 1
)
SELECT
    vehicle_id,
    date_trunc('hour', event_time) AS event_hour,
    count(*) AS pings,
    avg(speed_kmh) AS avg_speed_kmh,
    max(speed_kmh) AS max_speed_kmh,
    avg(CASE WHEN is_moving THEN 1.0 ELSE 0.0 END) AS moving_share,
    min(event_time) AS first_seen,
    max(event_time) AS last_seen
FROM deduped
GROUP BY vehicle_id, date_trunc('hour', event_time)
ORDER BY vehicle_id, event_hour
