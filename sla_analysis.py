"""
Computes SLA breach rates, hub dwell times, monthly trends, and
consecutive agent failure streaks. Writes results to data/staging/.
"""
import os
import sqlite3
import pandas as pd

DB_PATH = "routeiq.db"

# ── Query 1: Route SLA with NTILE quartile ────────────────────────────────────
ROUTE_SLA_SQL = """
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
    ROUND(route_distance_km, 1) AS route_distance_km,
    total_shipments,
    delivered_count,
    sla_breach_count,
    breach_rate_pct,
    avg_transit_days,
    NTILE(4) OVER (ORDER BY breach_rate_pct DESC) AS breach_quartile
FROM with_breach_rate
ORDER BY breach_rate_pct DESC;
"""

# ── Query 2: Hub dwell time using LEAD ────────────────────────────────────────
HUB_DWELL_SQL = """
WITH ordered_scans AS (
    SELECT
        se.shipment_id,
        se.hub_id,
        se.scan_status,
        se.scanned_at,
        LEAD(se.scanned_at)  OVER (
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
      AND next_hub_id = hub_id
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
"""

# ── Query 3: Monthly SLA trend with rolling 3-month average ──────────────────
MONTHLY_TREND_SQL = """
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
"""

# ── Query 4: Consecutive agent failure streaks (gaps-and-islands) ─────────────
AGENT_FAILURE_SQL = """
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
      AND s.delivery_status IN ('DELIVERED','FAILED_DELIVERY','RTO')
),
failure_flags AS (
    SELECT *,
        CASE WHEN delivery_status IN ('FAILED_DELIVERY','RTO') THEN 1 ELSE 0 END AS is_failure
    FROM agent_daily
),
consecutive_groups AS (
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
JOIN dim_agents a  ON fs.agent_id = a.agent_id
JOIN dim_hubs   h  ON a.hub_id    = h.hub_id
ORDER BY fs.streak_length DESC, fs.attempt_date;
"""


def main():
    print("[sla_analysis] Connecting to database...")
    conn = sqlite3.connect(DB_PATH)

    print("[sla_analysis] Running Route SLA + NTILE query...")
    route_sla = pd.read_sql_query(ROUTE_SLA_SQL, conn)

    print("[sla_analysis] Running Hub Dwell LEAD query...")
    hub_dwell = pd.read_sql_query(HUB_DWELL_SQL, conn)

    print("[sla_analysis] Running Monthly Trend rolling-window query...")
    monthly = pd.read_sql_query(MONTHLY_TREND_SQL, conn)

    print("[sla_analysis] Running Agent Consecutive Failure (gaps-and-islands) query...")
    agent_failures = pd.read_sql_query(AGENT_FAILURE_SQL, conn)

    conn.close()

    os.makedirs("data/staging", exist_ok=True)
    route_sla.to_csv("data/staging/route_sla.csv", index=False)
    hub_dwell.to_csv("data/staging/hub_dwell.csv", index=False)
    monthly.to_csv("data/staging/monthly_trend.csv", index=False)
    agent_failures.to_csv("data/staging/agent_failure_streaks.csv", index=False)

    q4_routes = route_sla[route_sla["breach_quartile"] == 4]
    worst_hubs = hub_dwell[hub_dwell["dwell_rank"] <= 5]

    print(f"  Routes total          : {len(route_sla):,}")
    print(f"  Q4 (worst) routes     : {len(q4_routes):,}")
    print(f"  Hubs analyzed         : {len(hub_dwell):,}")
    print(f"  Top-5 dwell hubs      : avg {worst_hubs['avg_dwell_hours'].mean():.1f}h")
    print(f"  Monthly months        : {len(monthly)}")
    print(f"  Agent failure streaks : {len(agent_failures):,} (3+ consecutive fails)")
    print("[sla_analysis] Done.")


if __name__ == "__main__":
    main()
