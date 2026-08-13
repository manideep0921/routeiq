"""
Scores every route (0–100 risk score) and every agent (0–100 risk score)
using weighted formulas. Outputs:
  data/staging/route_scores.csv
  data/staging/agent_scores.csv
  output/sla_breach_watchlist.csv   — Q4 routes flagged for ops review
  output/agent_review_list.csv      — agents with high risk or failure streaks
"""
import os
import sqlite3
import numpy as np
import pandas as pd

DB_PATH = "routeiq.db"


ROUTE_STATS_SQL = """
SELECT
    s.route_id,
    r.transport_mode,
    r.route_distance_km,
    COUNT(*)                                                          AS total_shipments,
    SUM(CASE WHEN s.delivery_status = 'DELIVERED' THEN 1 ELSE 0 END) AS delivered,
    SUM(CASE WHEN s.delivery_status = 'RTO'        THEN 1 ELSE 0 END) AS rto_count,
    SUM(CASE WHEN s.delivery_status = 'DELIVERED'
              AND s.actual_delivery_date > s.promised_delivery_date
             THEN 1 ELSE 0 END)                                       AS breach_count,
    ROUND(AVG(CASE WHEN s.delivery_status = 'DELIVERED'
                   THEN JULIANDAY(s.actual_delivery_date) - JULIANDAY(s.shipment_date)
                   END), 2)                                           AS avg_transit_days,
    r.standard_transit_hours / 24.0                                   AS standard_transit_days
FROM fact_shipments s
JOIN dim_routes r ON s.route_id = r.route_id
GROUP BY s.route_id
HAVING total_shipments >= 10;
"""

AGENT_STATS_SQL = """
SELECT
    a.agent_id,
    a.agent_name,
    a.performance_tier,
    h.hub_name,
    h.zone,
    COUNT(DISTINCT s.shipment_id)                                      AS total_shipments,
    SUM(CASE WHEN s.delivery_status = 'DELIVERED' THEN 1 ELSE 0 END)  AS delivered,
    SUM(CASE WHEN s.delivery_status IN ('FAILED_DELIVERY','RTO')
             THEN 1 ELSE 0 END)                                        AS failed,
    ROUND(AVG(s.attempt_count), 2)                                     AS avg_attempts,
    ROUND(AVG(CASE WHEN s.delivery_status = 'DELIVERED'
                   THEN JULIANDAY(s.actual_delivery_date) - JULIANDAY(s.promised_delivery_date)
                   END), 2)                                            AS avg_days_vs_promise
FROM fact_shipments s
JOIN dim_agents a ON s.agent_id = a.agent_id
JOIN dim_hubs   h ON a.hub_id   = h.hub_id
GROUP BY a.agent_id
HAVING total_shipments >= 5;
"""


def score_routes(df):
    df = df.copy()
    df["breach_rate"]  = df["breach_count"] / df["delivered"].replace(0, np.nan)
    df["rto_rate"]     = df["rto_count"]    / df["total_shipments"]
    df["delay_ratio"]  = (df["avg_transit_days"] / df["standard_transit_days"].replace(0, np.nan)).fillna(1.0)

    df["breach_score"] = np.clip(df["breach_rate"].fillna(0) / 0.6 * 100, 0, 100)
    df["rto_score"]    = np.clip(df["rto_rate"].fillna(0)    / 0.25 * 100, 0, 100)
    df["delay_score"]  = np.clip((df["delay_ratio"] - 1.0)   / 1.5 * 100, 0, 100)

    df["risk_score"] = (
        df["breach_score"] * 0.50 +
        df["rto_score"]    * 0.30 +
        df["delay_score"]  * 0.20
    ).round(1)

    df["risk_label"] = pd.cut(
        df["risk_score"],
        bins=[0, 25, 50, 75, 100],
        labels=["Low", "Medium", "High", "Critical"],
        include_lowest=True,
    )
    return df


def score_agents(df):
    df = df.copy()
    df["fail_rate"]   = df["failed"] / df["total_shipments"]
    df["days_late"]   = df["avg_days_vs_promise"].fillna(0).clip(lower=0)

    df["fail_score"]  = np.clip(df["fail_rate"]  / 0.30 * 100, 0, 100)
    df["late_score"]  = np.clip(df["days_late"]  / 5.0  * 100, 0, 100)
    df["attempt_score"] = np.clip((df["avg_attempts"] - 1) / 2.0 * 100, 0, 100)

    df["risk_score"] = (
        df["fail_score"]    * 0.45 +
        df["late_score"]    * 0.35 +
        df["attempt_score"] * 0.20
    ).round(1)

    df["risk_label"] = pd.cut(
        df["risk_score"],
        bins=[0, 25, 50, 75, 100],
        labels=["Low", "Medium", "High", "Critical"],
        include_lowest=True,
    )
    return df


def main():
    print("[route_scoring] Loading agent and route stats...")
    conn = sqlite3.connect(DB_PATH)
    route_df = pd.read_sql_query(ROUTE_STATS_SQL, conn)
    agent_df = pd.read_sql_query(AGENT_STATS_SQL, conn)
    conn.close()

    route_df = score_routes(route_df)
    agent_df = score_agents(agent_df)

    os.makedirs("data/staging", exist_ok=True)
    route_df.to_csv("data/staging/route_scores.csv", index=False)
    agent_df.to_csv("data/staging/agent_scores.csv", index=False)

    # Merge with NTILE breach_quartile from sla_analysis output
    sla = pd.read_csv("data/staging/route_sla.csv")[["route_id", "breach_quartile"]]
    route_df = route_df.merge(sla, on="route_id", how="left")

    watchlist_cols = ["route_id", "transport_mode", "route_distance_km",
                      "total_shipments", "breach_count", "breach_rate",
                      "rto_rate", "risk_score", "risk_label", "breach_quartile"]
    breach_watchlist = route_df[route_df["breach_quartile"] == 4].sort_values("risk_score", ascending=False)
    os.makedirs("output", exist_ok=True)
    breach_watchlist[watchlist_cols].to_csv("output/sla_breach_watchlist.csv", index=False)

    # Load failure streaks to merge with agent scores
    streaks = pd.read_csv("data/staging/agent_failure_streaks.csv")
    streak_counts = streaks.groupby("agent_id")["streak_length"].sum().reset_index().rename(
        columns={"streak_length": "total_streak_failures"}
    )
    agent_df = agent_df.merge(streak_counts, on="agent_id", how="left")
    agent_df["total_streak_failures"] = agent_df["total_streak_failures"].fillna(0).astype(int)

    review_cols = ["agent_id", "agent_name", "performance_tier", "hub_name", "zone",
                   "total_shipments", "failed", "fail_rate", "avg_attempts",
                   "risk_score", "risk_label", "total_streak_failures"]
    agent_review = agent_df[
        (agent_df["risk_label"].isin(["High", "Critical"])) |
        (agent_df["total_streak_failures"] > 0)
    ].sort_values("risk_score", ascending=False)
    agent_review[review_cols].to_csv("output/agent_review_list.csv", index=False)

    route_labels = route_df["risk_label"].value_counts().to_dict()
    agent_labels = agent_df["risk_label"].value_counts().to_dict()
    print(f"  Route risk distribution : {route_labels}")
    print(f"  Agent risk distribution : {agent_labels}")
    print(f"  SLA breach watchlist    : {len(breach_watchlist):,} Q4 routes")
    print(f"  Agent review list       : {len(agent_review):,} agents")
    print("[route_scoring] Done.")


if __name__ == "__main__":
    main()
