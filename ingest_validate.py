"""
Loads raw CSVs, runs all DQ checks across shipments and scan events,
recovers missing delivery dates from scan events where possible,
and loads clean data into SQLite (routeiq.db).

DQ checks:
  Shipments: negative transit, null delivery date (recover or quarantine),
             invalid agent/hub refs, promised <= shipped date
  Scans    : out-of-order sequence, missing delivery scan, orphan scans,
             duplicate scans

Circuit breaker: < 88% shipment pass rate → sys.exit(1)
"""
import os
import json
import sqlite3
import sys
import pandas as pd

DB_PATH = "routeiq.db"
PASS_THRESHOLD = 0.88


# ── Load raw ──────────────────────────────────────────────────────────────────

def load_raw():
    ships = pd.read_csv("data/raw/shipments.csv", dtype=str)
    scans = pd.read_csv("data/raw/scan_events.csv", dtype=str)
    hubs  = pd.read_csv("data/raw/hubs.csv")
    routes = pd.read_csv("data/raw/routes.csv")
    agents = pd.read_csv("data/raw/agents.csv")
    return ships, scans, hubs, routes, agents


# ── Shipment DQ ───────────────────────────────────────────────────────────────

def check_shipments(ships, hubs, agents, scans):
    report = {}
    flags  = pd.Series([""] * len(ships), index=ships.index)

    ships["shipment_date"]          = pd.to_datetime(ships["shipment_date"],          errors="coerce")
    ships["promised_delivery_date"] = pd.to_datetime(ships["promised_delivery_date"], errors="coerce")
    ships["actual_delivery_date"]   = pd.to_datetime(ships["actual_delivery_date"],   errors="coerce")

    valid_hubs   = set(hubs["hub_id"])
    valid_agents = set(agents["agent_id"])
    valid_shipment_ids = set(ships["shipment_id"])

    # 1. Negative transit: actual_delivery_date < shipment_date
    neg_transit = (
        ships["actual_delivery_date"].notna() &
        (ships["actual_delivery_date"] < ships["shipment_date"])
    )
    report["negative_transit"] = int(neg_transit.sum())
    flags[neg_transit] += "DQ_NEGATIVE_TRANSIT;"

    # 2. Promised before shipped
    bad_promised = ships["promised_delivery_date"] <= ships["shipment_date"]
    report["promised_before_shipped"] = int(bad_promised.sum())
    flags[bad_promised] += "DQ_PROMISED_BEFORE_SHIPPED;"

    # 3. Null actual_delivery_date on DELIVERED rows — attempt recovery from scans
    null_delivered = (
        (ships["delivery_status"] == "DELIVERED") &
        ships["actual_delivery_date"].isna()
    )
    report["null_delivery_date_raw"] = int(null_delivered.sum())

    # Build a lookup: shipment_id → delivered scan timestamp
    delivered_scans = scans[scans["scan_status"] == "DELIVERED"][["shipment_id", "scanned_at"]].drop_duplicates("shipment_id")
    delivered_scans["scanned_at"] = pd.to_datetime(delivered_scans["scanned_at"], errors="coerce")
    recovery_map = delivered_scans.set_index("shipment_id")["scanned_at"].to_dict()

    recovered = 0
    for idx in ships[null_delivered].index:
        sid = ships.at[idx, "shipment_id"]
        if sid in recovery_map and pd.notna(recovery_map[sid]):
            ships.at[idx, "actual_delivery_date"] = recovery_map[sid]
            recovered += 1
        else:
            flags[idx] += "DQ_NULL_DELIVERY_DATE;"

    report["null_delivery_date_recovered"] = recovered
    report["null_delivery_date_quarantined"] = int(null_delivered.sum()) - recovered

    # 4. Invalid agent_id
    bad_agent = ~ships["agent_id"].isin(valid_agents)
    report["invalid_agent_id"] = int(bad_agent.sum())
    flags[bad_agent] += "DQ_INVALID_AGENT;"

    # 5. Invalid hub references
    bad_origin = ~ships["origin_hub_id"].isin(valid_hubs)
    bad_dest   = ~ships["destination_hub_id"].isin(valid_hubs)
    report["invalid_origin_hub"]      = int(bad_origin.sum())
    report["invalid_destination_hub"] = int(bad_dest.sum())
    flags[bad_origin] += "DQ_INVALID_ORIGIN_HUB;"
    flags[bad_dest]   += "DQ_INVALID_DEST_HUB;"

    ships["dq_flag"] = flags

    hard_quarantine = neg_transit | bad_promised | (flags.str.contains("DQ_NULL_DELIVERY_DATE"))
    clean    = ships[~hard_quarantine].copy()
    quarantined = ships[hard_quarantine].copy()

    total     = len(ships)
    pass_rate = len(clean) / total if total > 0 else 0

    report["total_shipments"]     = total
    report["clean_shipments"]     = len(clean)
    report["quarantined_shipments"] = len(quarantined)
    report["pass_rate_pct"]        = round(pass_rate * 100, 2)
    report["circuit_breaker"]      = pass_rate < PASS_THRESHOLD

    return clean, quarantined, report


