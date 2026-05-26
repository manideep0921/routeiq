"""
Orchestrates the full RouteIQ pipeline.
Usage: python run_pipeline.py

Steps:
  1. ingest_validate  — DQ checks, recovery, circuit breaker, SQLite load
  2. sla_analysis     — NTILE route SLA, hub dwell LEAD, monthly trend, agent streaks
  3. route_scoring    — weighted risk scores for routes and agents
  4. export_report    — Excel report + watchlist CSVs
"""
import importlib
import sys
import time

STEPS = [
    ("ingest_validate", "Ingest & Validate"),
    ("sla_analysis",    "SLA Analysis"),
    ("route_scoring",   "Route & Agent Scoring"),
    ("export_report",   "Export Reports"),
]


def run_step(module_name, label):
    print(f"\n{'='*55}")
    print(f"  STEP: {label}")
    print(f"{'='*55}")
    sys.argv = [module_name + ".py"]
    t0 = time.time()
    try:
        mod = importlib.import_module(module_name)
        mod.main()
    except SystemExit as e:
        if e.code != 0:
            print(f"\n[PIPELINE HALTED] Step '{label}' exited with code {e.code}.")
            sys.exit(e.code)
    print(f"  Completed in {time.time() - t0:.1f}s")


def main():
    print("\nRouteIQ — Last-Mile Delivery Intelligence Pipeline")
    t0 = time.time()
    for module_name, label in STEPS:
        run_step(module_name, label)
    print(f"\n{'='*55}")
    print(f"  PIPELINE COMPLETE in {time.time() - t0:.1f}s")
    print(f"  Outputs:")
    print(f"    output/delivery_ops_report.xlsx")
    print(f"    output/sla_breach_watchlist.csv")
    print(f"    output/agent_review_list.csv")
    print(f"  DB: routeiq.db")
    print(f"{'='*55}\n")


if __name__ == "__main__":
    main()
