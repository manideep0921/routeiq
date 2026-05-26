-- Consecutive delivery failure detection using the gaps-and-islands pattern.
-- Finds agents with 3+ consecutive failed deliveries on the same day.
-- Demonstrates: 4-level CTE + ROW_NUMBER subtraction for consecutive grouping

WITH agent_daily AS (
    SELECT
        s.agent_id,
        DATE(s.shipment_date)  AS attempt_date,
        s.shipment_id,
        s.delivery_status,
        ROW_NUMBER() OVER (
            PARTITION BY s.agent_id, DATE(s.shipment_date)
            ORDER BY s.shipment_id
        ) AS daily_seq
    FROM fact_shipments s
    WHERE s.agent_id IS NOT NULL
      AND s.delivery_status IN ('DELIVERED', 'FAILED_DELIVERY', 'RTO')
),
failure_flags AS (
    SELECT *,
        CASE WHEN delivery_status IN ('FAILED_DELIVERY', 'RTO') THEN 1 ELSE 0 END AS is_failure
    FROM agent_daily
),
consecutive_groups AS (
    -- The key trick: subtracting a filtered row_number from the overall row_number
    -- gives a stable group key for consecutive same-value runs (gaps-and-islands).
    SELECT *,
        daily_seq - ROW_NUMBER() OVER (
            PARTITION BY agent_id, attempt_date, is_failure
            ORDER BY daily_seq
        ) AS grp
    FROM failure_flags
),
failure_streaks AS (
    SELECT
        agent_id,
        attempt_date,
        COUNT(*)       AS streak_length,
        MIN(daily_seq) AS streak_start
    FROM consecutive_groups
    WHERE is_failure = 1
    GROUP BY agent_id, attempt_date, grp
    HAVING streak_length >= 3
)
SELECT
    a.agent_id,
    a.agent_name,
    a.performance_tier,
    h.hub_name,
    h.zone,
    fs.attempt_date,
    fs.streak_length
FROM failure_streaks fs
JOIN dim_agents a ON fs.agent_id = a.agent_id
JOIN dim_hubs   h ON a.hub_id    = h.hub_id
ORDER BY fs.streak_length DESC, fs.attempt_date;
