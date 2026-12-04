# -*- coding: utf-8 -*-
import os
import re
import math
import numpy as np
import pandas as pd
import streamlit as st
from sklearn.cluster import KMeans
from ortools.constraint_solver import routing_enums_pb2
from ortools.constraint_solver import pywrapcp

# ============================================================================
# MODULE 3: ROUTING & DISPATCH ENGINE (TỔNG HỢP CÁC BƯỚC TỐI ƯU VẬN TẢI)
# ============================================================================

# ----------------------------------------------------------------------------
# BƯỚC 1: CHUẨN HÓA KHUNG GIỜ & PHÂN CHIA POOL ĐƠN HÀNG THEO CA
# ----------------------------------------------------------------------------
def time_str_to_minutes(t_str: str):
    if not t_str or pd.isna(t_str):
        return None
    s = str(t_str).strip().lower()
    m = re.match(r"^(\d{1,2})\s*[:h]\s*(\d{0,2})$", s)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2)) if m.group(2) else 0
        if 0 <= hh <= 24 and 0 <= mm < 60:
            return hh * 60 + mm
    return None

def parse_shift_ranges_from_prerouting(shifts_cfg: list):
    parsed = []
    for idx, sh in enumerate(shifts_cfg):
        name = str(sh.get("name", f"Ca {idx+1}")).strip()
        s_abs = time_str_to_minutes(sh.get("start"))
        e_abs = time_str_to_minutes(sh.get("end"))
        if s_abs is not None and e_abs is not None and e_abs > s_abs:
            parsed.append({"name": name, "s_abs": s_abs, "e_abs": e_abs})

    if not parsed:
        parsed = [
            {"name": "Ca Sáng", "s_abs": 480, "e_abs": 720},
            {"name": "Ca Chiều", "s_abs": 780, "e_abs": 1050}
        ]

    parsed.sort(key=lambda x: x["s_abs"])
    t0 = parsed[0]["s_abs"]

    shift_ranges = []
    for item in parsed:
        shift_ranges.append({
            "name": item["name"],
            "start_min": item["s_abs"] - t0,
            "end_min": item["e_abs"] - t0,
            "raw_window": f"{item['s_abs']//60:02d}:{item['s_abs']%60:02d} - {item['e_abs']//60:02d}:{item['e_abs']%60:02d}"
        })
    return t0, shift_ranges

def parse_order_time_window(shift_val: str, t0: int, shift_ranges: list) -> dict:
    if pd.isna(shift_val) or str(shift_val).strip() == "":
        return {"is_hard": False, "start_min": None, "end_min": None, "assigned_shift": None}

    raw = str(shift_val).strip()
    low = raw.lower()

    if any(kw in low for kw in ["flex", "linh hoạt", "cả ngày", "tự do", "any"]):
        return {"is_hard": False, "start_min": None, "end_min": None, "assigned_shift": None}

    time_pair = re.findall(r"(\d{1,2}\s*[:h]\s*\d{0,2})", low)
    if len(time_pair) >= 2:
        s_abs = time_str_to_minutes(time_pair[0])
        e_abs = time_str_to_minutes(time_pair[1])
        if s_abs is not None and e_abs is not None and e_abs > s_abs:
            s_rel, e_rel = s_abs - t0, e_abs - t0
            best_shift, best_overlap = None, -1
            for sr in shift_ranges:
                overlap = max(0, min(e_rel, sr["end_min"]) - max(s_rel, sr["start_min"]))
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_shift = sr["name"]
            if best_overlap == 0:
                mid = (s_rel + e_rel) / 2.0
                best_shift = min(shift_ranges, key=lambda sr: abs(mid - (sr["start_min"] + sr["end_min"]) / 2.0))["name"]
            return {"is_hard": True, "start_min": s_rel, "end_min": e_rel, "assigned_shift": best_shift}

    for sr in shift_ranges:
        if sr["name"].lower() in low or low in sr["name"].lower():
            return {
                "is_hard": True,
                "start_min": sr["start_min"],
                "end_min": sr["end_min"],
                "assigned_shift": sr["name"]
            }

    return {"is_hard": False, "start_min": None, "end_min": None, "assigned_shift": None}

