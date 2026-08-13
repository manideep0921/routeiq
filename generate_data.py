"""
Generates synthetic last-mile delivery data with realistic delay patterns.
Delay probability is correlated with route distance, transport mode,
hub bottlenecks, and agent performance tier.

Run: python generate_data.py [--seed 42]
"""
import os
import argparse
import random
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
from faker import Faker

fake = Faker("en_IN")
ZONES = ["North", "South", "East", "West", "Central"]
STATES_BY_ZONE = {
    "North":   ["Delhi", "UP", "Haryana", "Punjab", "HP"],
    "South":   ["Karnataka", "Tamil Nadu", "Telangana", "Kerala", "AP"],
    "East":    ["West Bengal", "Odisha", "Bihar", "Jharkhand", "Assam"],
    "West":    ["Maharashtra", "Gujarat", "Rajasthan", "Goa", "MP"],
    "Central": ["MP", "Chhattisgarh", "Uttarakhand", "UP", "Rajasthan"],
}
# East zone has higher breach probability (infra reality)
ZONE_BREACH_MODIFIER = {"North": 0.0, "South": -0.05, "East": 0.10, "West": -0.02, "Central": 0.03}


def generate_hubs(n=80, seed=42):
    rng = np.random.default_rng(seed)
    hub_types = ["ORIGIN", "TRANSIT", "DELIVERY"]
    # 5 hubs are designated bottlenecks (used later in shipment generation)
    bottleneck_indices = set(rng.choice(range(n), size=5, replace=False).tolist())
    rows = []
    for i in range(1, n + 1):
        zone = rng.choice(ZONES)
        state = rng.choice(STATES_BY_ZONE[zone])
        rows.append({
            "hub_id": f"HUB{i:03d}",
            "hub_name": f"{fake.city()} Hub",
            "hub_type": rng.choice(hub_types),
            "city": fake.city(),
            "state": state,
            "zone": zone,
            "hub_capacity_daily": int(rng.integers(500, 5001)),
            "is_bottleneck": 1 if (i - 1) in bottleneck_indices else 0,
        })
    return pd.DataFrame(rows)


def generate_routes(hubs_df, n=200, seed=42):
    rng = np.random.default_rng(seed)
    hub_ids = hubs_df["hub_id"].tolist()
    transport_modes = ["SURFACE", "AIR", "EXPRESS_BIKE"]
    rows = []
    seen_pairs = set()
    attempts = 0
    while len(rows) < n and attempts < n * 10:
        attempts += 1
        o = rng.choice(hub_ids)
        d = rng.choice(hub_ids)
        if o == d or (o, d) in seen_pairs:
            continue
        seen_pairs.add((o, d))
        dist = round(float(rng.uniform(20, 800)), 1)
        if dist < 50:
            mode = "EXPRESS_BIKE"
        elif dist > 400:
            mode = rng.choice(["SURFACE", "AIR"], p=[0.7, 0.3])
        else:
            mode = rng.choice(["SURFACE", "AIR", "EXPRESS_BIKE"], p=[0.6, 0.3, 0.1])
        speed = {"SURFACE": 45, "AIR": 500, "EXPRESS_BIKE": 20}[mode]
        transit_hours = round(dist / speed + rng.uniform(1, 4), 1)
        rows.append({
            "route_id": f"RTE{len(rows)+1:03d}",
            "origin_hub_id": o,
            "destination_hub_id": d,
            "route_distance_km": dist,
            "standard_transit_hours": transit_hours,
            "transport_mode": mode,
        })
    return pd.DataFrame(rows)


def generate_agents(hubs_df, n=300, seed=42):
    rng = np.random.default_rng(seed)
    hub_ids = hubs_df["hub_id"].tolist()
    vehicle_types = ["BIKE", "TEMPO", "VAN"]
    # Assign performance tier: 10% low, 80% avg, 10% high
    tiers = rng.choice(["LOW", "AVG", "HIGH"], size=n, p=[0.10, 0.80, 0.10])
    rows = []
    for i in range(1, n + 1):
        rows.append({
            "agent_id": f"AGT{i:04d}",
            "agent_name": fake.name(),
            "hub_id": rng.choice(hub_ids),
            "vehicle_type": rng.choice(vehicle_types),
            "performance_tier": tiers[i - 1],
        })
    return pd.DataFrame(rows)


def sla_days(route_row):
    mode = route_row["transport_mode"]
    dist = route_row["route_distance_km"]
    if mode == "EXPRESS_BIKE":
        return 1
    elif mode == "AIR":
        return 2 if dist > 500 else 1
    else:
        if dist < 200:
            return 2
        elif dist < 500:
            return 3
        else:
            return 5


