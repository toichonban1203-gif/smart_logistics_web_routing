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
# KẾT HỢP TƯ DUY NGHIỆP VỤ (BEARING ANGLE + K-MEDOIDS + CẮT LÁT) & OR-TOOLS
# ============================================================================

# ----------------------------------------------------------------------------
# CÁC HÀM TIỆN ÍCH ĐỊA LÝ, GÓC PHƯƠNG VỊ & PHÂN LOẠI ZONE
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
    if traffic_matrix:
        for row in traffic_matrix:
            ward = str(row.get("WARD", "")).strip().lower()
            area = str(row.get("AREA", "")).strip()
            t_val = float(row.get("T2_CA1", 1.2) or 1.2)
            if ward and ward in addr_low:
                return area, t_val

    old_inner = ["hoàn kiếm", "ba đình", "đống đa", "hai bà trưng", "phố cổ", "hàng "]
    new_inner = ["cầu giấy", "thanh xuân", "tây hồ", "nam từ liêm", "bắc từ liêm", "hoàng mai", "long biên", "hà đông"]
    suburban  = ["đông anh", "gia lâm", "thanh trì", "hoài đức", "đan phượng", "thạch thất", "quốc oai", "sóc sơn", "mê linh", "chương mỹ", "thường tín", "phú xuyên", "tây phương", "sơn tây"]

    if any(k in addr_low for k in old_inner):
        return "Nội thành cũ", 1.45
    if any(k in addr_low for k in new_inner):
        return "Nội thành mới", 1.25
    if any(k in addr_low for k in suburban):
        return "Ngoại thành", 1.15
    if "hà nội" in addr_low:
        return "Nội thành mới", 1.25
    return "Tỉnh lẻ", 1.05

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

    # Phân loại Zone & Hệ số tắc đường điểm cho Fact Table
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

    # Tỷ trọng ngược lại cho đơn Flexible
    pct_flex_s1 = pct_hard_s2
    pct_flex_s2 = pct_hard_s1
    n_flex_s1 = int(round(len(flex_df) * pct_flex_s1))

    # 3. POLAR BEARING ANGLE: Góc <= 45 độ so với đơn Hardcore Ca Sáng -> Đánh dấu "Tiện đường"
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

    # Ưu tiên đơn tiện đường (<= 45 độ), sau đó xếp theo góc lệch nhỏ nhất -> chạm đúng n_flex_s1 thì ngưng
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
# BƯỚC 2: K-MEDOIDS (K_OPTIMAL) + CẮT LÁT QUÁ TẢI + GOOGLE OR-TOOLS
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

def compute_k_optimal(df_pool: pd.DataFrame, df_fleet: pd.DataFrame) -> dict:
    num_vehicles = len(df_fleet)
    if df_pool.empty:
        return {"k_cap": 1, "k_time": 1, "k_optimal": 1}

    avg_veh_w = max(1.0, float(df_fleet["MAX_WEIGHT_KG"].mean()))
    avg_veh_v = max(0.1, float(df_fleet["MAX_VOLUME_M3"].mean()))

    k_cap_w = df_pool["TOTAL_WEIGHT_KG"].sum() / avg_veh_w
    k_cap_v = df_pool["TOTAL_VOLUME_M3"].sum() / avg_veh_v
    k_cap = max(k_cap_w, k_cap_v)

    hard_sub = df_pool[df_pool["IS_HARD_TW"]]
    events = []
    for _, r in hard_sub.iterrows():
        events.append((int(r["TW_START_MIN"]), 1))
        events.append((int(r["TW_END_MIN"]), -1))
    events.sort(key=lambda x: (x[0], x[1]))

    curr_overlap, max_overlap = 0, 1
    for _, delta in events:
        curr_overlap += delta
        max_overlap = max(max_overlap, curr_overlap)

    k_time = max_overlap
    raw_k = math.ceil(max(k_cap, k_time) * 1.1)
    k_opt = max(1, min(int(raw_k), num_vehicles))

    return {
        "k_cap": round(k_cap, 2),
        "k_time": int(k_time),
        "k_optimal": k_opt
    }

