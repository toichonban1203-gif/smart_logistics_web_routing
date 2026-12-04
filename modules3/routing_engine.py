# -*- coding: utf-8 -*-
import os
import re
import math
import numpy as np
import pandas as pd
import streamlit as st
import pydeck as pdk

# ============================================================================
# MODULE 3: ROUTING & DISPATCH ENGINE (CHUẨN NGHIỆP VỤ 100% + TRỰC QUAN HÓA)
# ============================================================================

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

def minutes_to_hhmm(rel_min: int, t0_abs_min: int) -> str:
    tot = int(t0_abs_min + rel_min)
    hh = (tot // 60) % 24
    mm = tot % 60
    return f"{hh:02d}:{mm:02d}"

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

def calculate_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    if any(pd.isna(v) for v in [lat1, lon1, lat2, lon2]):
        return 0.0
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    dlon = math.radians(float(lon2) - float(lon1))
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0

def angular_diff_deg(b1: float, b2: float) -> float:
    diff = abs(b1 - b2) % 360.0
    return 360.0 - diff if diff > 180.0 else diff

def classify_location_zone(address: str, traffic_matrix: list) -> tuple:
    addr_low = str(address).lower()
    matched_tf = None
    matched_area = ""

    if traffic_matrix:
        for row in traffic_matrix:
            ward = str(row.get("WARD", "")).strip().lower()
            area = str(row.get("AREA", "")).strip()
            raw_tf = row.get("T2_CA1")
            if ward and ward in addr_low:
                matched_area = area
                if raw_tf is not None and not pd.isna(raw_tf):
                    matched_tf = float(raw_tf)
                break

    old_inner = ["hoàn kiếm", "ba đình", "đống đa", "hai bà trưng", "phố cổ", "hàng "]
    new_inner = ["cầu giấy", "thanh xuân", "tây hồ", "nam từ liêm", "bắc từ liêm", "hoàng mai", "long biên", "hà đông", "phương liệt", "khương mai", "nhân chính"]
    suburban  = ["đông anh", "gia lâm", "thanh trì", "hoài đức", "đan phượng", "thạch thất", "quốc oai", "sóc sơn", "mê linh", "chương mỹ", "thường tín", "phú xuyên", "tây phương", "sơn tây", "ba vì", "phúc thọ", "ứng hòa", "mỹ đức"]

    if any(k in addr_low for k in old_inner) or "cũ" in matched_area.lower():
        zone_name, default_tf = "Nội thành cũ", 1.45
    elif any(k in addr_low for k in new_inner) or "mới" in matched_area.lower() or "nội" in matched_area.lower():
        zone_name, default_tf = "Nội thành mới", 1.25
    elif any(k in addr_low for k in suburban) or "ngoại" in matched_area.lower():
        zone_name, default_tf = "Ngoại thành", 1.15
    elif "hà nội" in addr_low:
        zone_name, default_tf = "Nội thành mới", 1.25
    else:
        zone_name, default_tf = "Tỉnh lẻ", 1.05

    final_tf = matched_tf if (matched_tf is not None and 1.0 <= matched_tf <= 2.2) else default_tf
    return zone_name, round(final_tf, 2)

# ----------------------------------------------------------------------------
# BƯỚC 1: LỌC SIÊU TRƯỜNG SIÊU TRỌNG (FCL 3PL) + CHIA CA + BEARING ANGLE (<=45°)
# ----------------------------------------------------------------------------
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

def step1_allocate_orders_to_shifts(
    df_orders: pd.DataFrame,
    df_fleet: pd.DataFrame,
    df_warehouse: pd.DataFrame,
    pre_routing_cfg: dict
) -> dict:
    t0, shift_ranges = parse_shift_ranges_from_prerouting(pre_routing_cfg["shifts"])
    traffic_matrix = pre_routing_cfg.get("traffic_matrix", [])

    depot = df_warehouse.iloc[0]
    depot_lat = float(depot["LAT"]) if pd.notna(depot.get("LAT")) else 21.0285
    depot_lng = float(depot["LNG"]) if pd.notna(depot.get("LNG")) else 105.8542

    df = df_orders.copy()
    df["TOTAL_WEIGHT_KG"] = pd.to_numeric(df["TOTAL_WEIGHT_KG"], errors="coerce").fillna(0.0)
    df["TOTAL_VOLUME_M3"] = pd.to_numeric(df["TOTAL_VOLUME_M3"], errors="coerce").fillna(0.0)
    df["QUANTITY"]        = pd.to_numeric(df["QUANTITY"], errors="coerce").fillna(1)
    df["LAT"]             = pd.to_numeric(df["LAT"], errors="coerce").fillna(depot_lat)
    df["LNG"]             = pd.to_numeric(df["LNG"], errors="coerce").fillna(depot_lng)

    zone_info = df["LOCATION"].apply(lambda loc: classify_location_zone(loc, traffic_matrix))
    df["AREA_ZONE"]      = [z[0] for z in zone_info]
    df["TRAFFIC_FACTOR"] = [z[1] for z in zone_info]
    df["BEARING_DEG"]    = [
        round(calculate_bearing_deg(depot_lat, depot_lng, r["LAT"], r["LNG"]), 1)
        for _, r in df.iterrows()
    ]

    # 2. Lọc đơn siêu trường siêu trọng >= xe lớn nhất -> Pool thuê ngoài FCL 3PL
    max_veh_w = float(pd.to_numeric(df_fleet["MAX_WEIGHT_KG"], errors="coerce").max())
    max_veh_v = float(pd.to_numeric(df_fleet["MAX_VOLUME_M3"], errors="coerce").max())

    is_oversize = (df["TOTAL_WEIGHT_KG"] >= max_veh_w) | (df["TOTAL_VOLUME_M3"] >= max_veh_v)
    fcl_3pl_df = df[is_oversize].copy()
    fcl_3pl_df["FCL_REASON"] = f"Siêu trường siêu trọng (>= {max_veh_w:,.0f} kg hoặc {max_veh_v:,.1f} m³)"
    normal_df = df[~is_oversize].copy().reset_index(drop=True)

    # 3 & 5. Phân chia Hardcore & Flexible theo tỷ trọng ngược + Bearing Angle <= 45 độ
    parsed_info = normal_df["SHIFT"].apply(lambda x: parse_order_time_window(x, t0, shift_ranges))
    normal_df["IS_HARD_TW"]   = [p["is_hard"] for p in parsed_info]
    normal_df["TW_START_MIN"] = [p["start_min"] for p in parsed_info]
    normal_df["TW_END_MIN"]   = [p["end_min"] for p in parsed_info]
    normal_df["TARGET_SHIFT"] = [p["assigned_shift"] for p in parsed_info]
    normal_df["ORDER_SOURCE"] = normal_df["IS_HARD_TW"].map({True: "Đơn Hardcore", False: "Đơn Flexible"})

    hard_df = normal_df[normal_df["IS_HARD_TW"]].copy()
    flex_df = normal_df[~normal_df["IS_HARD_TW"]].copy().reset_index(drop=True)

    shift_names = [sr["name"] for sr in shift_ranges[:2]]
    if len(shift_names) == 1:
        shift_names.append("Ca Chiều")

    s1_name, s2_name = shift_names[0], shift_names[1]
    s1_range = next((sr for sr in shift_ranges if sr["name"] == s1_name), {"start_min": 0, "end_min": 240})
    s2_range = next((sr for sr in shift_ranges if sr["name"] == s2_name), {"start_min": 300, "end_min": 570})

    hard_s1 = hard_df[hard_df["TARGET_SHIFT"] == s1_name].copy()
    hard_s2 = hard_df[hard_df["TARGET_SHIFT"] == s2_name].copy()
    total_hard = len(hard_s1) + len(hard_s2)

    pct_hard_s1 = (len(hard_s1) / total_hard) if total_hard > 0 else 0.5
    pct_hard_s2 = (len(hard_s2) / total_hard) if total_hard > 0 else 0.5

    pct_flex_s1 = pct_hard_s2
    pct_flex_s2 = pct_hard_s1
    n_flex_s1 = int(round(len(flex_df) * pct_flex_s1))

    s1_bearings = hard_s1["BEARING_DEG"].tolist()
    min_angle_diffs = []
    is_convenient = []
    for _, frow in flex_df.iterrows():
        if s1_bearings:
            min_diff = min(angular_diff_deg(frow["BEARING_DEG"], hb) for hb in s1_bearings)
        else:
            min_diff = 0.0
        min_angle_diffs.append(round(min_diff, 1))
        is_convenient.append(min_diff <= 45.0)

    flex_df["MIN_BEARING_DIFF"] = min_angle_diffs
    flex_df["BEARING_TAG"] = ["Tiện đường (<=45°)" if c else "Khác hướng (>45°)" for c in is_convenient]

    flex_sorted = flex_df.sort_values(
        by=["MIN_BEARING_DIFF", "TOTAL_WEIGHT_KG"],
        ascending=[True, False]
    ).reset_index(drop=True)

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
            "Khung Giờ Ca": s1_range["raw_window"],
            "Đơn Hardcore": len(hard_s1),
            "% Hardcore": round(pct_hard_s1 * 100, 1),
            "Đơn Flexible Bù": len(flex_s1),
            "% Flexible Nhận": round(pct_flex_s1 * 100, 1),
            "Tổng Đơn Ca": len(pool_s1),
            "Tổng Trọng Tải (kg)": round(pool_s1["TOTAL_WEIGHT_KG"].sum(), 2),
            "Tổng Thể Tích (m³)": round(pool_s1["TOTAL_VOLUME_M3"].sum(), 3),
        },
        {
            "Ca Làm Việc": s2_name,
            "Khung Giờ Ca": s2_range["raw_window"],
            "Đơn Hardcore": len(hard_s2),
            "% Hardcore": round(pct_hard_s2 * 100, 1),
            "Đơn Flexible Bù": len(flex_s2),
            "% Flexible Nhận": round(pct_flex_s2 * 100, 1),
            "Tổng Đơn Ca": len(pool_s2),
            "Tổng Trọng Tải (kg)": round(pool_s2["TOTAL_WEIGHT_KG"].sum(), 2),
            "Tổng Thể Tích (m³)": round(pool_s2["TOTAL_VOLUME_M3"].sum(), 3),
        }
    ]

    return {
        "t0_abs_min": t0,
        "shift_ranges": shift_ranges,
        "fcl_3pl_pool": fcl_3pl_df,
        "pool_shift_1": pool_s1,
        "pool_shift_2": pool_s2,
        "shift_1_name": s1_name,
        "shift_2_name": s2_name,
        "summary_df": pd.DataFrame(summary_stats)
    }

