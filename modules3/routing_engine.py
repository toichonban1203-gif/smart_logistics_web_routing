# -*- coding: utf-8 -*-
import os
import re
import math
import numpy as np
import pandas as pd
import streamlit as st
from ortools.constraint_solver import routing_enums_pb2
from ortools.constraint_solver import pywrapcp

# ============================================================================
# MODULE 3: ROUTING & DISPATCH ENGINE
# TƯ DUY NGHIỆP VỤ: BEARING ANGLE + K-MEDOIDS + 2-PHASE (HARDCORE -> INSERTION)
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
    brng = math.degrees(math.atan2(y, x))
    return (brng + 360.0) % 360.0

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

    # Chuẩn hóa tên Zone không bao giờ để trống
    old_inner = ["hoàn kiếm", "ba đình", "đống đa", "hai bà trưng", "phố cổ", "hàng "]
    new_inner = ["cầu giấy", "thanh xuân", "tây hồ", "nam từ liêm", "bắc từ liêm", "hoàng mai", "long biên", "hà đông", "phương liệt", "khương mai", "nhân chính"]
    suburban  = ["đông anh", "gia lâm", "thanh trì", "hoài đức", "đan phượng", "thạch thất", "quốc oai", "sóc sơn", "mê linh", "chương mỹ", "thường tín", "phú xuyên", "tây phương", "sơn tây", "ba vì", "phúc thọ", "ứng hòa", "mỹ đức"]

    if any(k in addr_low for k in old_inner) or "cũ" in matched_area.lower():
        zone_name = "Nội thành cũ"
        default_tf = 1.45
    elif any(k in addr_low for k in new_inner) or "mới" in matched_area.lower() or "nội" in matched_area.lower():
        zone_name = "Nội thành mới"
        default_tf = 1.25
    elif any(k in addr_low for k in suburban) or "ngoại" in matched_area.lower():
        zone_name = "Ngoại thành"
        default_tf = 1.15
    elif "hà nội" in addr_low:
        zone_name = "Nội thành mới"
        default_tf = 1.25
    else:
        zone_name = "Tỉnh lẻ"
        default_tf = 1.05

    # Chặn ngưỡng hệ số tắc đường thực tế trong [1.0, 2.2] tránh làm méo thời gian chạy
    final_tf = matched_tf if (matched_tf is not None and 1.0 <= matched_tf <= 2.2) else default_tf
    return zone_name, round(final_tf, 2)

# ----------------------------------------------------------------------------
# BƯỚC 1: LỌC FCL 3PL, CÂN BẰNG CA & BEARING ANGLE (<= 45 ĐỘ TIỆN ĐƯỜNG)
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

    # 1. LỌC ĐƠN SIÊU TRƯỜNG SIÊU TRỌNG -> ĐẨY THẲNG POOL FCL 3PL
    max_veh_w = float(pd.to_numeric(df_fleet["MAX_WEIGHT_KG"], errors="coerce").max())
    max_veh_v = float(pd.to_numeric(df_fleet["MAX_VOLUME_M3"], errors="coerce").max())

    is_oversize = (df["TOTAL_WEIGHT_KG"] >= max_veh_w) | (df["TOTAL_VOLUME_M3"] >= max_veh_v)
    fcl_3pl_df = df[is_oversize].copy()
    fcl_3pl_df["FCL_REASON"] = f"Vượt tải xe lớn nhất ({max_veh_w:,.0f} kg / {max_veh_v:,.1f} m³)"
    normal_df = df[~is_oversize].copy().reset_index(drop=True)

    # 2. TÁCH ĐƠN HARDCORE & FLEXIBLE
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

    # 3. POLAR BEARING ANGLE: Góc <= 45 độ so với đơn Hardcore Ca Sáng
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
            "Range Phút (T0=0)": f"({s1_range['start_min']}, {s1_range['end_min']})",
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
            "Range Phút (T0=0)": f"({s2_range['start_min']}, {s2_range['end_min']})",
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
        st.warning(f"🚛 **Phát hiện {len(fcl_df)} đơn Siêu trường siêu trọng** — đã đẩy thẳng sang **Pool Thuê Ngoài FCL 3PL**:")
        st.dataframe(fcl_df[["ORDER_ID", "CUSTOMER_NAME", "LOCATION", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "FCL_REASON"]], use_container_width=True, hide_index=True)

    st.markdown("**📊 Bảng cân bằng tỷ trọng & phân bổ đơn hàng theo ca:**")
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

    out_dir = "output_routing"
    os.makedirs(out_dir, exist_ok=True)
    xlsx_path = os.path.join(out_dir, "STEP1_POOLS_BY_SHIFT.xlsx")
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        result["summary_df"].to_excel(writer, sheet_name="TONG_HOP_CA", index=False)
        p1.to_excel(writer, sheet_name="POOL_CA_1", index=False)
        p2.to_excel(writer, sheet_name="POOL_CA_2", index=False)
        if not fcl_df.empty:
            fcl_df.to_excel(writer, sheet_name="POOL_FCL_3PL", index=False)

    with open(xlsx_path, "rb") as f:
        st.download_button(
            label="⬇️ Tải Output Bước 1 (STEP1_POOLS_BY_SHIFT.xlsx)",
            data=f,
            file_name="STEP1_POOLS_BY_SHIFT.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="dl_step1_pools"
        )