def cluster_and_slice_kmedoids(df_pool: pd.DataFrame, df_fleet: pd.DataFrame, depot_lat: float, depot_lng: float) -> tuple:
    df = df_pool.copy().reset_index(drop=True)
    n = len(df)
    k_info = compute_k_optimal(df, df_fleet)
    k_opt = k_info["k_optimal"]

    if n == 0:
        df["CLUSTER_ID"] = []
        df["CLUSTER_ZONE"] = []
        df["IDEAL_VEHICLE_IDS"] = []
        df["ALLOWED_VEHICLE_INDICES"] = []
        return df, k_info

    # Ma trận khoảng cách thực tế giữa các đơn
    dist_orders = np.zeros((n, n), dtype=float)
    for i in range(n):
        for j in range(i + 1, n):
            d = haversine_km(df.loc[i, "LAT"], df.loc[i, "LNG"], df.loc[j, "LAT"], df.loc[j, "LNG"])
            dist_orders[i, j] = d
            dist_orders[j, i] = d

    labels = run_kmedoids_precomputed(dist_orders, k_opt)
    df["CLUSTER_ID"] = [int(x) for x in labels]

    # Cắt lát các cụm quá tải (A > B) bằng K-Medoids k=2 đệ quy
    fleet_sorted = df_fleet.copy().reset_index(drop=True)
    fleet_sorted["VEH_IDX"] = list(range(len(fleet_sorted)))

    def get_zone_ideal_fleet(zone_name: str) -> pd.DataFrame:
        z_low = zone_name.lower()
        if "cũ" in z_low:
            # Nội thành cũ (phố cổ): ưu tiên xe nhỏ (<= 1500 kg)
            sub = fleet_sorted[fleet_sorted["MAX_WEIGHT_KG"] <= 1500]
            return sub if not sub.empty else fleet_sorted.nsmallest(max(1, len(fleet_sorted) // 2), "MAX_WEIGHT_KG")
        elif "tỉnh" in z_low:
            # Đi tỉnh: ưu tiên xe tải lớn
            sub = fleet_sorted[fleet_sorted["MAX_WEIGHT_KG"] >= 1500]
            return sub if not sub.empty else fleet_sorted.nlargest(max(1, len(fleet_sorted) // 2), "MAX_WEIGHT_KG")
        else:
            # Nội thành mới / Ngoại thành: xe tầm trung trở lên
            sub = fleet_sorted[fleet_sorted["MAX_WEIGHT_KG"] >= 1000]
            return sub if not sub.empty else fleet_sorted

    next_cid = int(df["CLUSTER_ID"].max()) + 1
    for _ in range(5):
        split_happened = False
        for cid in sorted(df["CLUSTER_ID"].unique()):
            idxs = df.index[df["CLUSTER_ID"] == cid].tolist()
            if len(idxs) <= 1:
                continue
            sub_df = df.loc[idxs]
            dom_zone = sub_df["AREA_ZONE"].mode().iloc[0]
            ideal_vehs = get_zone_ideal_fleet(dom_zone)
            cap_b_w = float(ideal_vehs["MAX_WEIGHT_KG"].max())
            cap_b_v = float(ideal_vehs["MAX_VOLUME_M3"].max())

            tot_a_w = float(sub_df["TOTAL_WEIGHT_KG"].sum())
            tot_a_v = float(sub_df["TOTAL_VOLUME_M3"].sum())

            if tot_a_w > cap_b_w or tot_a_v > cap_b_v:
                sub_dist = dist_orders[np.ix_(idxs, idxs)]
                sub_labels = run_kmedoids_precomputed(sub_dist, 2, seed=42 + cid)
                if len(set(sub_labels)) > 1:
                    for local_i, global_i in enumerate(idxs):
                        if sub_labels[local_i] == 1:
                            df.at[global_i, "CLUSTER_ID"] = next_cid
                    next_cid += 1
                    split_happened = True
        if not split_happened:
            break

    # Chuẩn hóa lại mã cụm 0, 1, 2... và gán xe lý tưởng cho từng cụm
    unique_cids = sorted(df["CLUSTER_ID"].unique())
    cid_map = {old_c: new_c for new_c, old_c in enumerate(unique_cids)}
    df["CLUSTER_ID"] = df["CLUSTER_ID"].map(cid_map)

    cluster_zone_map = {}
    cluster_vehs_map = {}
    cluster_ids_str_map = {}

    for cid, grp in df.groupby("CLUSTER_ID"):
        dom_zone = grp["AREA_ZONE"].mode().iloc[0]
        tot_w = float(grp["TOTAL_WEIGHT_KG"].sum())
        tot_v = float(grp["TOTAL_VOLUME_M3"].sum())
        max_rt = max(haversine_km(depot_lat, depot_lng, r["LAT"], r["LNG"]) * 2.0 for _, r in grp.iterrows())

        ideal_pool = get_zone_ideal_fleet(dom_zone)
        fit_vehs = ideal_pool[
            (ideal_pool["MAX_WEIGHT_KG"] >= tot_w) &
            (ideal_pool["MAX_VOLUME_M3"] >= tot_v) &
            (ideal_pool["MAX_DISTANCE"] >= max_rt)
        ]
        if fit_vehs.empty:
            fit_vehs = fleet_sorted[
                (fleet_sorted["MAX_WEIGHT_KG"] >= grp["TOTAL_WEIGHT_KG"].max()) &
                (fleet_sorted["MAX_VOLUME_M3"] >= grp["TOTAL_VOLUME_M3"].max())
            ]
        if fit_vehs.empty:
            fit_vehs = fleet_sorted

        cluster_zone_map[cid] = dom_zone
        cluster_vehs_map[cid] = [int(x) for x in fit_vehs["VEH_IDX"].tolist()]
        cluster_ids_str_map[cid] = ", ".join(fit_vehs["ID_VEHICLE"].astype(str).tolist())

    df["CLUSTER_ZONE"] = df["CLUSTER_ID"].map(cluster_zone_map)
    df["ALLOWED_VEHICLE_INDICES"] = df["CLUSTER_ID"].map(cluster_vehs_map)
    df["IDEAL_VEHICLE_IDS"] = df["CLUSTER_ID"].map(cluster_ids_str_map)
    return df, k_info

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

    orders_clustered, k_info = cluster_and_slice_kmedoids(df_morning_orders, fleet, depot_lat, depot_lng)
    num_orders = len(orders_clustered)
    num_vehicles = len(fleet)
    num_nodes = num_orders + 1

    node_lats = [depot_lat] + orders_clustered["LAT"].tolist()
    node_lngs = [depot_lng] + orders_clustered["LNG"].tolist()
    node_tf   = [1.2] + orders_clustered["TRAFFIC_FACTOR"].tolist()

    # Ma trận khoảng cách (m) & ma trận hệ số cung đường (k_i + k_j)/2
    dist_matrix_m = np.zeros((num_nodes, num_nodes), dtype=int)
    arc_traffic_matrix = np.ones((num_nodes, num_nodes), dtype=float)
    for i in range(num_nodes):
        for j in range(num_nodes):
            if i != j:
                km = haversine_km(node_lats[i], node_lngs[i], node_lats[j], node_lngs[j])
                dist_matrix_m[i, j] = int(round(km * 1000))
                arc_traffic_matrix[i, j] = (node_tf[i] + node_tf[j]) / 2.0

    speed_matrix = pre_routing_cfg.get("fleet_speed_matrix", [])
    speed_lookup = {str(r["ID_VEHICLE"]): float(r.get("SPD_CORE", 30.0)) for r in speed_matrix}

    manager = pywrapcp.RoutingIndexManager(num_nodes, num_vehicles, 0)
    routing = pywrapcp.RoutingModel(manager)

    # Khóa luật địa bàn K-Medoids an toàn bằng Cost Evaluator theo từng xe (tránh lỗi SWIG SetValues)
    FORBIDDEN_ARC_PENALTY = 500_000_000
    for v_idx in range(num_vehicles):
        allowed_nodes = {0}
        for o_idx in range(num_orders):
            if v_idx in orders_clustered.loc[o_idx, "ALLOWED_VEHICLE_INDICES"]:
                allowed_nodes.add(o_idx + 1)

        var_cost_per_m = float(fleet.loc[v_idx, "VARIABLE_COST"]) / 1000.0

        def make_veh_cost_cb(allowed_set, rate_m):
            def cost_cb(from_index, to_index):
                from_node = manager.IndexToNode(from_index)
                to_node = manager.IndexToNode(to_index)
                if to_node not in allowed_set or from_node not in allowed_set:
                    return FORBIDDEN_ARC_PENALTY
                return int(round(dist_matrix_m[from_node, to_node] * rate_m))
            return cost_cb

        cb_cost_idx = routing.RegisterTransitCallback(make_veh_cost_cb(allowed_nodes, var_cost_per_m))
        routing.SetArcCostEvaluatorOfVehicle(cb_cost_idx, v_idx)
        routing.SetFixedCostOfVehicle(int(fleet.loc[v_idx, "FIXED_COST"]), v_idx)

    # Ràng buộc Quãng đường tối đa
    def dist_only_cb(from_index, to_index):
        return int(dist_matrix_m[manager.IndexToNode(from_index), manager.IndexToNode(to_index)])

    dist_cb_idx = routing.RegisterTransitCallback(dist_only_cb)
    max_dist_caps_m = [int(round(float(d) * 1000)) for d in fleet["MAX_DISTANCE"]]
    routing.AddDimensionWithVehicleCapacity(dist_cb_idx, 0, max_dist_caps_m, True, "Distance")

    # Ràng buộc Trọng tải & Thể tích
    weights_g = [0] + [int(round(float(w) * 100)) for w in orders_clustered["TOTAL_WEIGHT_KG"]]
    volumes_cm3 = [0] + [int(round(float(v) * 10000)) for v in orders_clustered["TOTAL_VOLUME_M3"]]

    weight_cb_idx = routing.RegisterUnaryTransitCallback(lambda idx: weights_g[manager.IndexToNode(idx)])
    volume_cb_idx = routing.RegisterUnaryTransitCallback(lambda idx: volumes_cm3[manager.IndexToNode(idx)])

    cap_weights_g = [int(round(float(w) * 100)) for w in fleet["MAX_WEIGHT_KG"]]
    cap_volumes_cm3 = [int(round(float(v) * 10000)) for v in fleet["MAX_VOLUME_M3"]]

    routing.AddDimensionWithVehicleCapacity(weight_cb_idx, 0, cap_weights_g, True, "WeightCapacity")
    routing.AddDimensionWithVehicleCapacity(volume_cb_idx, 0, cap_volumes_cm3, True, "VolumeCapacity")

    # Disjunction: đơn quá xa/ngặt nghèo tự động đẩy ra Pool 3PL Giao Hàng Tiết Kiệm
    for o_idx in range(num_orders):
        routing.AddDisjunction([manager.NodeToIndex(o_idx + 1)], int(penalty_cost))

    # TimeDimension sử dụng hệ số kẹt xe cung đường (k_i + k_j)/2
    s1_end_min = int(orders_clustered["TW_END_MIN"].max()) if num_orders > 0 else 240
    horizon_min = max(s1_end_min + 120, 480)
    max_slack_min = 90

    time_cbs = []
    for v_idx in range(num_vehicles):
        vid = str(fleet.loc[v_idx, "ID_VEHICLE"])
        base_spd = max(10.0, speed_lookup.get(vid, 30.0))

        def make_time_cb(spd):
            def t_cb(from_index, to_index):
                f_node = manager.IndexToNode(from_index)
                t_node = manager.IndexToNode(to_index)
                d_km = dist_matrix_m[f_node, t_node] / 1000.0
                tf = arc_traffic_matrix[f_node, t_node]
                eff_spd = max(8.0, spd / tf)
                travel_m = int(math.ceil((d_km / eff_spd) * 60.0))
                svc_m = int(service_time_min) if f_node != 0 else 0
                return travel_m + svc_m
            return t_cb

        time_cbs.append(routing.RegisterTransitCallback(make_time_cb(base_spd)))

    routing.AddDimensionWithVehicleTransits(time_cbs, max_slack_min, horizon_min, False, "Time")
    time_dim = routing.GetDimensionOrDie("Time")

    for o_idx in range(num_orders):
        r_idx = manager.NodeToIndex(o_idx + 1)
        tw_s = int(orders_clustered.loc[o_idx, "TW_START_MIN"])
        tw_e = int(orders_clustered.loc[o_idx, "TW_END_MIN"])
        time_dim.CumulVar(r_idx).SetRange(max(0, tw_s), max(tw_s + 15, tw_e))

    for v_idx in range(num_vehicles):
        time_dim.CumulVar(routing.Start(v_idx)).SetRange(0, horizon_min)
        time_dim.CumulVar(routing.End(v_idx)).SetRange(0, horizon_min)

    # Dùng SAVINGS + 2-OPT (GREEDY_DESCENT) an toàn trên Python 3.14
    search_params = pywrapcp.DefaultRoutingSearchParameters()
    search_params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.SAVINGS
    search_params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GREEDY_DESCENT
    search_params.time_limit.FromSeconds(5)

    solution = routing.SolveWithParameters(search_params)

    routes_summary = []
    route_stops_detail = []
    dropped_orders = []

    if solution:
        for node_idx in range(1, num_nodes):
            r_idx = manager.NodeToIndex(node_idx)
            if solution.Value(routing.NextVar(r_idx)) == r_idx:
                ord_row = orders_clustered.iloc[node_idx - 1].to_dict()
                ord_row["DROP_REASON"] = "Ngặt nghèo Time Window / Vượt Max Distance -> Đẩy Pool 3PL GHTK"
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
            min_route_slack = 999999
            total_delay_min = 0
            stop_ids = [depot_name]

            while not routing.IsEnd(index):
                node_idx = manager.IndexToNode(index)
                arr_min = int(solution.Min(time_dim.CumulVar(index)))

                if node_idx > 0:
                    stop_seq += 1
                    ord_row = orders_clustered.iloc[node_idx - 1]
                    w_i = float(ord_row["TOTAL_WEIGHT_KG"])
                    v_i = float(ord_row["TOTAL_VOLUME_M3"])
                    tw_s = int(ord_row["TW_START_MIN"])
                    tw_e = int(ord_row["TW_END_MIN"])

                    # Công thức Slack(Vi) = Bi - Ti
                    slack_vi = max(0, tw_e - arr_min)
                    min_route_slack = min(min_route_slack, slack_vi)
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
                        "Cụm K-Medoids": int(ord_row["CLUSTER_ID"]),
                        "Khu Vực": ord_row["AREA_ZONE"],
                        "Khách Hàng": ord_row["CUSTOMER_NAME"],
                        "Địa Chỉ": ord_row["LOCATION"],
                        "Khung Giờ (Ai, Bi)": f"({tw_s}, {tw_e})",
                        "Giờ Đến Ti (Phút)": arr_min,
                        "Slack Time (Bi - Ti)": slack_vi,
                        "Độ Trễ (Phút)": delay_min,
                        "Trọng Lượng (kg)": w_i,
                        "Thể Tích (m³)": v_i
                    })

                index = solution.Value(routing.NextVar(index))

            end_arr_min = int(solution.Min(time_dim.CumulVar(index)))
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
                "% Quãng Đường": round((total_dist_km / max_d) * 100, 1) if max_d > 0 else 0,
                "Tải Trọng (kg)": round(total_w, 1),
                "% Lấp Đầy Tải": round((total_w / max_w) * 100, 1) if max_w > 0 else 0,
                "Thể Tích (m³)": round(total_v, 3),
                "% Lấp Đầy Thể Tích": round((total_v / max_v) * 100, 1) if max_v > 0 else 0,
                "Slack Đại Diện Tuyến (Phút)": 0 if min_route_slack == 999999 else min_route_slack,
                "Giờ Về Kho (Phút từ T0)": end_arr_min,
                "Chi Phí Tuyến (VNĐ)": total_cost
            })

    return {
        "solved": solution is not None,
        "k_info": k_info,
        "orders_clustered": orders_clustered,
        "routes_summary_df": pd.DataFrame(routes_summary),
        "route_stops_df": pd.DataFrame(route_stops_detail),
        "dropped_orders_df": pd.DataFrame(dropped_orders)
    }

