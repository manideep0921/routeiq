-- Monthly SLA breach rate with 3-month rolling average.
-- Uses a date-range self-join instead of ROWS BETWEEN (SQLite-compatible).
-- Demonstrates: rolling window via self-join + DENSE_RANK on time series

WITH monthly_breach AS (
    SELECT
        strftime('%Y-%m', shipment_date) AS month,
        COUNT(*)                          AS total_shipments,
        SUM(CASE WHEN delivery_status = 'DELIVERED'
                  AND actual_delivery_date > promised_delivery_date
                 THEN 1 ELSE 0 END)       AS breach_count,
        ROUND(
            SUM(CASE WHEN delivery_status = 'DELIVERED'
                      AND actual_delivery_date > promised_delivery_date
                     THEN 1.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN delivery_status = 'DELIVERED'
                             THEN 1 ELSE 0 END), 0) * 100, 2
        ) AS breach_rate_pct
    FROM fact_shipments
    GROUP BY month
),
rolling_avg AS (
    SELECT
        m1.month,
        m1.total_shipments,
        m1.breach_count,
        m1.breach_rate_pct,
        ROUND(AVG(m2.breach_rate_pct), 2) AS rolling_3m_breach_pct
    FROM monthly_breach m1
    JOIN monthly_breach m2
      ON m2.month BETWEEN
             strftime('%Y-%m', DATE(m1.month || '-01', '-2 months'))
         AND m1.month
    GROUP BY m1.month
)
SELECT
    month,
    total_shipments,
    breach_count,
    breach_rate_pct,
    rolling_3m_breach_pct,
    DENSE_RANK() OVER (ORDER BY breach_rate_pct DESC) AS worst_month_rank
FROM rolling_avg
ORDER BY month;
