# -*- coding: utf-8 -*-
import os
import re
import pandas as pd
import streamlit as st

# ============================================================================
# MODULE 3: ROUTING & DISPATCH ENGINE (TỔNG HỢP CÁC BƯỚC TỐI ƯU VẬN TẢI)
# ============================================================================

# ----------------------------------------------------------------------------
# BƯỚC 1: CHUẨN HÓA KHUNG GIỜ & PHÂN CHIA POOL ĐƠN HÀNG THEO CA
# ----------------------------------------------------------------------------
def time_str_to_minutes(t_str: str) -> int | None:
    """Chuyển chuỗi HH:MM hoặc 8h, 8h30 sang tổng số phút tính từ 00:00."""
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

def parse_shift_ranges_from_prerouting(shifts_cfg: list) -> tuple[int, list]:
    """Quy đổi cấu hình ca từ Pre-Routing sang khoảng phút với ca đầu tiên làm mốc T0 = 0."""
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
    """Quét cột SHIFT của đơn hàng: tách đơn có khung giờ cứng (Hard TW) và đơn Flexible."""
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
    """Tách Pool Đơn Cứng, tính % và chia Pool Đơn Flexible theo nguyên tắc phần bù."""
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

    # Phần bù tỷ trọng cho đơn Flexible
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
    """Giao diện hiển thị Bước 1 trong Tab Module 3."""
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
# BƯỚC 2, 3, ...: CÁC KHÂU TIẾP THEO CỦA MODULE 3 (SẼ MỞ RỘNG TẠI ĐÂY)
# - Bước 2: Gán kho phục vụ & Ma trận khoảng cách / Thời gian di chuyển thực tế
# - Bước 3: Xếp xe theo tải trọng/thể tích (Bin Packing / Fleet Assignment)
# - Bước 4: Tối ưu lộ trình VRP có ràng buộc Time Windows & Kiểm tra xe quay đầu
# ----------------------------------------------------------------------------

# ============================================================================
# ĐIỂM VÀO CHÍNH CỦA TAB MODULE 3 (MAIN ENTRYPOINT)
# ============================================================================
def render_routing_engine_tab():
    st.header("🚛 Module 3: Routing & Dispatch Engine")

    # Kiểm tra toàn bộ đầu vào từ Module 1 & Module 2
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
        st.error("⛔ Thiếu dữ liệu đầu vào từ các Module trước:
- " + "
- ".join(missing))
        return

    df_orders = st.session_state["ord_final_df"].copy()
    pre_routing_cfg = st.session_state["pre_routing_config"]

    # Thực thi Bước 1
    render_step1_shift_allocation(df_orders, pre_routing_cfg)
    st.divider()


