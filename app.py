# -*- coding: utf-8 -*-
import os
import sys
import streamlit as st

# Thêm thư mục gốc vào hệ thống để Python nhận diện các gói modules, modules2 & modules3
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

# ============================================================================
# ⚙️ 1. CẤU HÌNH TRANG STREAMLIT
# ============================================================================
st.set_page_config(
    page_title="Smart Logistics Dashboard",
    page_icon="🚚",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ============================================================================
# 📦 2. IMPORT CÁC MODULE DỰ ÁN
# ============================================================================
# Module 1: Nhập liệu & Chuẩn hóa Master Data (thư mục modules)
from modules.fleet_master import render_fleet_input_section
from modules.warehouse_master import render_warehouse_input_section
from modules.product_master import render_product_input_section
from modules.orders_master import render_orders_input_section

# Module 2: Phân tích đơn hàng & Tiền định tuyến (thư mục modules2)
from modules2.orders_solving import render_orders_solving_tab
from modules2.pre_routing import render_pre_routing_tab

# Module 3: Routing & Dispatch Engine — OR-Tools (thư mục modules3 hoặc modules)
try:
    from modules3.routing_engine import render_routing_engine_tab
except ImportError:
    from modules.routing_engine import render_routing_engine_tab

# ============================================================================
# 🖥️ 3. GIAO DIỆN CHÍNH CỦA ỨNG DỤNG
# ============================================================================
def main():
    st.title("🚚 Smart Logistics — Hệ Thống Chuẩn Hóa & Điều Phối Vận Tải")
    st.caption("Tác giả: Phạm Minh Thái | Hệ thống tối ưu hóa dữ liệu & định tuyến thông minh")

    # Thanh Sidebar quản lý nhanh & theo dõi trạng thái dữ liệu giữa các Module
    with st.sidebar:
        st.header("⚙️ Quản Lý Hệ Thống")
        st.info(
            "💡 **Thứ tự thực hiện:**\n"
            "1. Nhập Master Data ở **Tab 1**.\n"
            "2. Phân tích trực quan ở **Tab 2**.\n"
            "3. Cấu hình vận tải ở **Tab 3**.\n"
            "4. Chia ca & Chạy OR-Tools ở **Tab 4**."
        )

        # Kiểm tra nhanh trạng thái sẵn sàng của dữ liệu giữa các Module
        st.markdown("### 📊 Trạng Thái Dữ Liệu")
        has_fleet = "fleet_final_df" in st.session_state and not st.session_state["fleet_final_df"].empty
        has_wh    = "wh_final_df" in st.session_state and not st.session_state["wh_final_df"].empty
        has_ord   = "ord_final_df" in st.session_state and not st.session_state["ord_final_df"].empty
        has_pre   = "pre_routing_config" in st.session_state and bool(st.session_state["pre_routing_config"].get("shifts"))

        st.write(f"{'✅' if has_fleet else '⏳'} Hạm đội xe (`fleet_final_df`)")
        st.write(f"{'✅' if has_wh else '⏳'} Danh sách kho (`wh_final_df`)")
        st.write(f"{'✅' if has_ord else '⏳'} Đơn hàng (`ord_final_df`)")
        st.write(f"{'✅' if has_pre else '⏳'} Cấu hình Pre-Routing")

        st.divider()
        if st.button("🧹 Giải phóng RAM & Reset Bộ Nhớ", type="secondary", use_container_width=True):
            for k in list(st.session_state.keys()):
                del st.session_state[k]
            st.rerun()

    # Khởi tạo 4 Tab chính kết nối đầy đủ tất cả các Module
    tab_input, tab_solving, tab_prerouting, tab_routing = st.tabs([
        "📥 1. Nhập Dữ Liệu Khách Hàng",
        "🧩 2. Orders Solving",
        "⚙️ 3. Pre-Routing",
        "🚛 4. Routing Engine (OR-Tools)"
    ])

    # ------------------------------------------------------------------------
    # 📥 TAB 1: NHẬP & CHUẨN HÓA DỮ LIỆU KHÁCH HÀNG (MODULE 1)
    # ------------------------------------------------------------------------
    with tab_input:
        st.markdown("## 📋 CHƯƠNG TRÌNH NHẬP & CHUẨN HÓA MASTER DATA")
        st.info("Quét tự động Semantic Mapping, tối ưu dung lượng RAM và cho phép chỉnh sửa/kéo thả cột trực tiếp trước khi chốt file.")

        # 1. Hạm đội xe (xuất DIM_VEHICLE.xlsx)
        render_fleet_input_section()
        st.divider()

        # 2. Kho & Tọa độ ArcGIS (xuất WAREHOUSE_WITH_COORDINATES.xlsx)
        render_warehouse_input_section()
        st.divider()

        # 3. Sản phẩm quy đổi về đơn vị Mét (xuất DIM_PRODUCT.xlsx)
        render_product_input_section()
        st.divider()

        # 4. Đơn hàng & Liên kết Thể tích/Trọng lượng từ Sản phẩm (xuất DIM_ORDERS.xlsx)
        render_orders_input_section()

    # ------------------------------------------------------------------------
    # 🧩 TAB 2: ORDERS SOLVING — PHÂN TÍCH ĐƠN HÀNG (MODULE 2)
    # ------------------------------------------------------------------------
    with tab_solving:
        render_orders_solving_tab()

    # ------------------------------------------------------------------------
    # ⚙️ TAB 3: PRE-ROUTING — CẤU HÌNH QUY ĐỊNH VẬN TẢI (MODULE 2)
    # ------------------------------------------------------------------------
    with tab_prerouting:
        render_pre_routing_tab()

    # ------------------------------------------------------------------------
    # 🚛 TAB 4: ROUTING & DISPATCH ENGINE — CHIA CA & OR-TOOLS (MODULE 3)
    # ------------------------------------------------------------------------
    with tab_routing:
        render_routing_engine_tab()

if __name__ == "__main__":
    main()


