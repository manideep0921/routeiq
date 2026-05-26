-- Route SLA breach rate with NTILE(4) performance quartile.
-- NTILE(4) divides all routes into 4 equal bands by breach rate.
-- breach_quartile = 4 → worst 25% of routes (ops team priority).
-- Demonstrates: NTILE window function + multi-level CTE

WITH route_sla AS (
    SELECT
        s.route_id,
        r.route_distance_km,
        r.transport_mode,
        COUNT(*)                                                          AS total_shipments,
        SUM(CASE WHEN s.delivery_status = 'DELIVERED' THEN 1 ELSE 0 END) AS delivered_count,
        SUM(CASE WHEN
                s.delivery_status = 'DELIVERED'
                AND s.actual_delivery_date > s.promised_delivery_date
            THEN 1 ELSE 0 END)                                            AS sla_breach_count,
        ROUND(AVG(CASE WHEN s.delivery_status = 'DELIVERED'
                       THEN JULIANDAY(s.actual_delivery_date)
                            - JULIANDAY(s.shipment_date)
                       END), 2)                                           AS avg_transit_days
    FROM fact_shipments s
    JOIN dim_routes r ON s.route_id = r.route_id
    GROUP BY s.route_id
    HAVING total_shipments >= 10
),
with_breach_rate AS (
    SELECT *,
        ROUND(sla_breach_count * 100.0 / NULLIF(delivered_count, 0), 2) AS breach_rate_pct
    FROM route_sla
)
SELECT
    route_id,
    transport_mode,
    total_shipments,
    delivered_count,
    sla_breach_count,
    breach_rate_pct,
    avg_transit_days,
    NTILE(4) OVER (ORDER BY breach_rate_pct DESC) AS breach_quartile
FROM with_breach_rate
ORDER BY breach_rate_pct DESC;