def step1_allocate_orders_to_shifts(df_orders: pd.DataFrame, t0: int, shift_ranges: list) -> dict:
    df = df_orders.copy()
    df["TOTAL_WEIGHT_KG"] = pd.to_numeric(df["TOTAL_WEIGHT_KG"], errors="coerce").fillna(0.0)
    df["TOTAL_VOLUME_M3"] = pd.to_numeric(df["TOTAL_VOLUME_M3"], errors="coerce").fillna(0.0)
    df["QUANTITY"]        = pd.to_numeric(df["QUANTITY"], errors="coerce").fillna(1)

    parsed_info = df["SHIFT"].apply(lambda x: parse_order_time_window(x, t0, shift_ranges))
    df["IS_HARD_TW"]   = [p["is_hard"] for p in parsed_info]
    df["TW_START_MIN"] = [p["start_min"] for p in parsed_info]
    df["TW_END_MIN"]   = [p["end_min"] for p in parsed_info]
    df["TARGET_SHIFT"] = [p["assigned_shift"] for p in parsed_info]
    df["ORDER_SOURCE"] = df["IS_HARD_TW"].map({True: "Đơn Cứng (Hard TW)", False: "Đơn Flexible (Bù tải)"})

    hard_df = df[df["IS_HARD_TW"]].copy()
    flex_df = df[~df["IS_HARD_TW"]].copy()

    shift_names = [sr["name"] for sr in shift_ranges[:2]]
    if len(shift_names) == 1:
        shift_names.append("Ca Chiều")

    s1_name, s2_name = shift_names[0], shift_names[1]
    s1_range = next((sr for sr in shift_ranges if sr["name"] == s1_name), {"start_min": 0, "end_min": 240})
    s2_range = next((sr for sr in shift_ranges if sr["name"] == s2_name), {"start_min": 300, "end_min": 570})

    hard_s1 = hard_df[hard_df["TARGET_SHIFT"] == s1_name]
    hard_s2 = hard_df[hard_df["TARGET_SHIFT"] == s2_name]
    total_hard = len(hard_s1) + len(hard_s2)

    pct_hard_s1 = (len(hard_s1) / total_hard) if total_hard > 0 else 0.5
    pct_hard_s2 = (len(hard_s2) / total_hard) if total_hard > 0 else 0.5

    pct_flex_s1 = pct_hard_s2
    pct_flex_s2 = pct_hard_s1

    total_flex = len(flex_df)
    n_flex_s1 = int(round(total_flex * pct_flex_s1))

    flex_sorted = flex_df.sort_values(by=["TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3"], ascending=False).reset_index(drop=True)
    flex_s1 = flex_sorted.iloc[:n_flex_s1].copy()
    flex_s2 = flex_sorted.iloc[n_flex_s1:].copy()

    flex_s1["TARGET_SHIFT"] = s1_name
    flex_s1["TW_START_MIN"] = s1_range["start_min"]
    flex_s1["TW_END_MIN"]   = s1_range["end_min"]

    flex_s2["TARGET_SHIFT"] = s2_name
    flex_s2["TW_START_MIN"] = s2_range["start_min"]
    flex_s2["TW_END_MIN"]   = s2_range["end_min"]

    pool_s1 = pd.concat([hard_s1, flex_s1], ignore_index=True)
    pool_s2 = pd.concat([hard_s2, flex_s2], ignore_index=True)

    summary_stats = [
        {
            "Ca Làm Việc": s1_name,
            "Range Phút (Mốc T0=0)": f"({s1_range['start_min']}, {s1_range['end_min']})",
            "Đơn Cứng": len(hard_s1),
            "% Đơn Cứng": round(pct_hard_s1 * 100, 1),
            "Đơn Flexible Bù": len(flex_s1),
            "% Flexible Nhận": round(pct_flex_s1 * 100, 1),
            "Tổng Số Đơn": len(pool_s1),
            "Tổng Trọng Tải (kg)": round(pool_s1["TOTAL_WEIGHT_KG"].sum(), 2),
            "Tổng Thể Tích (m³)": round(pool_s1["TOTAL_VOLUME_M3"].sum(), 3),
        },
        {
            "Ca Làm Việc": s2_name,
            "Range Phút (Mốc T0=0)": f"({s2_range['start_min']}, {s2_range['end_min']})",
            "Đơn Cứng": len(hard_s2),
            "% Đơn Cứng": round(pct_hard_s2 * 100, 1),
            "Đơn Flexible Bù": len(flex_s2),
            "% Flexible Nhận": round(pct_flex_s2 * 100, 1),
            "Tổng Số Đơn": len(pool_s2),
            "Tổng Trọng Tải (kg)": round(pool_s2["TOTAL_WEIGHT_KG"].sum(), 2),
            "Tổng Thể Tích (m³)": round(pool_s2["TOTAL_VOLUME_M3"].sum(), 3),
        }
    ]

    return {
        "t0_abs_min": t0,
        "shift_ranges": shift_ranges,
        "hard_pool": hard_df,
        "flex_pool": flex_df,
        "pool_shift_1": pool_s1,
        "pool_shift_2": pool_s2,
        "shift_1_name": s1_name,
        "shift_2_name": s2_name,
        "summary_df": pd.DataFrame(summary_stats)
    }