def render_step1_shift_allocation(df_orders: pd.DataFrame, df_fleet: pd.DataFrame, df_warehouse: pd.DataFrame, pre_routing_cfg: dict):
    st.subheader("1️⃣ Bước 1: Lọc FCL 3PL, Cân Bằng Tỷ Trọng Ca & Bearing Angle (<= 45°)")

    result = step1_allocate_orders_to_shifts(df_orders, df_fleet, df_warehouse, pre_routing_cfg)
    st.session_state["m3_shift_pools"] = result

    fcl_df = result["fcl_3pl_pool"]
    if not fcl_df.empty:
        st.warning(f"🚛 **Pool Thuê Ngoài FCL 3PL ({len(fcl_df)} đơn siêu trường siêu trọng):**")
        st.dataframe(fcl_df[["ORDER_ID", "CUSTOMER_NAME", "LOCATION", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "FCL_REASON"]], use_container_width=True, hide_index=True)

    st.dataframe(result["summary_df"], use_container_width=True, hide_index=True)

    s1_name, s2_name = result["shift_1_name"], result["shift_2_name"]
    p1, p2 = result["pool_shift_1"], result["pool_shift_2"]

    tab_s1, tab_s2 = st.tabs([f"🌅 Pool {s1_name} ({len(p1)} đơn)", f"🌤️ Pool {s2_name} ({len(p2)} đơn)"])
    show_cols = [
        "ORDER_ID", "CUSTOMER_NAME", "AREA_ZONE", "TRAFFIC_FACTOR", "BEARING_DEG",
        "SHIFT", "ORDER_SOURCE", "TW_START_MIN", "TW_END_MIN", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3"
    ]
    with tab_s1:
        st.dataframe(p1[show_cols], use_container_width=True, hide_index=True)
    with tab_s2:
        st.dataframe(p2[show_cols], use_container_width=True, hide_index=True)


