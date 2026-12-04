# -*- coding: utf-8 -*-
import os
import io
import json
import re
import datetime as dt
import pandas as pd
import streamlit as st
from rapidfuzz import fuzz
from modules.common_utils import parse_num, parse_date

# Import hàm geocode và clean_address từ module warehouse nếu có
try:
    from modules.warehouse_master import clean_address, geocode_address
except Exception:
    def clean_address(addr):
        return str(addr).strip() if addr else ""
    def geocode_address(addr):
        return {"ok": False, "lat": None, "lng": None, "status": "— Chưa quét"}

# ============================================================================
# ⚙️ 1. CẤU HÌNH SCHEMA CHUẨN & FIELD MAPPING CHO ORDERS
# ============================================================================
ORDER_FIELDS = {
    "ORDER_ID":       ["mã đơn", "order id", "order code", "mã đơn hàng", "id_order", "order_id"],
    "ORDER_DATE":     ["ngày đặt", "order date", "order_date", "ngày tạo đơn"],
    "DELIVERY_DATE":  ["ngày giao", "delivery date", "delivery_date", "ngày cần giao", "ship date"],
    "SHIFT":          ["ca", "shift", "kíp", "buổi", "ca giao", "ca làm việc", "khung giờ", "time window"],
    "CUSTOMER_ID":    ["mã khách", "customer id", "customer_id", "mã kh"],
    "CUSTOMER_NAME":  ["tên khách", "customer name", "customer_name", "tên kh"],
    "TYPE":           ["loại đơn", "order type", "type", "loại khách", "channel", "b2b/b2c"],
    "LOCATION":       ["địa chỉ", "location", "address", "địa chỉ giao", "điểm giao"],
    "PRODUCT_ID":     ["mã sản phẩm", "product id", "sku", "mã sp", "product_id"],
    "QUANTITY":       ["số lượng", "qty", "quantity", "units", "sl"]
}

# ============================================================================
# 🛠️ 2. HÀM CHUẨN HÓA & TRA CỨU TÍNH TOÁN THEO SẢN PHẨM
# ============================================================================
def process_order_record(rec: dict, product_lookup: dict) -> dict:
    out = {}
    out["ORDER_ID"]      = str(rec.get("ORDER_ID", "")).strip() if rec.get("ORDER_ID") is not None else ""
    out["ORDER_DATE"]    = parse_date(rec.get("ORDER_DATE"))
    out["DELIVERY_DATE"] = parse_date(rec.get("DELIVERY_DATE"))

    # Giữ nguyên giá trị thực tế từ trường SHIFT (không gán cứng)
    raw_shift = rec.get("SHIFT")
    if raw_shift is None or pd.isna(raw_shift) or str(raw_shift).strip().lower() in ["", "nan", "none"]:
        out["SHIFT"] = ""
    else:
        out["SHIFT"] = str(raw_shift).strip()

    out["CUSTOMER_ID"]   = str(rec.get("CUSTOMER_ID", "")).strip() if rec.get("CUSTOMER_ID") is not None else ""
    out["CUSTOMER_NAME"] = str(rec.get("CUSTOMER_NAME", "")).strip() if rec.get("CUSTOMER_NAME") is not None and str(rec.get("CUSTOMER_NAME")).strip() else "Khách lẻ"
    type_raw = str(rec.get("TYPE", "")).strip().upper()
    out["TYPE"] = "B2B" if "B2B" in type_raw or "CÔNG TY" in out["CUSTOMER_NAME"].upper() else "B2C"
    out["LOCATION"]   = str(rec.get("LOCATION", "")).strip() if rec.get("LOCATION") is not None else ""
    out["PRODUCT_ID"] = str(rec.get("PRODUCT_ID", "")).strip() if rec.get("PRODUCT_ID") is not None else ""
    qty = max(1, int(parse_num(rec.get("QUANTITY")) or 1))
    out["QUANTITY"] = qty

    # 🔗 TRA CỨU THÔNG TIN SẢN PHẨM ĐỂ TÍNH TỔNG VOLUME_M3 VÀ WEIGHT_KG
    prod_info = product_lookup.get(out["PRODUCT_ID"], {"volume_m3": 0.0, "weight_kg": 0.0})
    unit_v = prod_info["volume_m3"]
    unit_w = prod_info["weight_kg"]
    out["TOTAL_VOLUME_M3"] = round(unit_v * qty, 4)
    out["TOTAL_WEIGHT_KG"] = round(unit_w * qty, 3)
    return out

