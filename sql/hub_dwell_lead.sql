-- Hub dwell time: how long does a shipment sit at each hub?
-- Uses LEAD() on the scan event stream to find the next event timestamp,
-- then computes dwell in hours. DENSE_RANK ranks hubs by avg dwell.
-- Demonstrates: LEAD() on event-log data + DENSE_RANK + time interval arithmetic

WITH ordered_scans AS (
    SELECT
        se.shipment_id,
        se.hub_id,
        se.scan_status,
        se.scanned_at,
        LEAD(se.scanned_at) OVER (
            PARTITION BY se.shipment_id
            ORDER BY se.scanned_at
        ) AS next_scan_at,
        LEAD(se.hub_id) OVER (
            PARTITION BY se.shipment_id
            ORDER BY se.scanned_at
        ) AS next_hub_id
    FROM fact_scan_events se
    WHERE se.scan_status IN ('ARRIVED_HUB', 'DEPARTED_HUB')
),
hub_dwell AS (
    SELECT
        hub_id,
        COUNT(*)                                                               AS event_count,
        ROUND(AVG((JULIANDAY(next_scan_at) - JULIANDAY(scanned_at)) * 24), 2) AS avg_dwell_hours,
        ROUND(MAX((JULIANDAY(next_scan_at) - JULIANDAY(scanned_at)) * 24), 2) AS max_dwell_hours
    FROM ordered_scans
    WHERE next_scan_at IS NOT NULL
      AND next_hub_id = hub_id    -- same hub = dwell, different hub = transit
    GROUP BY hub_id
)
SELECT
    h.hub_id,
    h.hub_name,
    h.hub_type,
    h.zone,
    h.is_bottleneck,
    hd.event_count,
    hd.avg_dwell_hours,
    hd.max_dwell_hours,
    DENSE_RANK() OVER (ORDER BY hd.avg_dwell_hours DESC) AS dwell_rank
FROM hub_dwell hd
JOIN dim_hubs h ON hd.hub_id = h.hub_id
ORDER BY avg_dwell_hours DESC;
