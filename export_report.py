"""
Generates output/delivery_ops_report.xlsx with 5 styled sheets.
"""
import os
import sqlite3
import pandas as pd
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

DB_PATH = "routeiq.db"


def style_header(ws, color="1D4ED8"):
    fill = PatternFill(start_color=color, end_color=color, fill_type="solid")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center")
    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max_len + 4, 45)


def write_sheet(writer, df, name, color="1D4ED8"):
    df.to_excel(writer, sheet_name=name, index=False)
    style_header(writer.sheets[name], color)


def dq_summary():
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("""
        SELECT
            delivery_status,
            COUNT(*)                                    AS shipment_count,
            ROUND(COUNT(*) * 100.0 / SUM(COUNT(*)) OVER (), 2) AS pct,
            SUM(CASE WHEN dq_flag != '' THEN 1 ELSE 0 END)     AS flagged_count
        FROM fact_shipments
        GROUP BY delivery_status
        ORDER BY shipment_count DESC;
    """, conn)
    orphans = pd.read_sql_query(
        "SELECT COUNT(*) AS orphan_count FROM orphan_scan_events;", conn
    )
    conn.close()
    df["orphan_scan_events"] = orphans["orphan_count"].iloc[0]
    return df


def main():
    print("[export_report] Loading staging data...")
    route_sla    = pd.read_csv("data/staging/route_sla.csv")
    hub_dwell    = pd.read_csv("data/staging/hub_dwell.csv")
    monthly      = pd.read_csv("data/staging/monthly_trend.csv")
    agent_streaks = pd.read_csv("data/staging/agent_failure_streaks.csv")
    dq           = dq_summary()

    print("[export_report] Writing delivery_ops_report.xlsx...")
    os.makedirs("output", exist_ok=True)
    with pd.ExcelWriter("output/delivery_ops_report.xlsx", engine="openpyxl") as writer:
        write_sheet(writer, route_sla,      "Route SLA Performance",  color="1D4ED8")
        write_sheet(writer, hub_dwell,      "Hub Dwell Time",         color="065F46")
        write_sheet(writer, monthly,        "Monthly SLA Trend",      color="7C3AED")
        write_sheet(writer, agent_streaks,  "Agent Failure Streaks",  color="B91C1C")
        write_sheet(writer, dq,             "DQ Summary",             color="92400E")

    print(f"  Route SLA rows   : {len(route_sla):,}")
    print(f"  Hub dwell rows   : {len(hub_dwell):,}")
    print(f"  Monthly rows     : {len(monthly)}")
    print(f"  Failure streaks  : {len(agent_streaks):,}")
    print("[export_report] Done.")


if __name__ == "__main__":
    main()