# ----------------------------------------------------------------------------
# BƯỚC 2: ĐÚNG QUY TRÌNH NGHIỆP VỤ (K-MEDOIDS -> CLARKE-WRIGHT HARDCORE -> INSERTION FLEXIBLE)
# ----------------------------------------------------------------------------
def run_kmedoids_precomputed(dist_matrix: np.ndarray, k: int, max_iter: int = 50, seed: int = 42) -> np.ndarray:
    n = dist_matrix.shape[0]
    if n == 0:
        return np.array([], dtype=int)
    if k <= 1 or n <= k:
        return np.arange(n, dtype=int) % max(1, k)

    rng = np.random.default_rng(seed)
    medoids = rng.choice(n, size=k, replace=False)

    for _ in range(max_iter):
        labels = np.argmin(dist_matrix[:, medoids], axis=1)
        new_medoids = medoids.copy()
        for c in range(k):
            members = np.where(labels == c)[0]
            if len(members) > 0:
                sub_dist = dist_matrix[np.ix_(members, members)]
                best_local = members[int(np.argmin(sub_dist.sum(axis=1)))]
                new_medoids[c] = best_local
        if np.array_equal(medoids, new_medoids):
            break
        medoids = new_medoids

    return np.argmin(dist_matrix[:, medoids], axis=1)

def simulate_route_strict(
    order_indices: list,
    orders_df: pd.DataFrame,
    dist_km: np.ndarray,
    arc_tf: np.ndarray,
    base_spd_kmh: float,
    service_time_min: int,
    shift_end_min: int
):
    """
    Kiểm tra tính khả thi NGHIÊM NGẶT (TUYỆT ĐỐI KHÔNG TRỄ GIỜ: Ti <= Bi).
    Trả về: (is_feasible, total_dist_km, depart_min, return_min, rep_slack_min, stops_timeline)
    """
    if not order_indices:
        return True, 0.0, 0, 0, 999999, []

    nodes = [i + 1 for i in order_indices]
    first_row = orders_df.iloc[order_indices[0]]
    eff_spd_0 = max(12.0, base_spd_kmh / arc_tf[0, nodes[0]])
    t_first = math.ceil((dist_km[0, nodes[0]] / eff_spd_0) * 60.0)
    depart_depot = max(0, int(first_row["TW_START_MIN"]) - t_first)

    curr_time = depart_depot
    prev_node = 0
    total_dist = 0.0
    rep_slack = 999999
    stops_timeline = []

    for ord_idx in order_indices:
        node_idx = ord_idx + 1
        row = orders_df.iloc[ord_idx]
        d_leg = dist_km[prev_node, node_idx]
        total_dist += d_leg

        eff_spd = max(12.0, base_spd_kmh / arc_tf[prev_node, node_idx])
        travel_m = int(math.ceil((d_leg / eff_spd) * 60.0))

        arr_min = curr_time + travel_m
        tw_s = int(row["TW_START_MIN"])
        tw_e = int(row["TW_END_MIN"])
        start_svc = max(arr_min, tw_s)

        # Slack(Vi) = Bi - Ti. Quá giờ Bi (Slack < 0) -> LOẠI NGAY LẬP TỨC!
        slack_vi = tw_e - start_svc
        if slack_vi < 0:
            return False, 0.0, 0, 0, 0, []

        rep_slack = min(rep_slack, slack_vi)
        stops_timeline.append({
            "ord_idx": ord_idx,
            "arr_min": start_svc,
            "wait_min": max(0, tw_s - arr_min),
            "slack_vi": slack_vi
        })

        curr_time = start_svc + int(service_time_min)
        prev_node = node_idx

    d_back = dist_km[prev_node, 0]
    total_dist += d_back
    eff_spd_back = max(12.0, base_spd_kmh / arc_tf[prev_node, 0])
    return_min = curr_time + int(math.ceil((d_back / eff_spd_back) * 60.0))

    if return_min > shift_end_min:
        return False, 0.0, 0, 0, 0, []

    return True, round(total_dist, 2), depart_depot, return_min, (0 if rep_slack == 999999 else rep_slack), stops_timeline

def two_opt_strict(
    order_indices: list,
    orders_df: pd.DataFrame,
    dist_km: np.ndarray,
    arc_tf: np.ndarray,
    base_spd_kmh: float,
    service_time_min: int,
    shift_end_min: int
) -> list:
    if len(order_indices) < 3:
        return order_indices
    best = list(order_indices)
    ok, best_dist, _, _, _, _ = simulate_route_strict(best, orders_df, dist_km, arc_tf, base_spd_kmh, service_time_min, shift_end_min)
    if not ok:
        return best

    improved = True
    while improved:
        improved = False
        for i in range(len(best) - 1):
            for j in range(i + 1, len(best)):
                cand = best[:i] + best[i:j+1][::-1] + best[j+1:]
                ok_c, cand_dist, _, _, _, _ = simulate_route_strict(cand, orders_df, dist_km, arc_tf, base_spd_kmh, service_time_min, shift_end_min)
                if ok_c and cand_dist + 1e-6 < best_dist:
                    best = cand
                    best_dist = cand_dist
                    improved = True
    return best