def render_step2_morning_routing(df_fleet: pd.DataFrame, df_warehouse: pd.DataFrame, pre_routing_cfg: dict):
    st.subheader("2️⃣ Bước 2: Phân Cụm K-Medoids (Cắt Lát Quá Tải) & Định Tuyến OR-Tools")

    if "m3_shift_pools" not in st.session_state:
        st.warning("⚠️ Vui lòng hoàn tất Bước 1 phía trên trước.")
        return

    shift_pools = st.session_state["m3_shift_pools"]
    df_morning = shift_pools["pool_shift_1"].copy()
    s1_name = shift_pools["shift_1_name"]

    c1, c2, c3 = st.columns(3)
    service_time = c1.number_input("⏱️ Thời gian bốc dỡ mỗi điểm (phút):", min_value=1, max_value=60, value=10, key="m3_svc_time")
    penalty_cost = c2.number_input("🚨 Phí phạt đẩy đơn sang 3PL GHTK:", min_value=100000, max_value=100000000, value=10000000, step=1000000, key="m3_penalty")
    c3.metric(f"📦 Quy mô {s1_name}", f"{len(df_morning)} đơn | {len(df_fleet)} xe sẵn sàng")

    if st.button(f"🚀 Chạy K-Medoids & Tối Ưu OR-Tools ({s1_name})", type="primary", key="btn_run_morning_vrp"):
        with st.spinner("Đang tính K_optimal, chạy K-Medoids + cắt lát quá tải và giải OR-Tools..."):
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
            st.error("❌ Bộ giải OR-Tools không tìm thấy nghiệm khả thi.")
            return

        k_info = res["k_info"]
        df_routes = res["routes_summary_df"]
        df_stops = res["route_stops_df"]
        df_dropped = res["dropped_orders_df"]

        st.info(
            f"📐 **Hệ số cụm K-Medoids:** `K_capacity = {k_info['k_cap']}` | `K_time = {k_info['k_time']}` "
            f"➡️ **`K_optimal = {k_info['k_optimal']}`** (Sau cắt lát quá tải $A > B$: **{res['orders_clustered']['CLUSTER_ID'].nunique()} cụm**)"
        )

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("🚚 Xe Nhà Xuất Phát", f"{len(df_routes)} / {len(df_fleet)} xe")
        k2.metric("✅ Đơn Xe Nhà Giao", f"{len(df_stops)} / {len(df_morning)} đơn")
        k3.metric("🛣️ Tổng Quãng Đường", f"{df_routes['Quãng Đường (km)'].sum():,.1f} km" if not df_routes.empty else "0 km")
        k4.metric("💰 Tổng Chi Phí Tuyến", f"{df_routes['Chi Phí Tuyến (VNĐ)'].sum():,.0f} đ" if not df_routes.empty else "0 đ")

        st.markdown("#### 1. Bảng Phân Cụm K-Medoids, Vùng Địa Lý & Xe Lý Tưởng Theo Cụm")
        st.dataframe(
            res["orders_clustered"][["ORDER_ID", "CUSTOMER_NAME", "AREA_ZONE", "TRAFFIC_FACTOR", "CLUSTER_ID", "IDEAL_VEHICLE_IDS", "TW_START_MIN", "TW_END_MIN", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3"]],
            use_container_width=True,
            hide_index=True
        )

        st.markdown("#### 2. Tổng Hợp Lộ Trình Xe Nhà (OR-Tools Savings + 2-Opt)")
        if not df_routes.empty:
            st.dataframe(df_routes, use_container_width=True, hide_index=True)

        st.markdown("#### 3. Chi Tiết Điểm Giao & Slack Time ($B_i - T_i$) Từng Chặng")
        if not df_stops.empty:
            st.dataframe(df_stops, use_container_width=True, hide_index=True)

        if not df_dropped.empty:
            st.warning(f"📦 **Pool 3PL Giao Hàng Tiết Kiệm ({len(df_dropped)} đơn):** Các đơn vượt khung giờ/quãng đường xe nhà:")
            st.dataframe(df_dropped[["ORDER_ID", "CUSTOMER_NAME", "LOCATION", "TOTAL_WEIGHT_KG", "TOTAL_VOLUME_M3", "DROP_REASON"]], use_container_width=True, hide_index=True)
        else:
            st.success("🎉 100% đơn hàng Ca Sáng đã được phục vụ trọn vẹn bằng đội xe nhà!")

        out_dir = "output_routing"
        os.makedirs(out_dir, exist_ok=True)
        xlsx_path = os.path.join(out_dir, "STEP2_MORNING_VRP_RESULT.xlsx")
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            df_routes.to_excel(writer, sheet_name="TONG_HOP_TUYEN_XE", index=False)
            df_stops.to_excel(writer, sheet_name="CHI_TIET_DIEM_GIAO", index=False)
            res["orders_clustered"].drop(columns=["ALLOWED_VEHICLE_INDICES"], errors="ignore").to_excel(writer, sheet_name="PHAN_CUM_KMEDOIDS", index=False)
            if not df_dropped.empty:
                df_dropped.drop(columns=["ALLOWED_VEHICLE_INDICES"], errors="ignore").to_excel(writer, sheet_name="POOL_3PL_GHTK", index=False)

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