def render_step1_shift_allocation(df_orders: pd.DataFrame, pre_routing_cfg: dict):
    st.subheader("1️⃣ Bước 1: Phân Chia & Cân Bằng Pool Đơn Hàng Theo Ca")

    t0, shift_ranges = parse_shift_ranges_from_prerouting(pre_routing_cfg["shifts"])
    ref_df = pd.DataFrame([
        {
            "Tên Ca": sr["name"],
            "Khung Giờ Thực Tế": sr["raw_window"],
            "Range Quy Đổi (Phút)": f"({sr['start_min']}, {sr['end_min']})",
            "Thời Lượng (Phút)": sr["end_min"] - sr["start_min"]
        }
        for sr in shift_ranges
    ])
    st.markdown("**⏱️ Hệ quy chiếu thời gian ca làm việc (Mốc T0 = 0):**")
    st.dataframe(ref_df, use_container_width=True, hide_index=True)

    result = step1_allocate_orders_to_shifts(df_orders, t0, shift_ranges)
    st.session_state["m3_shift_pools"] = result

    st.markdown("**📊 Bảng tổng hợp phân bổ & tải trọng theo ca:**")
    st.dataframe(result["summary_df"], use_container_width=True, hide_index=True)

    s1_name, s2_name = result["shift_1_name"], result["shift_2_name"]
    p1, p2 = result["pool_shift_1"], result["pool_shift_2"]

    c1, c2 = st.columns(2)
    with c1:
        st.info(
            f"**{s1_name}**: **{len(p1)} đơn** "
            f"(Cứng: {len(p1[p1['IS_HARD_TW']])} | Flexible: {len(p1[~p1['IS_HARD_TW']])}) — "
            f"Tải: **{p1['TOTAL_WEIGHT_KG'].sum():,.1f} kg** | **{p1['TOTAL_VOLUME_M3'].sum():,.2f} m³**"
        )
    with c2:
        st.info(
            f"**{s2_name}**: **{len(p2)} đơn** "
            f"(Cứng: {len(p2[p2['IS_HARD_TW']])} | Flexible: {len(p2[~p2['IS_HARD_TW']])}) — "
            f"Tải: **{p2['TOTAL_WEIGHT_KG'].sum():,.1f} kg** | **{p2['TOTAL_VOLUME_M3'].sum():,.2f} m³**"
        )

    tab_s1, tab_s2 = st.tabs([f"🌅 Pool {s1_name} ({len(p1)} đơn)", f"🌤️ Pool {s2_name} ({len(p2)} đơn)"])
    show_cols = [
        "ORDER_ID", "CUSTOMER_NAME", "LOCATION", "SHIFT", "ORDER_SOURCE",
        "TW_START_MIN", "TW_END_MIN", "QUANTITY", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "LAT", "LNG"
    ]
    with tab_s1:
        st.dataframe(p1[show_cols], use_container_width=True, hide_index=True)
    with tab_s2:
        st.dataframe(p2[show_cols], use_container_width=True, hide_index=True)

    out_dir = "output_routing"
    os.makedirs(out_dir, exist_ok=True)
    xlsx_path = os.path.join(out_dir, "STEP1_POOLS_BY_SHIFT.xlsx")
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        result["summary_df"].to_excel(writer, sheet_name="TONG_HOP_CA", index=False)
        p1.to_excel(writer, sheet_name="POOL_CA_1", index=False)
        p2.to_excel(writer, sheet_name="POOL_CA_2", index=False)

    with open(xlsx_path, "rb") as f:
        st.download_button(
            label="⬇️ Tải Output Bước 1 (STEP1_POOLS_BY_SHIFT.xlsx)",
            data=f,
            file_name="STEP1_POOLS_BY_SHIFT.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="dl_step1_pools"
        )


# ----------------------------------------------------------------------------
# BƯỚC 2: GIẢI BÀI TOÁN ĐỊNH TUYẾN CA SÁNG BẰNG OR-TOOLS (K-MEANS + CW + 2-OPT)
# ----------------------------------------------------------------------------
def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    if any(pd.isna(v) for v in [lat1, lon1, lat2, lon2]):
        return 5.0
    R = 6371.0
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dlambda = math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(R * c * 1.25, 3)