def breach_probability(route_row, hubs_df, agent_tier):
    mode = route_row["transport_mode"]
    dist = route_row["route_distance_km"]
    dest_hub = hubs_df[hubs_df["hub_id"] == route_row["destination_hub_id"]]
    zone = dest_hub["zone"].iloc[0] if len(dest_hub) > 0 else "North"
    is_bottleneck = dest_hub["is_bottleneck"].iloc[0] if len(dest_hub) > 0 else 0

    base = {"SURFACE": 0.20, "AIR": 0.08, "EXPRESS_BIKE": 0.12}[mode]
    if dist > 400 and mode == "SURFACE":
        base += 0.15
    if is_bottleneck:
        base += 0.15
    base += ZONE_BREACH_MODIFIER.get(zone, 0)
    tier_modifier = {"LOW": 0.15, "AVG": 0.0, "HIGH": -0.10}[agent_tier]
    base += tier_modifier
    return min(max(base, 0.02), 0.85)


def generate_shipments_and_scans(hubs_df, routes_df, agents_df, n=30000, seed=42):
    rng = np.random.default_rng(seed)
    random.seed(seed)

    route_list = routes_df.to_dict("records")
    agents_list = agents_df.to_dict("records")
    hubs_idx = hubs_df.set_index("hub_id").to_dict("index")
    categories = ["Electronics", "Apparel", "FMCG", "Books", "Fragile"]
    failure_reasons = ["NOT_HOME", "WRONG_ADDRESS", "REFUSED", "DAMAGED"]
    start = datetime(2024, 1, 1)
    end = datetime(2024, 12, 31)
    date_range_days = (end - start).days

    shipments = []
    scan_events = []
    scan_counter = 1

    # Give each agent a concentrated window of dates so consecutive-failure
    # patterns are detectable (realistic: agents work specific areas daily)
    agent_date_offset = {a["agent_id"]: int(rng.integers(0, date_range_days - 60))
                         for a in agents_list}

    for i in range(1, n + 1):
        route = route_list[int(rng.integers(0, len(route_list)))]
        agent = agents_list[int(rng.integers(0, len(agents_list)))]
        # 60% of shipments fall within the agent's 60-day active window (clustering)
        if rng.random() < 0.60:
            offset = agent_date_offset[agent["agent_id"]]
            ship_date = start + timedelta(days=offset + int(rng.integers(0, 60)))
        else:
            ship_date = start + timedelta(days=int(rng.integers(0, date_range_days)))
        sla = sla_days(route)
        promised_date = ship_date + timedelta(days=sla)
        is_cod = rng.random() < 0.35
        cod_amount = round(float(rng.uniform(100, 5000)), 2) if is_cod else None
        weight = round(float(rng.uniform(0.1, 20)), 2)

        breach_prob = breach_probability(route, hubs_df, agent["performance_tier"])
        if is_cod:
            breach_prob = min(breach_prob + 0.05, 0.85)

        will_breach = rng.random() < breach_prob
        delay_days = int(rng.integers(1, 6)) if will_breach else 0

        rand = rng.random()
        if rand < 0.07:
            status = "RTO"
            actual_date = None
            attempt_count = int(rng.integers(1, 4))
            failure_reason = rng.choice(failure_reasons)
        elif rand < 0.12:
            status = "FAILED_DELIVERY"
            actual_date = None
            attempt_count = int(rng.integers(1, 3))
            failure_reason = rng.choice(failure_reasons)
        elif rand < 0.15:
            status = "IN_TRANSIT"
            actual_date = None
            attempt_count = 0
            failure_reason = None
        else:
            status = "DELIVERED"
            actual_date = ship_date + timedelta(days=sla + delay_days)
            attempt_count = 1
            failure_reason = None

        shipments.append({
            "shipment_id": f"SHP{i:08d}",
            "order_id": f"ORD{rng.integers(1, 20001):07d}",
            "origin_hub_id": route["origin_hub_id"],
            "destination_hub_id": route["destination_hub_id"],
            "route_id": route["route_id"],
            "agent_id": agent["agent_id"],
            "customer_pincode": f"{rng.integers(100000, 999999)}",
            "product_category": rng.choice(categories),
            "weight_kg": weight,
            "shipment_date": ship_date.strftime("%Y-%m-%d"),
            "promised_delivery_date": promised_date.strftime("%Y-%m-%d"),
            "actual_delivery_date": actual_date.strftime("%Y-%m-%d") if actual_date else None,
            "delivery_status": status,
            "attempt_count": attempt_count,
            "failure_reason": failure_reason,
            "is_cod": int(is_cod),
            "cod_amount": cod_amount,
        })

        # Generate scan events for this shipment
        if status in ("DELIVERED", "RTO", "FAILED_DELIVERY"):
            t = ship_date + timedelta(hours=float(rng.uniform(1, 6)))
            for scan_status in ["PICKED_UP", "ARRIVED_HUB", "DEPARTED_HUB", "OUT_FOR_DELIVERY"]:
                scan_events.append({
                    "scan_id": f"SCN{scan_counter:09d}",
                    "shipment_id": f"SHP{i:08d}",
                    "hub_id": route["origin_hub_id"],
                    "scan_status": scan_status,
                    "scanned_at": t.strftime("%Y-%m-%d %H:%M:%S"),
                    "scanned_by": agent["agent_id"] if scan_status == "OUT_FOR_DELIVERY" else None,
                })
                scan_counter += 1
                t += timedelta(hours=float(rng.uniform(1, 14)))

            if status == "DELIVERED":
                scan_events.append({
                    "scan_id": f"SCN{scan_counter:09d}",
                    "shipment_id": f"SHP{i:08d}",
                    "hub_id": route["destination_hub_id"],
                    "scan_status": "DELIVERED",
                    "scanned_at": t.strftime("%Y-%m-%d %H:%M:%S"),
                    "scanned_by": agent["agent_id"],
                })
                scan_counter += 1
            elif status in ("FAILED_DELIVERY", "RTO"):
                scan_events.append({
                    "scan_id": f"SCN{scan_counter:09d}",
                    "shipment_id": f"SHP{i:08d}",
                    "hub_id": route["destination_hub_id"],
                    "scan_status": "DELIVERY_FAILED",
                    "scanned_at": t.strftime("%Y-%m-%d %H:%M:%S"),
                    "scanned_by": agent["agent_id"],
                })
                scan_counter += 1

    shipments_df = pd.DataFrame(shipments)
    scans_df = pd.DataFrame(scan_events)

    # --- Inject dirt ---

    # 1. Out-of-order scan timestamps (DEPARTED before ARRIVED) ~3% of shipments
    bad_seq_ids = shipments_df.sample(frac=0.03, random_state=seed)["shipment_id"].tolist()
    mask = scans_df["shipment_id"].isin(bad_seq_ids) & (scans_df["scan_status"] == "DEPARTED_HUB")
    scans_df.loc[mask, "scanned_at"] = scans_df.loc[mask, "scanned_at"].apply(
        lambda t: (datetime.strptime(t, "%Y-%m-%d %H:%M:%S") - timedelta(hours=random.randint(2, 8))).strftime("%Y-%m-%d %H:%M:%S")
    )

    # 2. Missing delivery scan for ~8% of DELIVERED shipments
    delivered_ids = shipments_df[shipments_df["delivery_status"] == "DELIVERED"]["shipment_id"].tolist()
    drop_ids = random.sample(delivered_ids, int(len(delivered_ids) * 0.08))
    scans_df = scans_df[~(scans_df["shipment_id"].isin(drop_ids) & (scans_df["scan_status"] == "DELIVERED"))]

    # 3. Phantom (orphan) scan events ~4%
    n_orphans = int(len(scans_df) * 0.04)
    orphan_rows = scans_df.sample(n=n_orphans, random_state=seed).copy()
    orphan_rows["shipment_id"] = [f"SHP_GHOST{j:06d}" for j in range(n_orphans)]
    scans_df = pd.concat([scans_df, orphan_rows], ignore_index=True).sample(frac=1, random_state=seed).reset_index(drop=True)

    # 4. Duplicate scan events ~2%
    dupes = scans_df.sample(frac=0.02, random_state=seed)
    scans_df = pd.concat([scans_df, dupes], ignore_index=True)

    # 5. Null actual_delivery_date on ~5% of DELIVERED rows
    delivered_mask = shipments_df["delivery_status"] == "DELIVERED"
    null_date_idx = shipments_df[delivered_mask].sample(frac=0.05, random_state=seed).index
    shipments_df.loc[null_date_idx, "actual_delivery_date"] = None

    # 6. Negative transit: actual_delivery_date < shipment_date on ~1%
    delivered_valid = shipments_df[delivered_mask & shipments_df["actual_delivery_date"].notna()]
    neg_idx = delivered_valid.sample(frac=0.01, random_state=seed).index
    shipments_df.loc[neg_idx, "actual_delivery_date"] = shipments_df.loc[neg_idx, "shipment_date"].apply(
        lambda d: (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=random.randint(1, 3))).strftime("%Y-%m-%d")
    )

    return shipments_df, scans_df


def main():
    parser = argparse.ArgumentParser(description="Generate RouteIQ synthetic logistics data")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    print(f"Generating logistics data with seed={args.seed}...")
    hubs = generate_hubs(seed=args.seed)
    routes = generate_routes(hubs, seed=args.seed)
    agents = generate_agents(hubs, seed=args.seed)
    shipments, scans = generate_shipments_and_scans(hubs, routes, agents, n=30000, seed=args.seed)

    os.makedirs("data/raw", exist_ok=True)
    hubs.to_csv("data/raw/hubs.csv", index=False)
    routes.to_csv("data/raw/routes.csv", index=False)
    agents.to_csv("data/raw/agents.csv", index=False)
    shipments.to_csv("data/raw/shipments.csv", index=False)
    scans.to_csv("data/raw/scan_events.csv", index=False)

    print(f"  hubs.csv        : {len(hubs):,} rows")
    print(f"  routes.csv      : {len(routes):,} rows")
    print(f"  agents.csv      : {len(agents):,} rows")
    print(f"  shipments.csv   : {len(shipments):,} rows")
    print(f"  scan_events.csv : {len(scans):,} rows (includes dirt)")
    print("Data written to data/raw/")


if __name__ == "__main__":
    main()