def solve_morning_exact_business_logic(
    df_morning_orders: pd.DataFrame,
    df_fleet: pd.DataFrame,
    df_warehouse: pd.DataFrame,
    pre_routing_cfg: dict,
    t0_abs_min: int,
    service_time_min: int = 8
) -> dict:
    depot = df_warehouse.iloc[0]
    depot_lat = float(depot["LAT"]) if pd.notna(depot.get("LAT")) else 21.0285
    depot_lng = float(depot["LNG"]) if pd.notna(depot.get("LNG")) else 105.8542
    depot_name = str(depot.get("NAME", "Kho Tổng"))

    orders = df_morning_orders.copy().reset_index(drop=True)
    num_orders = len(orders)

    fleet = df_fleet.copy().reset_index(drop=True)
    fleet["MAX_WEIGHT_KG"] = pd.to_numeric(fleet["MAX_WEIGHT_KG"], errors="coerce").fillna(1000.0)
    fleet["MAX_VOLUME_M3"] = pd.to_numeric(fleet["MAX_VOLUME_M3"], errors="coerce").fillna(10.0)
    fleet["MAX_DISTANCE"]  = pd.to_numeric(fleet["MAX_DISTANCE"], errors="coerce").fillna(150.0)
    fleet["FIXED_COST"]    = pd.to_numeric(fleet["FIXED_COST"], errors="coerce").fillna(300000.0)
    fleet["VARIABLE_COST"] = pd.to_numeric(fleet["VARIABLE_COST"], errors="coerce").fillna(5000.0)
    num_vehicles = len(fleet)

    speed_matrix = pre_routing_cfg.get("fleet_speed_matrix", [])
    speed_lookup = {str(r["ID_VEHICLE"]): float(r.get("SPD_CORE", 32.0)) for r in speed_matrix}

    # Ma trận khoảng cách thực tế & hệ số cung đường (k_i + k_j)/2
    num_nodes = num_orders + 1
    node_lats = [depot_lat] + orders["LAT"].tolist()
    node_lngs = [depot_lng] + orders["LNG"].tolist()
    node_tf   = [1.2] + orders["TRAFFIC_FACTOR"].tolist()

    dist_km = np.zeros((num_nodes, num_nodes), dtype=float)
    arc_tf  = np.ones((num_nodes, num_nodes), dtype=float)
    for i in range(num_nodes):
        for j in range(num_nodes):
            if i != j:
                dist_km[i, j] = haversine_km(node_lats[i], node_lngs[i], node_lats[j], node_lngs[j])
                arc_tf[i, j]  = (node_tf[i] + node_tf[j]) / 2.0

    # ------------------------------------------------------------------------
    # BƯỚC A: TÍNH K_OPTIMAL & PHÂN CỤM K-MEDOIDS + CẮT LÁT QUÁ TẢI (A > B)
    # ------------------------------------------------------------------------
    avg_w = max(1.0, float(fleet["MAX_WEIGHT_KG"].mean()))
    avg_v = max(0.1, float(fleet["MAX_VOLUME_M3"].mean()))
    k_cap = max(orders["TOTAL_WEIGHT_KG"].sum() / avg_w, orders["TOTAL_VOLUME_M3"].sum() / avg_v)

    hard_sub = orders[orders["IS_HARD_TW"]]
    events = []
    for _, r in hard_sub.iterrows():
        events.append((int(r["TW_START_MIN"]), 1))
        events.append((int(r["TW_END_MIN"]), -1))
    events.sort(key=lambda x: (x[0], x[1]))
    curr_ov, k_time = 0, 1
    for _, d_ev in events:
        curr_ov += d_ev
        k_time = max(k_time, curr_ov)

    k_optimal = max(1, min(int(math.ceil(max(k_cap, k_time) * 1.1)), num_vehicles))
    dist_orders_only = dist_km[1:, 1:]
    orders["CLUSTER_ID"] = [int(c) for c in run_kmedoids_precomputed(dist_orders_only, k_optimal)]

    def get_zone_ideal_fleet(zone_name: str) -> pd.DataFrame:
        z_low = zone_name.lower()
        if "cũ" in z_low:
            sub = fleet[fleet["MAX_WEIGHT_KG"] <= 800]
            return sub if not sub.empty else fleet.nsmallest(max(1, len(fleet) // 2), "MAX_WEIGHT_KG")
        elif "tỉnh" in z_low:
            sub = fleet[fleet["MAX_WEIGHT_KG"] >= 1500]
            return sub if not sub.empty else fleet.nlargest(max(1, len(fleet) // 2), "MAX_WEIGHT_KG")
        else:
            return fleet

    # Cắt lát cụm quá tải (A > B)
    next_cid = int(orders["CLUSTER_ID"].max()) + 1 if num_orders > 0 else 1
    for _ in range(5):
        split_flag = False
        for cid in sorted(orders["CLUSTER_ID"].unique()):
            idxs = orders.index[orders["CLUSTER_ID"] == cid].tolist()
            if len(idxs) <= 1:
                continue
            sub_df = orders.loc[idxs]
            dom_z = sub_df["AREA_ZONE"].mode().iloc[0]
            ideal_f = get_zone_ideal_fleet(dom_z)
            if sub_df["TOTAL_WEIGHT_KG"].sum() > ideal_f["MAX_WEIGHT_KG"].max() or sub_df["TOTAL_VOLUME_M3"].sum() > ideal_f["MAX_VOLUME_M3"].max():
                sub_labels = run_kmedoids_precomputed(dist_orders_only[np.ix_(idxs, idxs)], 2, seed=42 + cid)
                if len(set(sub_labels)) > 1:
                    for li, gi in enumerate(idxs):
                        if sub_labels[li] == 1:
                            orders.at[gi, "CLUSTER_ID"] = next_cid
                    next_cid += 1
                    split_flag = True
        if not split_flag:
            break

    cid_map = {old_c: new_c for new_c, old_c in enumerate(sorted(orders["CLUSTER_ID"].unique()))}
    orders["CLUSTER_ID"] = orders["CLUSTER_ID"].map(cid_map)

    shift_end_min = int(orders["TW_END_MIN"].max()) if num_orders > 0 else 240

    # ------------------------------------------------------------------------
    # BƯỚC B (BƯỚC 6 NGHIỆP VỤ): CLARKE-WRIGHT SAVINGS + 2-OPT CHO ĐƠN HARDCORE TRƯỚC
    # ------------------------------------------------------------------------
    base_hardcore_routes = []
    unassigned_pool = []

    for cid, grp in orders.groupby("CLUSTER_ID"):
        hard_grp = grp[grp["IS_HARD_TW"]]
        if hard_grp.empty:
            continue

        dom_z = grp["AREA_ZONE"].mode().iloc[0]
        ideal_f = get_zone_ideal_fleet(dom_z)
        cap_w = float(ideal_f["MAX_WEIGHT_KG"].max())
        cap_v = float(ideal_f["MAX_VOLUME_M3"].max())
        cap_d = float(ideal_f["MAX_DISTANCE"].max())
        slowest_spd = max(15.0, min(speed_lookup.get(str(vid), 28.0) for vid in ideal_f["ID_VEHICLE"]))

        h_idxs = hard_grp.index.tolist()
        routes = {}
        idx_to_rid = {}
        for i_ord in h_idxs:
            ok, _, _, _, rep_sl, _ = simulate_route_strict([i_ord], orders, dist_km, arc_tf, slowest_spd, service_time_min, shift_end_min)
            if ok:
                routes[i_ord] = {"seq": [i_ord], "rep_slack": rep_sl}
                idx_to_rid[i_ord] = i_ord
            else:
                unassigned_pool.append((i_ord, "Đơn Hardcore vượt khung giờ / Max Distance -> Đẩy Pool 3PL GHTK"))

        valid_h = list(routes.keys())
        savings = []
        for a in range(len(valid_h)):
            for b in range(a + 1, len(valid_h)):
                u, v = valid_h[a], valid_h[b]
                s_val = dist_km[0, u + 1] + dist_km[0, v + 1] - dist_km[u + 1, v + 1]
                savings.append((s_val, u, v))
        savings.sort(key=lambda x: x[0], reverse=True)

        for _, u, v in savings:
            ru_id = idx_to_rid[u]
            rv_id = idx_to_rid[v]
            if ru_id == rv_id:
                continue
            ru = routes[ru_id]
            rv = routes[rv_id]

            merged_seq = None
            if ru["seq"][-1] == u and rv["seq"][0] == v:
                merged_seq = ru["seq"] + rv["seq"]
            elif rv["seq"][-1] == v and ru["seq"][0] == u:
                merged_seq = rv["seq"] + ru["seq"]

            if merged_seq is not None:
                mw = sum(float(orders.loc[x, "TOTAL_WEIGHT_KG"]) for x in merged_seq)
                mv = sum(float(orders.loc[x, "TOTAL_VOLUME_M3"]) for x in merged_seq)
                if mw <= cap_w and mv <= cap_v:
                    ok_m, md, _, _, new_slack, _ = simulate_route_strict(merged_seq, orders, dist_km, arc_tf, slowest_spd, service_time_min, shift_end_min)
                    prev_min_slack = min(ru["rep_slack"], rv["rep_slack"])
                    if ok_m and md <= cap_d and new_slack >= min(prev_min_slack, 15):
                        routes[ru_id] = {"seq": merged_seq, "rep_slack": new_slack}
                        del routes[rv_id]
                        for x in merged_seq:
                            idx_to_rid[x] = ru_id

        for r_info in routes.values():
            opt_seq = two_opt_strict(r_info["seq"], orders, dist_km, arc_tf, slowest_spd, service_time_min, shift_end_min)
            _, _, _, _, final_sl, _ = simulate_route_strict(opt_seq, orders, dist_km, arc_tf, slowest_spd, service_time_min, shift_end_min)
            base_hardcore_routes.append({
                "cluster_id": cid,
                "zone": dom_z,
                "seq": opt_seq,
                "rep_slack": final_sl
            })

    # ------------------------------------------------------------------------
    # BƯỚC C: GÁN XE THẬT CHO TUYẾN CƠ SỞ (ƯU TIÊN SLACK NHỎ NHẤT + XE NHỎ NHẤT KHẢ THI)
    # ------------------------------------------------------------------------
    base_hardcore_routes.sort(key=lambda r: (r["rep_slack"], 0 if "cũ" in r["zone"].lower() else 1))

    used_vehicles = set()
    assigned_vehicle_routes = []

    def rank_vehicles_smallest_first(zone_name: str, req_w: float, req_v: float) -> list:
        z_low = zone_name.lower()
        cands = []
        for v_idx in range(num_vehicles):
            if v_idx in used_vehicles:
                continue
            mw = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"])
            mv = float(fleet.loc[v_idx, "MAX_VOLUME_M3"])
            if mw >= req_w and mv >= req_v:
                t_name = str(fleet.loc[v_idx, "TRUCK"]).lower()
                is_small = ("máy" in t_name) or ("bike" in t_name) or ("van" in t_name) or (mw <= 800)
                z_prio = 0 if ("cũ" in z_low and is_small) else (1 if "cũ" in z_low else 0)
                cands.append((z_prio, mw, mv, float(fleet.loc[v_idx, "FIXED_COST"]), v_idx))
        cands.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        return [c[4] for c in cands]

    for br in base_hardcore_routes:
        seq = br["seq"]
        rw = sum(float(orders.loc[x, "TOTAL_WEIGHT_KG"]) for x in seq)
        rv = sum(float(orders.loc[x, "TOTAL_VOLUME_M3"]) for x in seq)
        cands = rank_vehicles_smallest_first(br["zone"], rw, rv)
        chosen_v = None
        for v_idx in cands:
            vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
            spd = max(12.0, speed_lookup.get(vid, 32.0))
            ok, rd, _, _, _, _ = simulate_route_strict(seq, orders, dist_km, arc_tf, spd, service_time_min, shift_end_min)
            if ok and rd <= float(fleet.loc[v_idx, "MAX_DISTANCE"]):
                chosen_v = v_idx
                break

        if chosen_v is not None:
            used_vehicles.add(chosen_v)
            assigned_vehicle_routes.append({
                "v_idx": chosen_v,
                "zone": br["zone"],
                "seq": seq,
                "hard_count": len(seq)
            })
        else:
            for x in seq:
                unassigned_pool.append((x, "Hết xe nhà khả thi cho tuyến Hardcore -> Đẩy Pool 3PL GHTK"))

    # ------------------------------------------------------------------------
    # BƯỚC D (BƯỚC 7 NGHIỆP VỤ): INSERTION N+1 ĐƠN FLEXIBLE VÀO TUYẾN CƠ SỞ (90-95% HẠN MỨC)
    # ------------------------------------------------------------------------
    flex_idxs = orders.index[~orders["IS_HARD_TW"]].tolist()
    if "MIN_BEARING_DIFF" in orders.columns:
        flex_idxs.sort(key=lambda idx: (float(orders.loc[idx, "MIN_BEARING_DIFF"]), -float(orders.loc[idx, "TOTAL_WEIGHT_KG"])))

    for f_idx in flex_idxs:
        fw = float(orders.loc[f_idx, "TOTAL_WEIGHT_KG"])
        fv = float(orders.loc[f_idx, "TOTAL_VOLUME_M3"])

        best_target = None
        best_extra_km = float("inf")

        # 1. Thử chèn vào N+1 vị trí của các xe đang có tuyến (giới hạn lấp đầy 95%)
        for r_i, ar in enumerate(assigned_vehicle_routes):
            v_idx = ar["v_idx"]
            cur_seq = ar["seq"]
            cap_w95 = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"]) * 0.95
            cap_v95 = float(fleet.loc[v_idx, "MAX_VOLUME_M3"]) * 0.95
            cap_d95 = float(fleet.loc[v_idx, "MAX_DISTANCE"]) * 0.95

            cur_w = sum(float(orders.loc[x, "TOTAL_WEIGHT_KG"]) for x in cur_seq)
            cur_v = sum(float(orders.loc[x, "TOTAL_VOLUME_M3"]) for x in cur_seq)
            if cur_w + fw > cap_w95 or cur_v + fv > cap_v95:
                continue

            vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
            spd = max(12.0, speed_lookup.get(vid, 32.0))
            _, base_d, _, _, _, _ = simulate_route_strict(cur_seq, orders, dist_km, arc_tf, spd, service_time_min, shift_end_min)

            for pos in range(len(cur_seq) + 1):
                cand_seq = cur_seq[:pos] + [f_idx] + cur_seq[pos:]
                ok_ins, cand_d, _, _, _, _ = simulate_route_strict(cand_seq, orders, dist_km, arc_tf, spd, service_time_min, shift_end_min)
                if ok_ins and cand_d <= cap_d95:
                    extra_km = cand_d - base_d
                    if extra_km < best_extra_km:
                        best_extra_km = extra_km
                        best_target = (r_i, cand_seq)

        if best_target is not None:
            r_i, new_seq = best_target
            assigned_vehicle_routes[r_i]["seq"] = new_seq
            continue

        # 2. Nếu tuyến đang chạy đã chạm 95% hoặc hết thời gian ca -> Mở xe rảnh nhỏ nhất phù hợp
        f_zone = str(orders.loc[f_idx, "AREA_ZONE"])
        idle_cands = rank_vehicles_smallest_first(f_zone, fw, fv)
        opened = False
        for v_idx in idle_cands:
            vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
            spd = max(12.0, speed_lookup.get(vid, 32.0))
            ok_new, new_d, _, _, _, _ = simulate_route_strict([f_idx], orders, dist_km, arc_tf, spd, service_time_min, shift_end_min)
            if ok_new and new_d <= float(fleet.loc[v_idx, "MAX_DISTANCE"]):
                used_vehicles.add(v_idx)
                assigned_vehicle_routes.append({
                    "v_idx": v_idx,
                    "zone": f_zone,
                    "seq": [f_idx],
                    "hard_count": 0
                })
                opened = True
                break

        if not opened:
            unassigned_pool.append((f_idx, "Đã dùng hết đội xe nhà / Vượt Max Distance -> Đẩy Pool 3PL GHTK"))

    # ------------------------------------------------------------------------
    # BƯỚC E: TỔNG HỢP LỘ TRÌNH, TIMELINE TỪNG ĐIỂM & BẢNG TẬP KẾT XE CUỐI CA
    # ------------------------------------------------------------------------
    routes_summary = []
    stops_detail = []
    fleet_check_rows = []
    dropped_rows = []

    for o_idx, reason in unassigned_pool:
        d_row = orders.iloc[o_idx].to_dict()
        d_row["DROP_REASON"] = reason
        dropped_rows.append(d_row)

    veh_route_map = {}

    for ar in assigned_vehicle_routes:
        v_idx = ar["v_idx"]
        seq = ar["seq"]
        vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
        truck_name = str(fleet.loc[v_idx, "TRUCK"])
        max_w = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"])
        max_v = float(fleet.loc[v_idx, "MAX_VOLUME_M3"])
        max_d = float(fleet.loc[v_idx, "MAX_DISTANCE"])
        fix_c = float(fleet.loc[v_idx, "FIXED_COST"])
        var_c = float(fleet.loc[v_idx, "VARIABLE_COST"])
        spd = max(12.0, speed_lookup.get(vid, 32.0))

        _, tot_dist, dep_min, ret_min, rep_slack, timeline = simulate_route_strict(
            seq, orders, dist_km, arc_tf, spd, service_time_min, shift_end_min
        )

        tot_w = sum(float(orders.loc[x, "TOTAL_WEIGHT_KG"]) for x in seq)
        tot_v = sum(float(orders.loc[x, "TOTAL_VOLUME_M3"]) for x in seq)
        tot_units = sum(int(orders.loc[x, "QUANTITY"]) for x in seq)
        tot_cost = round(fix_c + tot_dist * var_c, 0)

        stop_codes = [depot_name]
        for s_num, t_item in enumerate(timeline, start=1):
            oi = t_item["ord_idx"]
            orow = orders.iloc[oi]
            stop_codes.append(str(orow["ORDER_ID"]))
            stops_detail.append({
                "Mã Xe": vid,
                "Loại Xe": truck_name,
                "Chặng": s_num,
                "Mã Đơn": orow["ORDER_ID"],
                "Loại Đơn": orow["ORDER_SOURCE"],
                "Khu Vực": orow["AREA_ZONE"],
                "Khách Hàng": orow["CUSTOMER_NAME"],
                "Địa Chỉ": orow["LOCATION"],
                "Khung Giờ Khách": f"{minutes_to_hhmm(orow['TW_START_MIN'], t0_abs_min)} - {minutes_to_hhmm(orow['TW_END_MIN'], t0_abs_min)}",
                "Giờ Xe Đến": minutes_to_hhmm(t_item["arr_min"], t0_abs_min),
                "Slack Dư (Phút)": t_item["slack_vi"],
                "Trạng Thái": "✅ Đúng giờ (0p trễ)",
                "Trọng Lượng (kg)": float(orow["TOTAL_WEIGHT_KG"]),
                "Thể Tích (m³)": float(orow["TOTAL_VOLUME_M3"]),
                "LAT": float(orow["LAT"]),
                "LNG": float(orow["LNG"])
            })
        stop_codes.append(depot_name)

        pct_dist = round((tot_dist / max_d) * 100, 1) if max_d > 0 else 0
        routes_summary.append({
            "Mã Xe": vid,
            "Loại Xe": truck_name,
            "Số Đơn": f"{len(seq)} (Hard: {ar['hard_count']} | Flex: {len(seq)-ar['hard_count']})",
            "Tổng Units": tot_units,
            "Lộ Trình Chi Tiết": " ➔ ".join(stop_codes),
            "Xuất Phát": minutes_to_hhmm(dep_min, t0_abs_min),
            "Về Kho": minutes_to_hhmm(ret_min, t0_abs_min),
            "Quãng Đường (km)": tot_dist,
            "% Max Dist": pct_dist,
            "Tải Trọng (kg)": round(tot_w, 1),
            "% Tải Trọng": round((tot_w / max_w) * 100, 1) if max_w > 0 else 0,
            "Slack Đại Diện (Phút)": rep_slack,
            "Chi Phí Tuyến (VNĐ)": tot_cost
        })

        veh_route_map[v_idx] = {
            "dist_km": tot_dist,
            "pct_dist": pct_dist,
            "work_min": ret_min - dep_min,
            "ret_hhmm": minutes_to_hhmm(ret_min, t0_abs_min)
        }

    # Bảng tập kết hạm đội xe cuối Ca Sáng (Milestone 25% Xanh / 50% Vàng / >75% Đỏ)
    for v_idx in range(num_vehicles):
        vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
        truck_name = str(fleet.loc[v_idx, "TRUCK"])
        max_d = float(fleet.loc[v_idx, "MAX_DISTANCE"])
        if v_idx in veh_route_map:
            info = veh_route_map[v_idx]
            pct = info["pct_dist"]
            if pct <= 25:
                ms = "🟢 <= 25% (Rất khỏe - Sẵn sàng Ca Chiều)"
            elif pct <= 50:
                ms = "🟡 <= 50% (Trung bình - Dùng được Ca Chiều)"
            elif pct < 75:
                ms = "🟠 50% - 75% (Đủ điều kiện Ca Chiều)"
            else:
                ms = "🔴 >= 75% (Chạm ngưỡng - Nghỉ Ca Chiều)"

            fleet_check_rows.append({
                "Mã Xe": vid,
                "Loại Xe": truck_name,
                "Trạng Thái Tập Kết": "Đã về kho",
                "Giờ Về Kho": info["ret_hhmm"],
                "Đã Chạy (km)": info["dist_km"],
                "Hạn Mức Max (km)": max_d,
                "% Quãng Đường": pct,
                "Thời Gian Chạy (Phút)": info["work_min"],
                "Milestone & Điều Phối Ca Chiều": ms
            })
        else:
            fleet_check_rows.append({
                "Mã Xe": vid,
                "Loại Xe": truck_name,
                "Trạng Thái Tập Kết": "Đang chờ tại kho",
                "Giờ Về Kho": "-",
                "Đã Chạy (km)": 0.0,
                "Hạn Mức Max (km)": max_d,
                "% Quãng Đường": 0.0,
                "Thời Gian Chạy (Phút)": 0,
                "Milestone & Điều Phối Ca Chiều": "🟢 0% (Chưa xuất phát - Sẵn sàng Ca Chiều)"
            })

    return {
        "depot_info": {"name": depot_name, "lat": depot_lat, "lng": depot_lng},
        "orders_clustered": orders,
        "routes_summary_df": pd.DataFrame(routes_summary),
        "route_stops_df": pd.DataFrame(stops_detail),
        "fleet_check_df": pd.DataFrame(fleet_check_rows),
        "dropped_orders_df": pd.DataFrame(dropped_rows)
    }

# ----------------------------------------------------------------------------
# GIAO DIỆN TRỰC QUAN HÓA BƯỚC 2 (BẢN ĐỒ TUYẾN + TIMELINE TỪNG XE)
# ----------------------------------------------------------------------------
ROUTE_PALETTE = [
    [230, 57, 70], [29, 53, 87], [42, 157, 143], [233, 196, 106],
    [244, 162, 97], [131, 56, 236], [58, 134, 255], [255, 0, 110],
    [6, 214, 160], [17, 138, 178], [239, 71, 111], [255, 209, 102]
]

def render_visual_route_explorer(res: dict):
    df_routes = res["routes_summary_df"]
    df_stops = res["route_stops_df"]
    depot = res["depot_info"]

    if df_routes.empty or df_stops.empty:
        return

    st.markdown("### 🗺️ Trực Quan Hóa Lộ Trình & Timeline Từng Xe")

    veh_options = ["Tất cả các xe đang chạy"] + df_routes["Mã Xe"].tolist()
    selected_veh = st.selectbox("🔍 Chọn xe để soi chi tiết bản đồ & lịch trình từng điểm:", veh_options, key="m3_vis_veh")

    # 1. BẢN ĐỒ PYDECK VẼ TUYẾN ĐƯỜNG
    path_data = []
    point_data = [{
        "name": f"🏭 KHO: {depot['name']}",
        "info": "Điểm xuất phát & tập kết",
        "lat": depot["lat"],
        "lng": depot["lng"],
        "color": [0, 0, 0],
        "radius": 220
    }]

    for idx_v, r_row in df_routes.iterrows():
        vid = r_row["Mã Xe"]
        if selected_veh != "Tất cả các xe đang chạy" and vid != selected_veh:
            continue
        color = ROUTE_PALETTE[idx_v % len(ROUTE_PALETTE)]
        v_stops = df_stops[df_stops["Mã Xe"] == vid].sort_values("Chặng")

        coords = [[depot["lng"], depot["lat"]]]
        for _, s_row in v_stops.iterrows():
            coords.append([float(s_row["LNG"]), float(s_row["LAT"])])
            point_data.append({
                "name": f"[{vid} - Chặng {s_row['Chặng']}] {s_row['Mã Đơn']}",
                "info": f"Đến: {s_row['Giờ Xe Đến']} | Khung: {s_row['Khung Giờ Khách']} | Dư: {s_row['Slack Dư (Phút)']}p",
                "lat": float(s_row["LAT"]),
                "lng": float(s_row["LNG"]),
                "color": color,
                "radius": 130
            })
        coords.append([depot["lng"], depot["lat"]])

        path_data.append({
            "vehicle": f"{vid} ({r_row['Loại Xe']})",
            "summary": f"{r_row['Quãng Đường (km)']} km | {r_row['Số Đơn']}",
            "path": coords,
            "color": color
        })

    view_state = pdk.ViewState(latitude=depot["lat"], longitude=depot["lng"], zoom=11.5, pitch=0)
    layer_paths = pdk.Layer(
        "PathLayer",
        data=path_data,
        get_path="path",
        get_color="color",
        width_scale=20,
        width_min_pixels=3,
        pickable=True
    )
    layer_points = pdk.Layer(
        "ScatterplotLayer",
        data=point_data,
        get_position="[lng, lat]",
        get_fill_color="color",
        get_radius="radius",
        pickable=True
    )
    st.pydeck_chart(pdk.Deck(
        layers=[layer_paths, layer_points],
        initial_view_state=view_state,
        tooltip={"text": "{name}\n{info}{vehicle}\n{summary}"}
    ))

    # 2. THẺ TIMELINE HÀNH TRÌNH CHI TIẾT TỪNG XE
    st.markdown("### ⏱️ Sơ Đồ Hành Trình Chi Tiết Từng Xe (Kiểm Soát Giờ Đến & Slack Time)")
    for idx_v, r_row in df_routes.iterrows():
        vid = r_row["Mã Xe"]
        if selected_veh != "Tất cả các xe đang chạy" and vid != selected_veh:
            continue

        v_stops = df_stops[df_stops["Mã Xe"] == vid].sort_values("Chặng")
        header_txt = (
            f"🚚 **{vid} — {r_row['Loại Xe']}** | "
            f"📦 {r_row['Số Đơn']} | "
            f"🛣️ {r_row['Quãng Đường (km)']} km ({r_row['% Max Dist']}%) | "
            f"⚖️ {r_row['Tải Trọng (kg)']} kg ({r_row['% Tải Trọng']}%) | "
            f"🕒 {r_row['Xuất Phát']} ➔ {r_row['Về Kho']} | "
            f"✅ 0 phút trễ"
        )
        with st.expander(header_txt, expanded=(selected_veh != "Tất cả các xe đang chạy" or idx_v < 2)):
            c_a, c_b = st.columns(2)
            c_a.progress(min(1.0, float(r_row["% Tải Trọng"]) / 100.0), text=f"Tải trọng: {r_row['% Tải Trọng']}%")
            c_b.progress(min(1.0, float(r_row["% Max Dist"]) / 100.0), text=f"Quãng đường: {r_row['% Max Dist']}%")

            # Chuỗi hành trình trực quan từng điểm
            steps_html = [f"🏭 **Kho ({r_row['Xuất Phát']})**"]
            for _, s_row in v_stops.iterrows():
                tag_type = "🔴 Hard" if "Hardcore" in str(s_row["Loại Đơn"]) else "🔵 Flex"
                steps_html.append(
                    f"**Chặng {s_row['Chặng']}: {s_row['Mã Đơn']}** ({tag_type}) — "
                    f"Đến **{s_row['Giờ Xe Đến']}** *(Khung {s_row['Khung Giờ Khách']} | Dư {s_row['Slack Dư (Phút)']}p ✅)*"
                )
            steps_html.append(f"🏁 **Về Kho ({r_row['Về Kho']})**")
            st.markdown(" ➔ ".join(steps_html))

            st.dataframe(
                v_stops[["Chặng", "Mã Đơn", "Loại Đơn", "Khu Vực", "Địa Chỉ", "Khung Giờ Khách", "Giờ Xe Đến", "Slack Dư (Phút)", "Trạng Thái", "Trọng Lượng (kg)"]],
                use_container_width=True,
                hide_index=True
            )

def render_step2_morning_routing(df_fleet: pd.DataFrame, df_warehouse: pd.DataFrame, pre_routing_cfg: dict):
    st.subheader("2️⃣ Bước 2: Tạo Tuyến Cơ Sở Hardcore (Clarke-Wright + 2-Opt) ➡️ Chèn Đơn Flexible")

    if "m3_shift_pools" not in st.session_state:
        st.warning("⚠️ Vui lòng hoàn tất Bước 1 phía trên trước.")
        return

    shift_pools = st.session_state["m3_shift_pools"]
    df_morning = shift_pools["pool_shift_1"].copy()
    s1_name = shift_pools["shift_1_name"]
    t0_abs = shift_pools["t0_abs_min"]

    c1, c2 = st.columns(2)
    service_time = c1.number_input("⏱️ Thời gian bốc dỡ mỗi điểm (phút):", min_value=1, max_value=60, value=8, key="m3_svc_time")
    c2.metric(f"📦 Quy mô {s1_name}", f"{len(df_morning)} đơn | {len(df_fleet)} xe sẵn sàng (Cam kết 0 phút trễ)")

    if st.button(f"🚀 Chạy Định Tuyến Chuẩn Nghiệp Vụ ({s1_name})", type="primary", key="btn_run_morning_vrp"):
        with st.spinner("Đang phân cụm K-Medoids, dựng tuyến cơ sở Hardcore và chèn đơn Flexible..."):
            vrp_res = solve_morning_exact_business_logic(
                df_morning_orders=df_morning,
                df_fleet=df_fleet,
                df_warehouse=df_warehouse,
                pre_routing_cfg=pre_routing_cfg,
                t0_abs_min=t0_abs,
                service_time_min=int(service_time)
            )
            st.session_state["m3_morning_vrp_result"] = vrp_res

    if "m3_morning_vrp_result" in st.session_state:
        res = st.session_state["m3_morning_vrp_result"]
        df_routes = res["routes_summary_df"]
        df_stops = res["route_stops_df"]
        df_check = res["fleet_check_df"]
        df_dropped = res["dropped_orders_df"]

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("🚚 Xe Nhà Xuất Phát", f"{len(df_routes)} / {len(df_fleet)} xe")
        k2.metric("✅ Đơn Giao Đúng Hẹn (0p Trễ)", f"{len(df_stops)} / {len(df_morning)} đơn")
        k3.metric("🛣️ Tổng Quãng Đường", f"{df_routes['Quãng Đường (km)'].sum():,.1f} km" if not df_routes.empty else "0 km")
        k4.metric("💰 Tổng Chi Phí Tuyến", f"{df_routes['Chi Phí Tuyến (VNĐ)'].sum():,.0f} đ" if not df_routes.empty else "0 đ")

        # Giao diện trực quan bản đồ + timeline từng xe
        render_visual_route_explorer(res)

        st.markdown("### 📋 Bảng Tổng Hợp Tuyến Xe Nhà")
        if not df_routes.empty:
            st.dataframe(df_routes, use_container_width=True, hide_index=True)

        st.markdown("### 🏁 Bảng Tập Kết Hạm Đội Xe Cuối Ca Sáng (Lọc Xe < 75% Cho Ca Chiều)")
        st.dataframe(df_check, use_container_width=True, hide_index=True)

        if not df_dropped.empty:
            st.warning(f"📦 **Pool 3PL Giao Hàng Tiết Kiệm ({len(df_dropped)} đơn):**")
            st.dataframe(df_dropped[["ORDER_ID", "ORDER_SOURCE", "CUSTOMER_NAME", "LOCATION", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "DROP_REASON"]], use_container_width=True, hide_index=True)

        out_dir = "output_routing"
        os.makedirs(out_dir, exist_ok=True)
        xlsx_path = os.path.join(out_dir, "STEP2_MORNING_VRP_RESULT.xlsx")
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            df_routes.to_excel(writer, sheet_name="TONG_HOP_TUYEN_XE", index=False)
            df_stops.to_excel(writer, sheet_name="TIMELINE_DIEM_GIAO", index=False)
            df_check.to_excel(writer, sheet_name="TAP_KET_XE_CUOI_CA", index=False)
            if not df_dropped.empty:
                df_dropped.to_excel(writer, sheet_name="POOL_3PL_GHTK", index=False)

        with open(xlsx_path, "rb") as f:
            st.download_button(
                label="⬇️ Tải Toàn Bộ Kết Quả Ca Sáng (STEP2_MORNING_VRP_RESULT.xlsx)",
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

    render_step1_shift_allocation(df_orders, df_fleet, df_warehouse, pre_routing_cfg)
    st.divider()

    render_step2_morning_routing(df_fleet, df_warehouse, pre_routing_cfg)
    st.divider()