def validate_orders(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy().reset_index(drop=True)
    dup_id = out["ORDER_ID"].astype(str).duplicated(keep=False)
    msgs = []
    for i, row in out.iterrows():
        errs = []
        if not str(row.get("ORDER_ID", "")).strip():
            errs.append("Thiếu ORDER_ID")
        if dup_id.iloc[i] and str(row.get("ORDER_ID", "")).strip():
            errs.append("Trùng ORDER_ID")
        if not str(row.get("ORDER_DATE", "")).strip():
            errs.append("Thiếu/sai định dạng ORDER_DATE")
        if not str(row.get("DELIVERY_DATE", "")).strip():
            errs.append("Thiếu/sai định dạng DELIVERY_DATE")
        if not str(row.get("LOCATION", "")).strip():
            errs.append("Thiếu địa chỉ LOCATION")
        if not str(row.get("PRODUCT_ID", "")).strip():
            errs.append("Thiếu PRODUCT_ID")
        if float(row.get("TOTAL_VOLUME_M3") or 0) <= 0:
            errs.append("VOLUME=0 (Check PRODUCT_ID xem đúng danh mục sản phẩm chưa)")
        msgs.append("❌ " + "; ".join(errs) if errs else "✅ Hợp lệ")
    out["KIỂM_TRA"] = msgs
    return out

# ============================================================================
# 🖥️ 3. GIAO DIỆN NHẬP DỮ LIỆU ĐƠN HÀNG (ORDERS MASTER DATA)
# ============================================================================
def render_orders_input_section():
    st.subheader("🧾 4. Nhập Dữ Liệu Đơn Hàng (Orders Master Data)")

    product_lookup = {}
    if "prod_final_df" in st.session_state and st.session_state["prod_final_df"] is not None:
        pdf = st.session_state["prod_final_df"]
        for _, prow in pdf.iterrows():
            pid = str(prow.get("ID_PRODUCT", "")).strip()
            if pid:
                product_lookup[pid] = {
                    "volume_m3": parse_num(prow.get("VOLUME_M3")),
                    "weight_kg": parse_num(prow.get("WEIGHT_KG"))
                }
    if not product_lookup:
        st.warning("⚠️ *Khuyên dùng: Cậu nên hoàn tất phần 3. Nhập Dữ Liệu Sản Phẩm trước để hệ thống tự động nhân Thể tích & Trọng lượng cho Đơn hàng.*")

    seed_orders = pd.DataFrame({
        "ORDER_ID":       ["ORD_001", "ORD_002", "ORD_003"],
        "ORDER_DATE":     [dt.date.today().strftime("%Y-%m-%d")] * 3,
        "DELIVERY_DATE":  [dt.date.today().strftime("%Y-%m-%d")] * 3,
        "SHIFT":          ["08:30 - 10:30", "Ca Chiều", "Flexible"],
        "CUSTOMER_ID":    ["CUST_01", "CUST_02", "CUST_03"],
        "CUSTOMER_NAME":  ["Công ty A", "Nguyễn Văn B", "Trần Văn C"],
        "TYPE":           ["B2B", "B2C", "B2C"],
        "LOCATION":       ["Số 1 Tràng Tiền, Hà Nội", "123 Cầu Giấy, Hà Nội", "Thành phố Bắc Ninh, Bắc Ninh"],
        "PRODUCT_ID":     ["SKU_01", "SKU_02", "SKU_03"],
        "QUANTITY":       [10, 5, 12]
    })

    do_geocode = st.checkbox("🌍 Tự động quét ArcGIS Geocoding cho địa chỉ điểm giao đơn hàng", value=True, key="ord_do_geo")
    mode = st.radio(
        "Phương thức nhập dữ liệu Đơn hàng:",
        ["✍️ Nhập trực tiếp (Data Editor)", "📂 Upload file Excel/CSV/JSON"],
        horizontal=True,
        key="ord_input_mode"
    )

    raw_df = None
    if mode == "✍️ Nhập trực tiếp (Data Editor)":
        st.markdown("##### 📝 Chỉnh sửa đơn hàng trực tiếp:")
        raw_df = st.data_editor(
            seed_orders,
            num_rows="dynamic",
            column_config={
                "SHIFT": st.column_config.TextColumn(
                    "Ca giao hàng / Khung giờ",
                    help="Giữ nguyên khung giờ cụ thể hoặc tên ca"
                ),
                "TYPE": st.column_config.SelectboxColumn("Loại khách hàng", options=["B2B", "B2C"], required=True),
                "QUANTITY": st.column_config.NumberColumn("Số lượng (Units)", min_value=1, step=1)
            },
            key="ord_editor"
        )
    else:
        st.markdown("##### 📂 Upload file đơn hàng từ máy tính:")
        uploaded_file = st.file_uploader("Chọn file đơn hàng (xlsx, xls, csv, json)", type=["xlsx", "xls", "csv", "json"], key="ord_upload")
        if uploaded_file is not None:
            try:
                if uploaded_file.name.endswith(".csv"):
                    raw_df = pd.read_csv(uploaded_file)
                elif uploaded_file.name.endswith(".json"):
                    raw_df = pd.read_json(uploaded_file)
                else:
                    raw_df = pd.read_excel(uploaded_file)
                st.caption(f"📄 Tìm thấy `{len(raw_df)}` dòng dữ liệu đơn hàng từ file.")
            except Exception as e:
                st.error(f"❌ Lỗi đọc file: {e}")

    # ============================================================================
    # 🔍 ÁNH XẠ CỘT SEMANTIC MAPPING CHO ORDERS
    # ============================================================================
    if raw_df is not None and not raw_df.empty:
        st.divider()
        st.markdown("### 🔍 Quét & Ánh Xạ Cột Đơn Hàng Chuẩn Hóa")
        st.info("💡 Hệ thống tự động ghép cột. Cậu có thể điều chỉnh lại các cột tương ứng.")
        input_cols = ["-- Bỏ qua / Không sử dụng --"] + [str(c) for c in raw_df.columns]
        chosen_mapping = {}
        cols_ui = st.columns(3)
        for i, (target_field, aliases) in enumerate(ORDER_FIELDS.items()):
            best_match = "-- Bỏ qua / Không sử dụng --"
            best_score = 0
            for col in raw_df.columns:
                score = max(fuzz.token_set_ratio(str(col).lower(), a.lower()) for a in aliases + [target_field])
                if score > best_score and score > 40:
                    best_score = score
                    best_match = str(col)
            with cols_ui[i % 3]:
                chosen_mapping[target_field] = st.selectbox(
                    f"Cột chuẩn `{target_field}` gán từ:",
                    options=input_cols,
                    index=input_cols.index(best_match) if best_match in input_cols else 0,
                    key=f"select_map_ord_{target_field}"
                )

        # ============================================================================
        # 🚀 CHUẨN HÓA, TÍNH VOL & WEIGHT, QUÉT ARCGIS GEOCODE (CÓ CACHE ĐỊA CHỈ TRÙNG)
        # ============================================================================
        st.divider()
        if st.button("🚀 Chuẩn Hóa Đơn Hàng & Quét Tọa Độ", type="primary", key="btn_process_ord"):
            processed_rows = []
            geo_cache = {}
            progress_bar = st.progress(0.0)
            status_text = st.empty()
            total_rows = len(raw_df)

            for idx, (_, row) in enumerate(raw_df.iterrows()):
                rec = {}
                for target_field, mapped_col in chosen_mapping.items():
                    if mapped_col != "-- Bỏ qua / Không sử dụng --" and mapped_col in raw_df.columns:
                        rec[target_field] = row[mapped_col]
                    else:
                        rec[target_field] = None

                p_rec = process_order_record(rec, product_lookup)
                cleaned_loc = clean_address(p_rec["LOCATION"])
                lat, lng, geo_status = None, None, "— Chưa quét"

                if do_geocode and cleaned_loc:
                    if cleaned_loc in geo_cache:
                        lat, lng, geo_status = geo_cache[cleaned_loc]
                    else:
                        status_text.text(f"🌍 Đang geocode đơn hàng [{idx+1}/{total_rows}]: {cleaned_loc}...")
                        try:
                            geo_res = geocode_address(cleaned_loc)
                            lat, lng = geo_res.get("lat"), geo_res.get("lng")
                            geo_status = geo_res.get("status", "⚠️ Lỗi geocode")
                        except Exception as ge:
                            lat, lng, geo_status = None, None, f"❌ Lỗi: {ge}"
                        geo_cache[cleaned_loc] = (lat, lng, geo_status)

                p_rec["LOCATION"] = cleaned_loc
                p_rec["LAT"] = lat
                p_rec["LNG"] = lng
                p_rec["TRẠNG_THÁI_GEOCODE"] = geo_status
                processed_rows.append(p_rec)
                progress_bar.progress((idx + 1) / total_rows)

            status_text.empty()
            progress_bar.empty()

            final_df = validate_orders(pd.DataFrame(processed_rows))
            st.session_state["ord_final_df"] = final_df
            st.rerun()

    # ============================================================================
    # 📋 BẢNG OUTPUT ĐƠN HÀNG & NÚT TẢI DIM_ORDERS.XLSX
    # ============================================================================
    if "ord_final_df" in st.session_state and st.session_state["ord_final_df"] is not None:
        st.markdown("### 📋 Danh Sách Đơn Hàng Đã Chuẩn Hóa (Cho phép kiểm tra & chỉnh sửa)")
        edited_final_df = st.data_editor(
            st.session_state["ord_final_df"],
            num_rows="dynamic",
            column_order=[
                "ORDER_ID", "ORDER_DATE", "DELIVERY_DATE", "SHIFT", "CUSTOMER_ID", "CUSTOMER_NAME",
                "TYPE", "LOCATION", "PRODUCT_ID", "QUANTITY", "TOTAL_VOLUME_M3", "TOTAL_WEIGHT_KG",
                "LAT", "LNG", "TRẠNG_THÁI_GEOCODE", "KIỂM_TRA"
            ],
            key="ord_final_editor"
        )

        # Xuất file DIM_ORDERS.xlsx từ bảng mới nhất
        out_dir = "output_orders"
        os.makedirs(out_dir, exist_ok=True)
        xlsx_path = os.path.join(out_dir, "DIM_ORDERS.xlsx")
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            edited_final_df.drop(columns=["KIỂM_TRA", "TRẠNG_THÁI_GEOCODE"], errors="ignore").to_excel(
                writer, sheet_name="DIM_ORDERS", index=False
            )
        with open(xlsx_path, "rb") as f:
            st.download_button(
                label="⬇️ Tải file chốt DIM_ORDERS.xlsx",
                data=f,
                file_name="DIM_ORDERS.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="dl_dim_orders"
            )
        st.success("✅ Đã ghi nhận và sẵn sàng lưu file `output_orders/DIM_ORDERS.xlsx`!")