def assign_kmeans_allowed_vehicles(df_orders: pd.DataFrame, df_fleet: pd.DataFrame, depot_lat: float, depot_lng: float) -> pd.DataFrame:
    df = df_orders.copy().reset_index(drop=True)
    n_orders = len(df)
    num_vehicles = len(df_fleet)

    if n_orders == 0:
        df["CLUSTER_ID"] = []
        df["ALLOWED_VEHICLE_INDICES"] = []
        df["ALLOWED_VEHICLE_IDS"] = []
        return df

    k_clusters = max(1, min(num_vehicles, n_orders))

    coords = np.column_stack([
        pd.to_numeric(df["LAT"], errors="coerce").fillna(depot_lat),
        pd.to_numeric(df["LNG"], errors="coerce").fillna(depot_lng)
    ])

    if k_clusters > 1:
        kmeans = KMeans(n_clusters=k_clusters, random_state=42, n_init=10)
        df["CLUSTER_ID"] = kmeans.fit_predict(coords)
    else:
        df["CLUSTER_ID"] = 0

    cluster_stats = {}
    for cid, grp in df.groupby("CLUSTER_ID"):
        tot_w = grp["TOTAL_WEIGHT_KG"].sum()
        tot_v = grp["TOTAL_VOLUME_M3"].sum()
        max_dist_depot = max(haversine_km(depot_lat, depot_lng, r["LAT"], r["LNG"]) * 2.0 for _, r in grp.iterrows())
        cluster_stats[cid] = {"weight": tot_w, "volume": tot_v, "round_trip_km": max_dist_depot}

    fleet_indexed = df_fleet.copy().reset_index(drop=True)
    fleet_indexed["VEH_IDX"] = [int(i) for i in range(len(fleet_indexed))]

    allowed_indices_list = []
    allowed_ids_list = []

    for _, row in df.iterrows():
        cid = row["CLUSTER_ID"]
        ord_w = float(row["TOTAL_WEIGHT_KG"])
        ord_v = float(row["TOTAL_VOLUME_M3"])
        ord_round_km = haversine_km(depot_lat, depot_lng, row["LAT"], row["LNG"]) * 2.0
        c_stat = cluster_stats[cid]

        valid_vehs = fleet_indexed[
            (fleet_indexed["MAX_WEIGHT_KG"] >= ord_w) &
            (fleet_indexed["MAX_VOLUME_M3"] >= ord_v) &
            (fleet_indexed["MAX_DISTANCE"] >= ord_round_km)
        ]

        if not valid_vehs.empty:
            cluster_fit = valid_vehs[
                (valid_vehs["MAX_WEIGHT_KG"] >= min(c_stat["weight"], valid_vehs["MAX_WEIGHT_KG"].max()))
            ]
            chosen_vehs = cluster_fit if not cluster_fit.empty else valid_vehs
        else:
            chosen_vehs = fleet_indexed

        # Ép kiểu int thuần Python để tương thích 100% với SWIG C++ của OR-Tools
        v_idxs = [int(x) for x in chosen_vehs["VEH_IDX"].tolist()]
        v_ids = [str(x) for x in chosen_vehs["ID_VEHICLE"].tolist()]
        allowed_indices_list.append(v_idxs)
        allowed_ids_list.append(", ".join(v_ids))

    df["ALLOWED_VEHICLE_INDICES"] = allowed_indices_list
    df["ALLOWED_VEHICLE_IDS"] = allowed_ids_list
    return df