# ── Scan event DQ ─────────────────────────────────────────────────────────────

def check_scans(scans, valid_shipment_ids):
    report = {}

    # 1. Duplicate scans — same shipment_id + scan_status + minute, keep last
    scans["minute"] = pd.to_datetime(scans["scanned_at"], errors="coerce").dt.floor("min")
    dupes = scans.duplicated(subset=["shipment_id", "scan_status", "minute"], keep="last")
    report["duplicate_scans_removed"] = int(dupes.sum())
    scans = scans[~dupes].copy()
    scans.drop(columns=["minute"], inplace=True)

    # 2. Orphan scans — shipment_id not in fact_shipments
    orphan_mask = ~scans["shipment_id"].isin(valid_shipment_ids)
    report["orphan_scan_events"] = int(orphan_mask.sum())
    orphans = scans[orphan_mask].copy()
    clean   = scans[~orphan_mask].copy()

    # 3. Out-of-order scan sequence (DEPARTED before ARRIVED at same hub)
    clean["scanned_at_dt"] = pd.to_datetime(clean["scanned_at"], errors="coerce")
    arrived   = clean[clean["scan_status"] == "ARRIVED_HUB"][["shipment_id", "hub_id", "scanned_at_dt"]].rename(columns={"scanned_at_dt": "arrived_at"})
    departed  = clean[clean["scan_status"] == "DEPARTED_HUB"][["shipment_id", "hub_id", "scanned_at_dt"]].rename(columns={"scanned_at_dt": "departed_at"})
    seq_check = arrived.merge(departed, on=["shipment_id", "hub_id"], how="inner")
    bad_seq   = seq_check[seq_check["departed_at"] < seq_check["arrived_at"]]["shipment_id"].unique()
    report["scan_sequence_violations"] = len(bad_seq)

    clean.drop(columns=["scanned_at_dt"], inplace=True)
    report["clean_scan_events"]  = len(clean)
    report["orphan_scan_events"] = int(orphan_mask.sum())

    return clean, orphans, bad_seq.tolist(), report


# ── Schema + load ─────────────────────────────────────────────────────────────

