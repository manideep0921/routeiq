# RouteIQ — Last-Mile Delivery Intelligence

A delivery operations analytics pipeline that ingests shipment and scanner event data,
detects delay patterns, scores route efficiency, and surfaces SLA breach risk —
the kind of system Delhivery, Flipkart, and Amazon Logistics ops teams run every day.

## Pipeline Architecture

```
data/raw/
  shipments.csv    (30k rows, multi-status with intentional data issues)
  scan_events.csv  (~130k rows, event log with out-of-order + orphan scans)
  hubs.csv         (80 rows, 5 designated bottleneck hubs)
  routes.csv       (200 rows)
  agents.csv       (300 rows, 3 performance tiers)
        │
        ▼
  generate_data.py     ← Step 0: synthetic data with tier/zone-based delay patterns
        │
        ▼
  ingest_validate.py   ← Step 1: 8 DQ checks, delivery date recovery from scan events,
        │                          circuit breaker, SQLite load
        ▼
  routeiq.db
    dim_hubs, dim_routes, dim_agents
    fact_shipments (with dq_flag)
    fact_scan_events, orphan_scan_events
        │
        ▼
  sla_analysis.py      ← Step 2: NTILE route SLA, hub dwell LEAD, monthly trend,
        │                          agent failure streaks (gaps-and-islands)
        ▼
  route_scoring.py     ← Step 3: weighted risk scores for routes and agents
        │
  output/
    sla_breach_watchlist.csv   (Q4 worst routes)
    agent_review_list.csv      (high-risk agents + streak failures)
        │
        ▼
  export_report.py     ← Step 4: 5-sheet Excel report
        │
  output/delivery_ops_report.xlsx
```

## Quick Start

```bash
pip install -r requirements.txt
python generate_data.py
python run_pipeline.py
```

## What Gets Validated

| Check | Action |
|---|---|
| `actual_delivery_date` < `shipment_date` | Hard quarantine (`DQ_NEGATIVE_TRANSIT`) |
| `promised_delivery_date` <= `shipment_date` | Hard quarantine (`DQ_PROMISED_BEFORE_SHIPPED`) |
| DELIVERED row with null `actual_delivery_date` | **Recover from scan events first**, else quarantine |
| Invalid `agent_id` / hub references | Soft flag (still analyzed at hub/zone level) |
| Out-of-order scan sequence (DEPARTED before ARRIVED) | Flag shipment (`DQ_SCAN_SEQUENCE_VIOLATION`) |
| Orphan scan events (no matching shipment) | Route to `orphan_scan_events` table |
| Duplicate scan events | Keep last, remove duplicates |
| Pass rate < 88% | **Circuit breaker: pipeline exits** |

## Key SQL Queries (in `sql/` folder)

| File | New Pattern | What it shows |
|---|---|---|
| `route_sla_ntile.sql` | `NTILE(4)` | Routes ranked into breach quartiles |
| `hub_dwell_lead.sql` | `LEAD()` on event log + `DENSE_RANK` | Per-hub dwell time from scanner stream |
| `monthly_trend_rolling.sql` | Date-range self-join rolling window | 3-month rolling SLA breach trend |
| `agent_failure_streaks.sql` | 4-level CTE gaps-and-islands | Consecutive failure detection |

## Data Generation Design

Delay probability is behaviorally modeled — not random:

| Factor | Effect |
|---|---|
| SURFACE route > 400 km | +15% breach probability |
| East/Northeast zone | +10% breach probability (infra reality) |
| Bottleneck hub (5 of 80) | +15% breach + higher dwell time |
| Risk tier LOW agent | +15% breach probability |
| COD shipment | +5% breach (customer not home with cash) |

This means the NTILE analysis, hub dwell ranking, and zone charts all produce **real patterns**, not noise.

## Interview Talking Points

1. **Cross-table data recovery** — 5% of DELIVERED shipments had a null delivery date (ETL failure). Instead of quarantining all of them, the pipeline checks the scan event log for a DELIVERED scan for that shipment and uses that timestamp. This recovered ~73% of affected rows. The engineering insight: before quarantining, always ask whether another table can serve as a recovery source.

2. **Rolling window in SQLite** — `ROWS BETWEEN 2 PRECEDING AND CURRENT ROW` is unreliable on aggregated CTEs in SQLite. Solved it with a date-range self-join: join the monthly CTE to itself where the right side's month falls within the 3-month window. More portable than window frames — works identically in SQLite, MySQL, and older SQL Server.

3. **Gaps-and-islands for consecutive failures** — detecting 3+ consecutive delivery failures per agent per day without procedural code. The pattern: subtract a failure-only row number from the overall daily row number — the result stays constant for consecutive failure runs, giving a stable group key. 4 CTEs, runs in under 200ms on 30k shipments.

## Stack

Python 3.10+ · Pandas · NumPy · Faker · SQLite · openpyxl · matplotlib

No Docker, no cloud, no external services required.

## Output

- `routeiq.db` — normalized schema with fact_shipments + fact_scan_events
- `output/delivery_ops_report.xlsx` — 5 sheets: Route SLA, Hub Dwell, Monthly Trend, Agent Streaks, DQ Summary
- `output/sla_breach_watchlist.csv` — Q4 worst-performing routes
- `output/agent_review_list.csv` — agents flagged for supervisor review