def solve_morning_vrp_ortools(
    df_morning_orders: pd.DataFrame,
    df_fleet: pd.DataFrame,
    df_warehouse: pd.DataFrame,
    pre_routing_cfg: dict,
    service_time_min: int = 10,
    penalty_cost: int = 10_000_000
) -> dict:
    depot = df_warehouse.iloc[0]
    depot_lat = float(depot["LAT"]) if pd.notna(depot.get("LAT")) else 21.0285
    depot_lng = float(depot["LNG"]) if pd.notna(depot.get("LNG")) else 105.8542
    depot_name = str(depot.get("NAME", "Kho Tổng"))

    fleet = df_fleet.copy().reset_index(drop=True)
    fleet["MAX_WEIGHT_KG"] = pd.to_numeric(fleet["MAX_WEIGHT_KG"], errors="coerce").fillna(1000.0)
    fleet["MAX_VOLUME_M3"] = pd.to_numeric(fleet["MAX_VOLUME_M3"], errors="coerce").fillna(10.0)
    fleet["MAX_DISTANCE"]  = pd.to_numeric(fleet["MAX_DISTANCE"], errors="coerce").fillna(150.0)
    fleet["FIXED_COST"]    = pd.to_numeric(fleet["FIXED_COST"], errors="coerce").fillna(300000.0)
    fleet["VARIABLE_COST"] = pd.to_numeric(fleet["VARIABLE_COST"], errors="coerce").fillna(5000.0)

    orders_clustered = assign_kmeans_allowed_vehicles(df_morning_orders, fleet, depot_lat, depot_lng)
    num_orders = int(len(orders_clustered))
    num_vehicles = int(len(fleet))
    num_nodes = int(num_orders + 1)

    node_lats = [depot_lat] + pd.to_numeric(orders_clustered["LAT"], errors="coerce").fillna(depot_lat).tolist()
    node_lngs = [depot_lng] + pd.to_numeric(orders_clustered["LNG"], errors="coerce").fillna(depot_lng).tolist()

    dist_matrix_m = [[0] * num_nodes for _ in range(num_nodes)]
    for i in range(num_nodes):
        for j in range(num_nodes):
            if i != j:
                km = haversine_km(node_lats[i], node_lngs[i], node_lats[j], node_lngs[j])
                dist_matrix_m[i][j] = int(round(km * 1000))

    speed_matrix = pre_routing_cfg.get("fleet_speed_matrix", [])
    speed_lookup = {str(r["ID_VEHICLE"]): float(r.get("SPD_CORE", 30.0)) for r in speed_matrix}

    traffic_matrix = pre_routing_cfg.get("traffic_matrix", [])
    avg_traffic_factor = 1.2
    if traffic_matrix:
        t2_ca1_vals = [float(r.get("T2_CA1", 1.2)) for r in traffic_matrix if r.get("T2_CA1") is not None]
        if t2_ca1_vals:
            avg_traffic_factor = float(np.mean(t2_ca1_vals))

    manager = pywrapcp.RoutingIndexManager(num_nodes, num_vehicles, 0)
    routing = pywrapcp.RoutingModel(manager)

    def distance_callback(from_index, to_index):
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        return int(dist_matrix_m[from_node][to_node])

    dist_cb_idx = routing.RegisterTransitCallback(distance_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(dist_cb_idx)

    for v_idx in range(num_vehicles):
        routing.SetFixedCostOfVehicle(int(fleet.loc[v_idx, "FIXED_COST"]), int(v_idx))

    max_dist_caps_m = [int(round(float(d) * 1000)) for d in fleet["MAX_DISTANCE"]]
    routing.AddDimensionWithVehicleCapacity(
        dist_cb_idx,
        0,
        max_dist_caps_m,
        True,
        "Distance"
    )

    weights_g = [0] + [int(round(float(w) * 100)) for w in orders_clustered["TOTAL_WEIGHT_KG"]]
    volumes_cm3 = [0] + [int(round(float(v) * 10000)) for v in orders_clustered["TOTAL_VOLUME_M3"]]

    def weight_callback(from_index):
        return int(weights_g[manager.IndexToNode(from_index)])

    def volume_callback(from_index):
        return int(volumes_cm3[manager.IndexToNode(from_index)])

    weight_cb_idx = routing.RegisterUnaryTransitCallback(weight_callback)
    volume_cb_idx = routing.RegisterUnaryTransitCallback(volume_callback)

    cap_weights_g = [int(round(float(w) * 100)) for w in fleet["MAX_WEIGHT_KG"]]
    cap_volumes_cm3 = [int(round(float(v) * 10000)) for v in fleet["MAX_VOLUME_M3"]]

    routing.AddDimensionWithVehicleCapacity(weight_cb_idx, 0, cap_weights_g, True, "WeightCapacity")
    routing.AddDimensionWithVehicleCapacity(volume_cb_idx, 0, cap_volumes_cm3, True, "VolumeCapacity")

    # Gán quyền xe được phép phục vụ & phí phạt bỏ đơn (ép kiểu int thuần Python)
    for order_idx in range(num_orders):
        node_idx = int(order_idx + 1)
        routing_idx = int(manager.NodeToIndex(node_idx))
        raw_allowed = orders_clustered.loc[order_idx, "ALLOWED_VEHICLE_INDICES"]
        allowed_vehs = [int(v) for v in raw_allowed] if raw_allowed else [int(i) for i in range(num_vehicles)]
        routing.SetAllowedVehiclesForIndex(allowed_vehs, routing_idx)
        routing.AddDisjunction([routing_idx], int(penalty_cost))

    s1_end_min = int(orders_clustered["TW_END_MIN"].max()) if num_orders > 0 else 240
    horizon_min = int(max(s1_end_min + 120, 480))
    max_slack_min = 60

    vehicle_time_cbs = []
    for v_idx in range(num_vehicles):
        vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
        base_spd_kmh = speed_lookup.get(vid, 30.0)
        eff_spd_kmh = max(10.0, base_spd_kmh / avg_traffic_factor)

        def make_time_cb(spd):
            def time_cb(from_index, to_index):
                from_node = manager.IndexToNode(from_index)
                to_node = manager.IndexToNode(to_index)
                dist_km = dist_matrix_m[from_node][to_node] / 1000.0
                travel_min = int(math.ceil((dist_km / spd) * 60.0))
                svc_min = int(service_time_min) if from_node != 0 else 0
                return int(travel_min + svc_min)
            return time_cb

        cb_i = routing.RegisterTransitCallback(make_time_cb(eff_spd_kmh))
        vehicle_time_cbs.append(cb_i)

    routing.AddDimensionWithVehicleTransits(
        vehicle_time_cbs,
        int(max_slack_min),
        int(horizon_min),
        False,
        "Time"
    )
    time_dimension = routing.GetDimensionOrDie("Time")

    for order_idx in range(num_orders):
        node_idx = int(order_idx + 1)
        routing_idx = int(manager.NodeToIndex(node_idx))
        tw_start = int(orders_clustered.loc[order_idx, "TW_START_MIN"])
        tw_end = int(orders_clustered.loc[order_idx, "TW_END_MIN"])
        time_dimension.CumulVar(routing_idx).SetRange(int(max(0, tw_start)), int(max(tw_start + 15, tw_end)))

    for v_idx in range(num_vehicles):
        time_dimension.CumulVar(routing.Start(int(v_idx))).SetRange(0, int(horizon_min))
        time_dimension.CumulVar(routing.End(int(v_idx))).SetRange(0, int(horizon_min))
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(routing.Start(int(v_idx))))
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(routing.End(int(v_idx))))

    search_parameters = pywrapcp.DefaultRoutingSearchParameters()
    search_parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.SAVINGS
    search_parameters.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    search_parameters.time_limit.FromSeconds(10)

    solution = routing.SolveWithParameters(search_parameters)

    routes_summary = []
    route_stops_detail = []
    dropped_orders = []

    if solution:
        for node_idx in range(1, num_nodes):
            routing_idx = manager.NodeToIndex(node_idx)
            if solution.Value(routing.NextVar(routing_idx)) == routing_idx:
                ord_row = orders_clustered.iloc[node_idx - 1].to_dict()
                ord_row["DROP_REASON"] = "Vượt tải trọng / Max Distance / Khung giờ Ca Sáng"
                dropped_orders.append(ord_row)

        dist_dim = routing.GetDimensionOrDie("Distance")

        for v_idx in range(num_vehicles):
            index = routing.Start(v_idx)
            if routing.IsEnd(solution.Value(routing.NextVar(index))):
                continue

            vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
            truck_name = str(fleet.loc[v_idx, "TRUCK"])
            max_w = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"])
            max_v = float(fleet.loc[v_idx, "MAX_VOLUME_M3"])
            max_d = float(fleet.loc[v_idx, "MAX_DISTANCE"])
            fix_c = float(fleet.loc[v_idx, "FIXED_COST"])
            var_c = float(fleet.loc[v_idx, "VARIABLE_COST"])

            stop_seq = 0
            total_w, total_v = 0.0, 0.0
            total_slack_min = 0
            total_delay_min = 0
            stop_ids = [depot_name]

            while not routing.IsEnd(index):
                node_idx = manager.IndexToNode(index)
                time_var = time_dimension.CumulVar(index)
                arr_min = int(solution.Min(time_var))

                next_index = solution.Value(routing.NextVar(index))
                slack_val = int(solution.Min(time_dimension.SlackVar(index))) if not routing.IsEnd(next_index) else 0
                total_slack_min += max(0, slack_val)

                if node_idx > 0:
                    stop_seq += 1
                    ord_row = orders_clustered.iloc[node_idx - 1]
                    w_i = float(ord_row["TOTAL_WEIGHT_KG"])
                    v_i = float(ord_row["TOTAL_VOLUME_M3"])
                    tw_s = int(ord_row["TW_START_MIN"])
                    tw_e = int(ord_row["TW_END_MIN"])
                    delay_min = max(0, arr_min - tw_e)
                    total_delay_min += delay_min

                    total_w += w_i
                    total_v += v_i
                    stop_ids.append(str(ord_row["ORDER_ID"]))

                    route_stops_detail.append({
                        "Mã Xe": vid,
                        "Loại Xe": truck_name,
                        "Thứ Tự Điểm": stop_seq,
                        "Mã Đơn": ord_row["ORDER_ID"],
                        "Cụm K-Means": int(ord_row["CLUSTER_ID"]),
                        "Khách Hàng": ord_row["CUSTOMER_NAME"],
                        "Địa Chỉ": ord_row["LOCATION"],
                        "Khung Giờ Yêu Cầu (Phút)": f"({tw_s}, {tw_e})",
                        "Giờ Đến Dự Kiến (Phút)": arr_min,
                        "Slack Time Chờ (Phút)": max(0, slack_val),
                        "Độ Trễ So Với TW (Phút)": delay_min,
                        "Trọng Lượng (kg)": w_i,
                        "Thể Tích (m³)": v_i
                    })

                index = next_index

            end_arr_min = int(solution.Min(time_dimension.CumulVar(index)))
            total_dist_km = round(solution.Min(dist_dim.CumulVar(index)) / 1000.0, 2)
            total_cost = round(fix_c + total_dist_km * var_c, 0)
            stop_ids.append(depot_name)

            routes_summary.append({
                "Mã Xe": vid,
                "Loại Xe": truck_name,
                "Số Điểm Giao": stop_seq,
                "Lộ Trình Chi Tiết": " -> ".join(stop_ids),
                "Quãng Đường (km)": total_dist_km,
                "Giới Hạn Max Dist (km)": max_d,
                "Tải Trọng Chở (kg)": round(total_w, 1),
                "% Lấp Đầy Tải": round((total_w / max_w) * 100, 1) if max_w > 0 else 0,
                "Thể Tích Chở (m³)": round(total_v, 3),
                "% Lấp Đầy Thể Tích": round((total_v / max_v) * 100, 1) if max_v > 0 else 0,
                "Tổng Slack Time (Phút)": total_slack_min,
                "Tổng Độ Trễ (Phút)": total_delay_min,
                "Giờ Về Kho (Phút từ T0)": end_arr_min,
                "Chi Phí Tuyến (VNĐ)": total_cost
            })

    return {
        "solved": solution is not None,
        "orders_clustered": orders_clustered,
        "routes_summary_df": pd.DataFrame(routes_summary),
        "route_stops_df": pd.DataFrame(route_stops_detail),
        "dropped_orders_df": pd.DataFrame(dropped_orders),
        "avg_traffic_factor": round(avg_traffic_factor, 2)
    }