def create_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS dim_hubs (
            hub_id             TEXT PRIMARY KEY,
            hub_name           TEXT,
            hub_type           TEXT,
            city               TEXT,
            state              TEXT,
            zone               TEXT,
            hub_capacity_daily INTEGER,
            is_bottleneck      INTEGER
        );
        CREATE TABLE IF NOT EXISTS dim_routes (
            route_id               TEXT PRIMARY KEY,
            origin_hub_id          TEXT,
            destination_hub_id     TEXT,
            route_distance_km      REAL,
            standard_transit_hours REAL,
            transport_mode         TEXT
        );
        CREATE TABLE IF NOT EXISTS dim_agents (
            agent_id         TEXT PRIMARY KEY,
            agent_name       TEXT,
            hub_id           TEXT,
            vehicle_type     TEXT,
            performance_tier TEXT
        );
        CREATE TABLE IF NOT EXISTS fact_shipments (
            shipment_id           TEXT PRIMARY KEY,
            order_id              TEXT,
            origin_hub_id         TEXT,
            destination_hub_id    TEXT,
            route_id              TEXT,
            agent_id              TEXT,
            customer_pincode      TEXT,
            product_category      TEXT,
            weight_kg             REAL,
            shipment_date         TEXT,
            promised_delivery_date TEXT,
            actual_delivery_date  TEXT,
            delivery_status       TEXT,
            attempt_count         INTEGER,
            failure_reason        TEXT,
            is_cod                INTEGER,
            cod_amount            REAL,
            dq_flag               TEXT,
            loaded_at             TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS fact_scan_events (
            scan_id     TEXT PRIMARY KEY,
            shipment_id TEXT,
            hub_id      TEXT,
            scan_status TEXT,
            scanned_at  TEXT,
            scanned_by  TEXT,
            loaded_at   TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS orphan_scan_events (
            scan_id     TEXT PRIMARY KEY,
            shipment_id TEXT,
            hub_id      TEXT,
            scan_status TEXT,
            scanned_at  TEXT,
            scanned_by  TEXT
        );
    """)
    conn.commit()


def upsert_df(conn, df, table, cols):
    subset = df[[c for c in cols if c in df.columns]].copy()
    placeholders = ", ".join(["?"] * len(subset.columns))
    col_list     = ", ".join(subset.columns)
    sql = f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})"
    conn.executemany(sql, subset.itertuples(index=False, name=None))
    conn.commit()


def main():
    print("[ingest_validate] Loading raw data...")
    ships, scans, hubs, routes, agents = load_raw()
    print(f"  shipments  : {len(ships):,}")
    print(f"  scan_events: {len(scans):,}")

    print("[ingest_validate] Running shipment DQ checks...")
    clean_ships, quarantined_ships, ship_report = check_shipments(ships, hubs, agents, scans)

    print("[ingest_validate] Running scan event DQ checks...")
    valid_ids = set(clean_ships["shipment_id"])
    clean_scans, orphan_scans, bad_seq_ids, scan_report = check_scans(scans, valid_ids)

    # Annotate shipments that had scan sequence violations
    seq_mask = clean_ships["shipment_id"].isin(bad_seq_ids)
    clean_ships.loc[seq_mask, "dq_flag"] = clean_ships.loc[seq_mask, "dq_flag"] + "DQ_SCAN_SEQUENCE_VIOLATION;"

    # Save staging files
    os.makedirs("data/staging", exist_ok=True)
    quarantined_ships.to_csv("data/staging/quarantined_shipments.csv", index=False)
    orphan_scans.to_csv("data/staging/orphan_scan_events.csv", index=False)

    dq_report = {**ship_report, **scan_report}
    with open("data/staging/dq_report.json", "w") as f:
        json.dump(dq_report, f, indent=2)

    print(f"  Clean shipments   : {ship_report['clean_shipments']:,}")
    print(f"  Quarantined       : {ship_report['quarantined_shipments']:,}")
    print(f"  Pass rate         : {ship_report['pass_rate_pct']}%")
    print(f"  Delivery dates recovered from scans: {ship_report['null_delivery_date_recovered']:,}")
    print(f"  Scan sequence violations: {scan_report['scan_sequence_violations']:,}")
    print(f"  Orphan scan events      : {scan_report['orphan_scan_events']:,}")

    if ship_report["circuit_breaker"]:
        print(f"\n[CIRCUIT BREAKER] Pass rate {ship_report['pass_rate_pct']}% < {PASS_THRESHOLD*100}% threshold. Pipeline halted.")
        sys.exit(1)

    print(f"[ingest_validate] Loading into {DB_PATH}...")
    conn = sqlite3.connect(DB_PATH)
    create_schema(conn)

    upsert_df(conn, hubs,   "dim_hubs",   ["hub_id","hub_name","hub_type","city","state","zone","hub_capacity_daily","is_bottleneck"])
    upsert_df(conn, routes, "dim_routes", ["route_id","origin_hub_id","destination_hub_id","route_distance_km","standard_transit_hours","transport_mode"])
    upsert_df(conn, agents, "dim_agents", ["agent_id","agent_name","hub_id","vehicle_type","performance_tier"])

    ship_cols = ["shipment_id","order_id","origin_hub_id","destination_hub_id","route_id",
                 "agent_id","customer_pincode","product_category","weight_kg",
                 "shipment_date","promised_delivery_date","actual_delivery_date",
                 "delivery_status","attempt_count","failure_reason","is_cod","cod_amount","dq_flag"]
    clean_ships["shipment_date"]           = clean_ships["shipment_date"].dt.strftime("%Y-%m-%d")
    clean_ships["promised_delivery_date"]  = clean_ships["promised_delivery_date"].dt.strftime("%Y-%m-%d")
    clean_ships["actual_delivery_date"]    = clean_ships["actual_delivery_date"].apply(
        lambda x: x.strftime("%Y-%m-%d") if pd.notna(x) else None
    )
    upsert_df(conn, clean_ships, "fact_shipments", ship_cols)

    scan_cols = ["scan_id","shipment_id","hub_id","scan_status","scanned_at","scanned_by"]
    upsert_df(conn, clean_scans,  "fact_scan_events",    scan_cols)
    upsert_df(conn, orphan_scans, "orphan_scan_events",  scan_cols)

    conn.close()
    print(f"[ingest_validate] Done. {DB_PATH} loaded.")


if __name__ == "__main__":
    main()