# ----------------------------------------------------------------------------
# BƯỚC 2: K-MEDOIDS + PHA 1 OR-TOOLS (HARDCORE) + PHA 2 INSERTION (FLEXIBLE)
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

def _eval_route_metrics(
    order_indices: list,
    orders_df: pd.DataFrame,
    dist_km: np.ndarray,
    arc_tf: np.ndarray,
    base_spd_kmh: float,
    service_time_min: int,
    horizon_min: int,
    allow_overtime_min: int = 15
):
    """Đánh giá đầy đủ quãng đường, thời gian, lịch trình và Slack Time (Bi - Ti) của một tuyến."""
    if not order_indices:
        return True, 0.0, 0, 999999, 0, []

    nodes = [i + 1 for i in order_indices]
    first_row = orders_df.iloc[order_indices[0]]
    eff_spd_0 = max(12.0, base_spd_kmh / arc_tf[0, nodes[0]])
    t_first = math.ceil((dist_km[0, nodes[0]] / eff_spd_0) * 60.0)
    depart_depot = max(0, int(first_row["TW_START_MIN"]) - t_first)

    curr_time = depart_depot
    prev_node = 0
    total_dist = 0.0
    min_slack = 999999
    total_delay = 0
    stops_detail = []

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

        slack_vi = tw_e - start_svc
        if slack_vi < -allow_overtime_min:
            return False, 0.0, 0, 0, 0, []

        delay_vi = max(0, start_svc - tw_e)
        min_slack = min(min_slack, max(0, slack_vi))
        total_delay += delay_vi

        stops_detail.append({
            "ord_idx": ord_idx,
            "arr_min": start_svc,
            "slack_vi": max(0, slack_vi),
            "delay_vi": delay_vi
        })

        curr_time = start_svc + int(service_time_min)
        prev_node = node_idx

    d_back = dist_km[prev_node, 0]
    total_dist += d_back
    eff_spd_back = max(12.0, base_spd_kmh / arc_tf[prev_node, 0])
    end_arr_min = curr_time + int(math.ceil((d_back / eff_spd_back) * 60.0))

    if end_arr_min > horizon_min + allow_overtime_min:
        return False, 0.0, 0, 0, 0, []

    return True, round(total_dist, 2), end_arr_min, (0 if min_slack == 999999 else min_slack), total_delay, stops_detail