def render_step2_morning_routing(df_fleet: pd.DataFrame, df_warehouse: pd.DataFrame, pre_routing_cfg: dict):
    st.subheader("2️⃣ Bước 2: Định Tuyến Ca Sáng (OR-Tools: K-Means + Clarke-Wright + 2-Opt)")

    if "m3_shift_pools" not in st.session_state:
        st.warning("⚠️ Vui lòng hoàn tất Bước 1 phía trên trước.")
        return

    shift_pools = st.session_state["m3_shift_pools"]
    df_morning = shift_pools["pool_shift_1"].copy()
    s1_name = shift_pools["shift_1_name"]

    c1, c2, c3 = st.columns(3)
    service_time = c1.number_input("⏱️ Thời gian bốc dỡ mỗi điểm (phút):", min_value=1, max_value=60, value=10, key="m3_svc_time")
    penalty_cost = c2.number_input("🚨 Phí phạt bỏ đơn (Ưu tiên xe nhà):", min_value=100000, max_value=100000000, value=10000000, step=1000000, key="m3_penalty")
    c3.metric(f"📦 Quy mô {s1_name}", f"{len(df_morning)} đơn | {len(df_fleet)} xe sẵn sàng")

    if st.button(f"🚀 Chạy Tối Ưu Lộ Trình {s1_name} (OR-Tools)", type="primary", key="btn_run_morning_vrp"):
        with st.spinner("Đang phân cụm K-Means, gán quyền xe và chạy Clarke-Wright + 2-Opt..."):
            vrp_res = solve_morning_vrp_ortools(
                df_morning_orders=df_morning,
                df_fleet=df_fleet,
                df_warehouse=df_warehouse,
                pre_routing_cfg=pre_routing_cfg,
                service_time_min=int(service_time),
                penalty_cost=int(penalty_cost)
            )
            st.session_state["m3_morning_vrp_result"] = vrp_res

    if "m3_morning_vrp_result" in st.session_state:
        res = st.session_state["m3_morning_vrp_result"]
        if not res["solved"]:
            st.error("❌ Bộ giải OR-Tools không tìm thấy nghiệm khả thi. Hãy kiểm tra lại tọa độ hoặc khung giờ đơn hàng.")
            return

        df_routes = res["routes_summary_df"]
        df_stops = res["route_stops_df"]
        df_dropped = res["dropped_orders_df"]

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("🚚 Số Xe Nhà Xuất Phát", f"{len(df_routes)} / {len(df_fleet)} xe")
        k2.metric("✅ Đơn Phục Vụ Thành Công", f"{len(df_stops)} / {len(df_morning)} đơn")
        k3.metric("🛣️ Tổng Quãng Đường", f"{df_routes['Quãng Đường (km)'].sum():,.1f} km" if not df_routes.empty else "0 km")
        k4.metric("💰 Tổng Chi Phí Vận Hành", f"{df_routes['Chi Phí Tuyến (VNĐ)'].sum():,.0f} đ" if not df_routes.empty else "0 đ")

        st.markdown("#### 1. Bảng Phân Cụm K-Means & Quyền Xe Được Phép Phục Vụ (`SetAllowedVehiclesForIndex`)")
        st.dataframe(
            res["orders_clustered"][["ORDER_ID", "CUSTOMER_NAME", "CLUSTER_ID", "ALLOWED_VEHICLE_IDS", "TW_START_MIN", "TW_END_MIN", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3"]],
            use_container_width=True,
            hide_index=True
        )

        st.markdown("#### 2. Tổng Hợp Lộ Trình Xe Nhà (Clarke-Wright Savings + 2-Opt)")
        if not df_routes.empty:
            st.dataframe(df_routes, use_container_width=True, hide_index=True)
        else:
            st.warning("⚠️ Không có xe nào được điều động.")

        st.markdown("#### 3. Chi Tiết Thứ Tự Điểm Giao, Slack Time & Độ Trễ Từng Chặng")
        if not df_stops.empty:
            st.dataframe(df_stops, use_container_width=True, hide_index=True)

        if not df_dropped.empty:
            st.error(f"⚠️ Có **{len(df_dropped)} đơn hàng** vượt ngưỡng tải trọng/quãng đường/khung giờ của đội xe nhà:")
            st.dataframe(df_dropped[["ORDER_ID", "CUSTOMER_NAME", "LOCATION", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "DROP_REASON"]], use_container_width=True, hide_index=True)
        else:
            st.success("🎉 100% đơn hàng Ca Sáng đã được phục vụ trọn vẹn bằng đội xe nhà!")

        out_dir = "output_routing"
        os.makedirs(out_dir, exist_ok=True)
        xlsx_path = os.path.join(out_dir, "STEP2_MORNING_VRP_RESULT.xlsx")
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            df_routes.to_excel(writer, sheet_name="TONG_HOP_TUYEN_XE", index=False)
            df_stops.to_excel(writer, sheet_name="CHI_TIET_DIEM_GIAO", index=False)
            res["orders_clustered"].drop(columns=["ALLOWED_VEHICLE_INDICES"], errors="ignore").to_excel(writer, sheet_name="PHAN_CUM_KMEANS", index=False)
            if not df_dropped.empty:
                df_dropped.drop(columns=["ALLOWED_VEHICLE_INDICES"], errors="ignore").to_excel(writer, sheet_name="DON_CHUA_XEP_XE", index=False)

        with open(xlsx_path, "rb") as f:
            st.download_button(
                label="⬇️ Tải Output Bước 2 (STEP2_MORNING_VRP_RESULT.xlsx)",
                data=f,
                file_name="STEP2_MORNING_VRP_RESULT.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="dl_step2_morning_vrp"
            )

# ============================================================================
# ĐIỂM VÀO CHÍNH CỦA TAB MODULE 3 (MAIN ENTRYPOINT)
# ============================================================================
def render_routing_engine_tab():
    st.header("🚛 Module 3: Routing & Dispatch Engine")

    missing = []
    if "fleet_final_df" not in st.session_state or st.session_state["fleet_final_df"].empty:
        missing.append("Hạm đội xe (`fleet_final_df` - Module 1)")
    if "wh_final_df" not in st.session_state or st.session_state["wh_final_df"].empty:
        missing.append("Danh sách kho (`wh_final_df` - Module 1)")
    if "ord_final_df" not in st.session_state or st.session_state["ord_final_df"].empty:
        missing.append("Danh sách đơn hàng (`ord_final_df` - Module 1)")
    if "pre_routing_config" not in st.session_state or not st.session_state["pre_routing_config"].get("shifts"):
        missing.append("Tham số Tiền định tuyến (`pre_routing_config` - Module 2)")

    if missing:
        st.error("⛔ Thiếu dữ liệu đầu vào từ các Module trước:\n- " + "\n- ".join(missing))
        return

    df_orders = st.session_state["ord_final_df"].copy()
    df_fleet = st.session_state["fleet_final_df"].copy()
    df_warehouse = st.session_state["wh_final_df"].copy()
    pre_routing_cfg = st.session_state["pre_routing_config"]

    render_step1_shift_allocation(df_orders, pre_routing_cfg)
    st.divider()

    render_step2_morning_routing(df_fleet, df_warehouse, pre_routing_cfg)
    st.divider()