def solve_morning_vrp_two_phase(
    df_morning_orders: pd.DataFrame,
    df_fleet: pd.DataFrame,
    df_warehouse: pd.DataFrame,
    pre_routing_cfg: dict,
    service_time_min: int = 8,
    allow_overtime_min: int = 15,
    penalty_cost: int = 10_000_000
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

    # 1. TÍNH K_OPTIMAL & PHÂN CỤM K-MEDOIDS TOÀN BỘ POOL CA SÁNG
    avg_w = max(1.0, float(fleet["MAX_WEIGHT_KG"].mean()))
    avg_v = max(0.1, float(fleet["MAX_VOLUME_M3"].mean()))
    k_cap = max(orders["TOTAL_WEIGHT_KG"].sum() / avg_w, orders["TOTAL_VOLUME_M3"].sum() / avg_v)

    # K_time tính theo số cụm thời gian thực tế (ước lượng theo tổng thời gian giao hàng / độ dài ca)
    s1_start_min = int(orders["TW_START_MIN"].min()) if num_orders > 0 else 0
    s1_end_min = int(orders["TW_END_MIN"].max()) if num_orders > 0 else 240
    shift_dur_min = max(120, s1_end_min - s1_start_min)
    est_total_min = num_orders * (service_time_min + 12)
    k_time = max(1, math.ceil(est_total_min / (shift_dur_min * 0.85)))

    k_optimal = max(1, min(int(math.ceil(max(k_cap, k_time) * 1.1)), num_vehicles))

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

    dist_orders_only = dist_km[1:, 1:]
    cluster_labels = run_kmedoids_precomputed(dist_orders_only, k_optimal)
    orders["CLUSTER_ID"] = [int(c) for c in cluster_labels]

    # Gán xe lý tưởng ưu tiên theo vùng (Nội thành cũ -> Xe máy/Van nhỏ; Nội thành mới -> Xe máy + Van + Tải nhẹ; Đi tỉnh -> Xe tải)
    def get_ranked_vehicles_for_zone(zone_name: str, req_w: float, req_v: float, req_d: float) -> list:
        z_low = zone_name.lower()
        candidates = []
        for v_idx in range(num_vehicles):
            mw = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"])
            mv = float(fleet.loc[v_idx, "MAX_VOLUME_M3"])
            md = float(fleet.loc[v_idx, "MAX_DISTANCE"])
            if mw >= req_w and mv >= req_v and md >= req_d:
                t_name = str(fleet.loc[v_idx, "TRUCK"]).lower()
                is_bike_or_van = ("máy" in t_name) or ("bike" in t_name) or ("van" in t_name) or (mw <= 800)
                if "cũ" in z_low:
                    zone_bonus = 0 if is_bike_or_van else 1
                elif "tỉnh" in z_low:
                    zone_bonus = 0 if not is_bike_or_van else 1
                else:
                    zone_bonus = 0 if is_bike_or_van else 0
                candidates.append((zone_bonus, mw, float(fleet.loc[v_idx, "FIXED_COST"]), v_idx))
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        return [c[3] for c in candidates]

    cluster_ideal_str = {}
    for cid, grp in orders.groupby("CLUSTER_ID"):
        dom_zone = grp["AREA_ZONE"].mode().iloc[0]
        ranked_v = get_ranked_vehicles_for_zone(dom_zone, grp["TOTAL_WEIGHT_KG"].max(), grp["TOTAL_VOLUME_M3"].max(), 10.0)
        top_ids = [str(fleet.loc[v, "ID_VEHICLE"]) for v in ranked_v[:4]]
        cluster_ideal_str[cid] = ", ".join(top_ids) if top_ids else "Tất cả đội xe"
    orders["IDEAL_VEHICLE_IDS"] = orders["CLUSTER_ID"].map(cluster_ideal_str)

    # ========================================================================
    # PHA 1: GIẢI TUYẾN CƠ SỞ CHO ĐƠN HARDCORE BẰNG GOOGLE OR-TOOLS (SAVINGS + 2-OPT)
    # ========================================================================
    hard_indices = orders.index[orders["IS_HARD_TW"]].tolist()
    flex_indices = orders.index[~orders["IS_HARD_TW"]].tolist()

    # Sắp xếp đơn Flexible theo góc phương vị (Bearing Angle) tiện đường để chèn ở Pha 2
    if "MIN_BEARING_DIFF" in orders.columns:
        flex_indices.sort(key=lambda idx: (float(orders.loc[idx, "MIN_BEARING_DIFF"]), -float(orders.loc[idx, "TOTAL_WEIGHT_KG"])))

    active_routes = []  # list of dict: {"v_idx": int, "order_indices": list}
    used_vehicles = set()
    unassigned_orders = []

    if hard_indices:
        n_hard = len(hard_indices)
        h_nodes = n_hard + 1
        h_map = [0] + [idx + 1 for idx in hard_indices]

        manager = pywrapcp.RoutingIndexManager(h_nodes, num_vehicles, 0)
        routing = pywrapcp.RoutingModel(manager)

        def h_dist_cb(from_i, to_i):
            fn = h_map[manager.IndexToNode(from_i)]
            tn = h_map[manager.IndexToNode(to_i)]
            return int(round(dist_km[fn, tn] * 1000))

        h_dist_idx = routing.RegisterTransitCallback(h_dist_cb)
        routing.SetArcCostEvaluatorOfAllVehicles(h_dist_idx)

        for v_idx in range(num_vehicles):
            routing.SetFixedCostOfVehicle(int(fleet.loc[v_idx, "FIXED_COST"]), v_idx)

        max_d_m = [int(round(float(d) * 1000)) for d in fleet["MAX_DISTANCE"]]
        routing.AddDimensionWithVehicleCapacity(h_dist_idx, 0, max_d_m, True, "Distance")

        h_w = [0] + [int(round(float(orders.loc[idx, "TOTAL_WEIGHT_KG"]) * 100)) for idx in hard_indices]
        h_v = [0] + [int(round(float(orders.loc[idx, "TOTAL_VOLUME_M3"]) * 10000)) for idx in hard_indices]
        w_cb = routing.RegisterUnaryTransitCallback(lambda idx: h_w[manager.IndexToNode(idx)])
        v_cb = routing.RegisterUnaryTransitCallback(lambda idx: h_v[manager.IndexToNode(idx)])

        routing.AddDimensionWithVehicleCapacity(w_cb, 0, [int(round(float(w) * 100)) for w in fleet["MAX_WEIGHT_KG"]], True, "Weight")
        routing.AddDimensionWithVehicleCapacity(v_cb, 0, [int(round(float(v) * 10000)) for v in fleet["MAX_VOLUME_M3"]], True, "Volume")

        for local_i in range(n_hard):
            routing.AddDisjunction([manager.NodeToIndex(local_i + 1)], int(penalty_cost))

        h_time_cbs = []
        for v_idx in range(num_vehicles):
            vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
            spd = max(12.0, speed_lookup.get(vid, 32.0))

            def make_ht_cb(s):
                def t_cb(fi, ti):
                    fn = h_map[manager.IndexToNode(fi)]
                    tn = h_map[manager.IndexToNode(ti)]
                    eff = max(12.0, s / arc_tf[fn, tn])
                    tm = int(math.ceil((dist_km[fn, tn] / eff) * 60.0))
                    sm = int(service_time_min) if fn != 0 else 0
                    return tm + sm
                return t_cb

            h_time_cbs.append(routing.RegisterTransitCallback(make_ht_cb(spd)))

        horizon_h = s1_end_min + allow_overtime_min
        routing.AddDimensionWithVehicleTransits(h_time_cbs, horizon_h, horizon_h, False, "Time")
        t_dim = routing.GetDimensionOrDie("Time")

        for local_i, ord_idx in enumerate(hard_indices):
            r_idx = manager.NodeToIndex(local_i + 1)
            tw_s = int(orders.loc[ord_idx, "TW_START_MIN"])
            tw_e = int(orders.loc[ord_idx, "TW_END_MIN"])
            t_dim.CumulVar(r_idx).SetRange(max(0, tw_s), max(tw_s + 15, tw_e + allow_overtime_min))

        for v_idx in range(num_vehicles):
            t_dim.CumulVar(routing.Start(v_idx)).SetRange(0, horizon_h)
            t_dim.CumulVar(routing.End(v_idx)).SetRange(0, horizon_h)

        sp = pywrapcp.DefaultRoutingSearchParameters()
        sp.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.SAVINGS
        sp.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GREEDY_DESCENT
        sp.time_limit.FromSeconds(5)

        sol = routing.SolveWithParameters(sp)
        if sol:
            for local_i, ord_idx in enumerate(hard_indices):
                r_idx = manager.NodeToIndex(local_i + 1)
                if sol.Value(routing.NextVar(r_idx)) == r_idx:
                    unassigned_orders.append((ord_idx, "Đơn Hardcore quá ngặt nghèo khung giờ / quãng đường"))

            raw_hard_routes = []
            for v_idx in range(num_vehicles):
                idx = routing.Start(v_idx)
                seq = []
                while not routing.IsEnd(idx):
                    n_local = manager.IndexToNode(idx)
                    if n_local > 0:
                        seq.append(hard_indices[n_local - 1])
                    idx = sol.Value(routing.NextVar(idx))
                if seq:
                    raw_hard_routes.append(seq)

            # Gán xe nhỏ nhất khả thi (ưu tiên xe máy/van cho nội thành cũ) theo thứ tự tuyến gấp nhất
            for seq in raw_hard_routes:
                tot_w = sum(float(orders.loc[i, "TOTAL_WEIGHT_KG"]) for i in seq)
                tot_v = sum(float(orders.loc[i, "TOTAL_VOLUME_M3"]) for i in seq)
                dom_z = orders.loc[seq, "AREA_ZONE"].mode().iloc[0]
                ranked_vehs = get_ranked_vehicles_for_zone(dom_z, tot_w, tot_v, 5.0)
                chosen_v = None
                for cand_v in ranked_vehs:
                    if cand_v not in used_vehicles:
                        vid = str(fleet.loc[cand_v, "ID_VEHICLE"])
                        spd = max(12.0, speed_lookup.get(vid, 32.0))
                        ok, dist_r, _, _, _, _ = _eval_route_metrics(
                            seq, orders, dist_km, arc_tf, spd, service_time_min, s1_end_min, allow_overtime_min
                        )
                        if ok and dist_r <= float(fleet.loc[cand_v, "MAX_DISTANCE"]):
                            chosen_v = cand_v
                            break
                if chosen_v is not None:
                    used_vehicles.add(chosen_v)
                    active_routes.append({"v_idx": chosen_v, "order_indices": seq})
                else:
                    for oi in seq:
                        unassigned_orders.append((oi, "Không đủ xe nhà phù hợp khung giờ Hardcore"))
        else:
            for oi in hard_indices:
                unassigned_orders.append((oi, "Không tìm thấy lịch trình Hardcore khả thi"))

    # ========================================================================
    # PHA 2: BEST-FIT INSERTION ĐƠN FLEXIBLE VÀO XE ĐANG CHẠY & MỞ THÊM XE RẢNH (XE MÁY/VAN)
    # ========================================================================
    for ord_idx in flex_indices:
        w_i = float(orders.loc[ord_idx, "TOTAL_WEIGHT_KG"])
        v_i = float(orders.loc[ord_idx, "TOTAL_VOLUME_M3"])

        best_route_pos = None
        best_extra_km = float("inf")

        # 2A. Thử chèn vào các xe đang có tuyến (lấp đầy tới 95% tải/quãng đường/thời gian)
        for r_idx, r_obj in enumerate(active_routes):
            v_idx = r_obj["v_idx"]
            cur_seq = r_obj["order_indices"]
            max_w = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"]) * 0.95
            max_v = float(fleet.loc[v_idx, "MAX_VOLUME_M3"]) * 0.95
            max_d = float(fleet.loc[v_idx, "MAX_DISTANCE"]) * 0.95

            cur_w = sum(float(orders.loc[x, "TOTAL_WEIGHT_KG"]) for x in cur_seq)
            cur_v = sum(float(orders.loc[x, "TOTAL_VOLUME_M3"]) for x in cur_seq)
            if cur_w + w_i > max_w or cur_v + v_i > max_v:
                continue

            vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
            spd = max(12.0, speed_lookup.get(vid, 32.0))
            _, base_d, _, _, _, _ = _eval_route_metrics(
                cur_seq, orders, dist_km, arc_tf, spd, service_time_min, s1_end_min, allow_overtime_min
            )

            for pos in range(len(cur_seq) + 1):
                cand_seq = cur_seq[:pos] + [ord_idx] + cur_seq[pos:]
                ok, cand_d, _, _, _, _ = _eval_route_metrics(
                    cand_seq, orders, dist_km, arc_tf, spd, service_time_min, s1_end_min, allow_overtime_min
                )
                if ok and cand_d <= max_d:
                    extra_km = cand_d - base_d
                    if extra_km < best_extra_km:
                        best_extra_km = extra_km
                        best_route_pos = (r_idx, cand_seq)

        if best_route_pos is not None:
            r_idx, new_seq = best_route_pos
            active_routes[r_idx]["order_indices"] = new_seq
            continue

        # 2B. Nếu các xe đang chạy đã đầy -> Mở thêm xe rảnh trong kho (ưu tiên xe máy / xe nhỏ nhất!)
        dom_z = str(orders.loc[ord_idx, "AREA_ZONE"])
        rt_d = dist_km[0, ord_idx + 1] * 2.0
        ranked_idle = get_ranked_vehicles_for_zone(dom_z, w_i, v_i, rt_d)
        opened_new = False
        for cand_v in ranked_idle:
            if cand_v in used_vehicles:
                continue
            vid = str(fleet.loc[cand_v, "ID_VEHICLE"])
            spd = max(12.0, speed_lookup.get(vid, 32.0))
            ok, cand_d, _, _, _, _ = _eval_route_metrics(
                [ord_idx], orders, dist_km, arc_tf, spd, service_time_min, s1_end_min, allow_overtime_min
            )
            if ok and cand_d <= float(fleet.loc[cand_v, "MAX_DISTANCE"]):
                used_vehicles.add(cand_v)
                active_routes.append({"v_idx": cand_v, "order_indices": [ord_idx]})
                opened_new = True
                break

        if not opened_new:
            unassigned_orders.append((ord_idx, "Đã huy động hết đội xe nhà / Vượt Max Distance xe"))

    # ========================================================================
    # 3. TỔNG HỢP BẢNG KẾT QUẢ CHI TIẾT
    # ========================================================================
    routes_summary = []
    route_stops_detail = []
    dropped_orders = []

    for ord_idx, reason in unassigned_orders:
        row_dict = orders.iloc[ord_idx].to_dict()
        row_dict["DROP_REASON"] = reason
        dropped_orders.append(row_dict)

    for r_obj in active_routes:
        v_idx = r_obj["v_idx"]
        seq = r_obj["order_indices"]
        vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
        truck_name = str(fleet.loc[v_idx, "TRUCK"])
        max_w = float(fleet.loc[v_idx, "MAX_WEIGHT_KG"])
        max_v = float(fleet.loc[v_idx, "MAX_VOLUME_M3"])
        max_d = float(fleet.loc[v_idx, "MAX_DISTANCE"])
        fix_c = float(fleet.loc[v_idx, "FIXED_COST"])
        var_c = float(fleet.loc[v_idx, "VARIABLE_COST"])
        spd = max(12.0, speed_lookup.get(vid, 32.0))

        _, tot_dist, end_arr, rep_slack, tot_delay, stops_eval = _eval_route_metrics(
            seq, orders, dist_km, arc_tf, spd, service_time_min, s1_end_min, allow_overtime_min
        )

        tot_w = 0.0
        tot_v = 0.0
        stop_ids = [depot_name]

        for stop_seq, st_info in enumerate(stops_eval, start=1):
            oi = st_info["ord_idx"]
            ord_row = orders.iloc[oi]
            w_i = float(ord_row["TOTAL_WEIGHT_KG"])
            v_i = float(ord_row["TOTAL_VOLUME_M3"])
            tw_s = int(ord_row["TW_START_MIN"])
            tw_e = int(ord_row["TW_END_MIN"])

            tot_w += w_i
            tot_v += v_i
            stop_ids.append(str(ord_row["ORDER_ID"]))

            route_stops_detail.append({
                "Mã Xe": vid,
                "Loại Xe": truck_name,
                "Thứ Tự Điểm": stop_seq,
                "Mã Đơn": ord_row["ORDER_ID"],
                "Loại Đơn": ord_row["ORDER_SOURCE"],
                "Cụm K-Medoids": int(ord_row["CLUSTER_ID"]),
                "Khu Vực": ord_row["AREA_ZONE"],
                "Khách Hàng": ord_row["CUSTOMER_NAME"],
                "Địa Chỉ": ord_row["LOCATION"],
                "Khung Giờ (Ai, Bi)": f"({tw_s}, {tw_e})",
                "Giờ Đến Ti (Phút)": st_info["arr_min"],
                "Slack Time (Bi - Ti)": st_info["slack_vi"],
                "Độ Trễ (Phút)": st_info["delay_vi"],
                "Trọng Lượng (kg)": w_i,
                "Thể Tích (m³)": v_i
            })

        tot_cost = round(fix_c + tot_dist * var_c, 0)
        stop_ids.append(depot_name)

        routes_summary.append({
            "Mã Xe": vid,
            "Loại Xe": truck_name,
            "Số Điểm Giao": len(seq),
            "Lộ Trình Chi Tiết": " -> ".join(stop_ids),
            "Quãng Đường (km)": tot_dist,
            "Giới Hạn Max Dist (km)": max_d,
            "% Quãng Đường": round((tot_dist / max_d) * 100, 1) if max_d > 0 else 0,
            "Tải Trọng (kg)": round(tot_w, 1),
            "% Lấp Đầy Tải": round((tot_w / max_w) * 100, 1) if max_w > 0 else 0,
            "Thể Tích (m³)": round(tot_v, 3),
            "% Lấp Đầy Thể Tích": round((tot_v / max_v) * 100, 1) if max_v > 0 else 0,
            "Slack Đại Diện Tuyến (Phút)": rep_slack,
            "Giờ Về Kho (Phút từ T0)": end_arr,
            "Chi Phí Tuyến (VNĐ)": tot_cost
        })

    return {
        "solved": True,
        "k_info": {"k_cap": round(k_cap, 2), "k_time": int(k_time), "k_optimal": k_optimal},
        "orders_clustered": orders,
        "routes_summary_df": pd.DataFrame(routes_summary),
        "route_stops_df": pd.DataFrame(route_stops_detail),
        "dropped_orders_df": pd.DataFrame(dropped_orders)
    }

def render_step2_morning_routing(df_fleet: pd.DataFrame, df_warehouse: pd.DataFrame, pre_routing_cfg: dict):
    st.subheader("2️⃣ Bước 2: Định Tuyến 2 Pha (Pha 1: Hardcore OR-Tools ➡️ Pha 2: Insertion Flexible)")

    if "m3_shift_pools" not in st.session_state:
        st.warning("⚠️ Vui lòng hoàn tất Bước 1 phía trên trước.")
        return

    shift_pools = st.session_state["m3_shift_pools"]
    df_morning = shift_pools["pool_shift_1"].copy()
    s1_name = shift_pools["shift_1_name"]

    c1, c2, c3 = st.columns(3)
    service_time = c1.number_input("⏱️ Thời gian bốc dỡ mỗi điểm (phút):", min_value=1, max_value=60, value=8, key="m3_svc_time")
    allow_ot = c2.number_input("⏳ Thời gian thương lượng về muộn cho phép (phút):", min_value=0, max_value=60, value=15, key="m3_allow_ot")
    c3.metric(f"📦 Quy mô {s1_name}", f"{len(df_morning)} đơn | {len(df_fleet)} xe sẵn sàng")

    if st.button(f"🚀 Chạy Tối Ưu 2 Pha {s1_name} (Ưu Tiên Xe Máy/Van Nội Đô)", type="primary", key="btn_run_morning_vrp"):
        with st.spinner("Đang chạy Pha 1 (Hardcore OR-Tools) & Pha 2 (Best-Fit Insertion Flexible)..."):
            vrp_res = solve_morning_vrp_two_phase(
                df_morning_orders=df_morning,
                df_fleet=df_fleet,
                df_warehouse=df_warehouse,
                pre_routing_cfg=pre_routing_cfg,
                service_time_min=int(service_time),
                allow_overtime_min=int(allow_ot)
            )
            st.session_state["m3_morning_vrp_result"] = vrp_res

    if "m3_morning_vrp_result" in st.session_state:
        res = st.session_state["m3_morning_vrp_result"]
        k_info = res["k_info"]
        df_routes = res["routes_summary_df"]
        df_stops = res["route_stops_df"]
        df_dropped = res["dropped_orders_df"]

        st.info(
            f"📐 **Phân cụm K-Medoids:** `K_capacity = {k_info['k_cap']}` | `K_time = {k_info['k_time']}` "
            f"➡️ **`K_optimal = {k_info['k_optimal']}` cụm**"
        )

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("🚚 Xe Nhà Xuất Phát", f"{len(df_routes)} / {len(df_fleet)} xe")
        k2.metric("✅ Đơn Xe Nhà Giao", f"{len(df_stops)} / {len(df_morning)} đơn")
        k3.metric("🛣️ Tổng Quãng Đường", f"{df_routes['Quãng Đường (km)'].sum():,.1f} km" if not df_routes.empty else "0 km")
        k4.metric("💰 Tổng Chi Phí Tuyến", f"{df_routes['Chi Phí Tuyến (VNĐ)'].sum():,.0f} đ" if not df_routes.empty else "0 đ")

        st.markdown("#### 1. Bảng Phân Cụm K-Medoids, Vùng Địa Lý & Nhóm Xe Lý Tưởng (Ưu Tiên Xe Nhỏ Nội Đô)")
        st.dataframe(
            res["orders_clustered"][["ORDER_ID", "ORDER_SOURCE", "AREA_ZONE", "TRAFFIC_FACTOR", "CLUSTER_ID", "IDEAL_VEHICLE_IDS", "TW_START_MIN", "TW_END_MIN", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3"]],
            use_container_width=True,
            hide_index=True
        )

        st.markdown("#### 2. Tổng Hợp Lộ Trình Đội Xe Nhà (Đã Ghép Đủ Cả Đơn Hardcore & Flexible)")
        if not df_routes.empty:
            st.dataframe(df_routes, use_container_width=True, hide_index=True)

        st.markdown("#### 3. Chi Tiết Điểm Giao & Slack Time ($B_i - T_i$) Từng Chặng")
        if not df_stops.empty:
            st.dataframe(df_stops, use_container_width=True, hide_index=True)

        if not df_dropped.empty:
            st.warning(f"📦 **Pool 3PL Giao Hàng Tiết Kiệm ({len(df_dropped)} đơn):**")
            st.dataframe(df_dropped[["ORDER_ID", "CUSTOMER_NAME", "LOCATION", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "DROP_REASON"]], use_container_width=True, hide_index=True)
        else:
            st.success("🎉 100% đơn hàng Ca Sáng đã được phục vụ trọn vẹn bằng đội xe nhà!")

        out_dir = "output_routing"
        os.makedirs(out_dir, exist_ok=True)
        xlsx_path = os.path.join(out_dir, "STEP2_MORNING_VRP_RESULT.xlsx")
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            df_routes.to_excel(writer, sheet_name="TONG_HOP_TUYEN_XE", index=False)
            df_stops.to_excel(writer, sheet_name="CHI_TIET_DIEM_GIAO", index=False)
            res["orders_clustered"].to_excel(writer, sheet_name="PHAN_CUM_KMEDOIDS", index=False)
            if not df_dropped.empty:
                df_dropped.to_excel(writer, sheet_name="POOL_3PL_GHTK", index=False)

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

    render_step1_shift_allocation(df_orders, df_fleet, df_warehouse, pre_routing_cfg)
    st.divider()

    render_step2_morning_routing(df_fleet, df_warehouse, pre_routing_cfg)
    st.divider()
