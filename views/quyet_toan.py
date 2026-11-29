import streamlit as st
import pandas as pd
import datetime
import io
import json
import re
import time
from db_config import Database
from trip_manager import (
    settle_trip_transaction,
    delete_trip_safe,
    update_trip_transaction,
)
from utils_core import parse_money_input, tao_tieu_de_kem_nut_refresh

# Tự khởi tạo Database nếu F5 trực tiếp tại trang Quyết toán
db = st.session_state.get("db")
if not db:
    db = Database()
    st.session_state["db"] = db


# --- HỆ THỐNG CACHE BỘ NHỚ ĐỆM (CHỈ CACHE DATAFRAME HỢP LỆ) ---
@st.cache_data(ttl=900, show_spinner=False)
def _cached_query_df(_db_instance, query, params=None):
    res = _db_instance.execute_query(query, params)
    if not isinstance(res, pd.DataFrame):
        raise RuntimeError(str(res))
    return res


def get_cached_master_data(query, params=None):
    try:
        return _cached_query_df(db, query, params)
    except Exception:
        return pd.DataFrame()


def clear_master_cache():
    _cached_query_df.clear()


hide_enter_submit_css = """
<style>
    div[data-testid="InputInstructions"] {
        display: none !important;
        visibility: hidden !important;
    }
    .stTextInput input,
    div[data-baseweb="input"] input,
    input[type="text"] {
        color: #0b5394 !important;
        -webkit-text-fill-color: #0b5394 !important;
        font-weight: 900 !important;
        font-size: 16px !important;
    }
</style>
"""
st.markdown(hide_enter_submit_css, unsafe_allow_html=True)

st.markdown("<h3 style='text-align: center; color: #0b5394;'>📝 PHÂN HỆ QUYẾT TOÁN CHUYẾN ĐI</h3>", unsafe_allow_html=True)
if not st.session_state.get("qt_page_toast_shown"):
    st.toast("✅ Sẵn sàng dữ liệu phân hệ Quyết toán!")
    st.session_state["qt_page_toast_shown"] = True

tab1, tab2, tab3, tab4 = st.tabs(
    [
        "🏁 Quyết toán đơn chuyến",
        "🏁 Sửa chuyến đi đã quyết toán",
        "🤖 Quyết toán theo file",
        "📊 Lịch sử quyết toán",
    ]
)


# =========================================================================
# CÁC HÀM XỬ LÝ NLP & DÒ BẢNG GIÁ DÙNG CHUNG CHO TAB 1 & TAB 3
# =========================================================================
def unidecode_vn(text):
    if not text:
        return ""
    text = str(text)
    vmap = {
        "a": "áàảãạâấầẩẫậăắằẳẵặ",
        "A": "ÁÀẢÃẠÂẤẦẨẪẬĂẮẰẲẴẶ",
        "e": "éèẻẽẹêếềểễệ",
        "E": "ÉÈẺẼẸÊẾỀỂỄỆ",
        "i": "íìỉĩị",
        "I": "ÍÌỈĨỊ",
        "o": "óòỏõọôốồổỗộơớờởỡợ",
        "O": "ÓÒỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢ",
        "u": "úùủũụưứừửữự",
        "U": "ÚÙỦŨỤƯỨỪỬỮỰ",
        "y": "ýỳỷỹỵ",
        "Y": "ÝỲỶỸỴ",
        "d": "đ",
        "D": "Đ",
    }
    for non_accent, accents in vmap.items():
        for accent in accents:
            text = text.replace(accent, non_accent)
    return text


def get_tokens(text):
    if not text or pd.isna(text):
        return set()
    t = unidecode_vn(text).upper()
    t = re.sub(r"[^\w\s]", " ", t)
    stopwords = {"CONG", "TY", "TNHH", "CO", "LTD", "CP", "VIET", "NAM", "VIETNAM", "KCN", "CTY", "JSC", "IP", "CUM", "KHU"}
    return set(t.split()) - stopwords


def keyword_match_score(app_str, db_str):
    app_tokens = get_tokens(app_str)
    db_tokens = get_tokens(db_str)
    if not app_tokens or not db_tokens:
        return 1.0 if str(app_str).strip().lower() == str(db_str).strip().lower() else 0.0
    intersection = app_tokens.intersection(db_tokens)
    min_len = min(len(app_tokens), len(db_tokens))
    max_len = max(len(app_tokens), len(db_tokens))
    if min_len == 0:
        return 0.0
    base_score = len(intersection) / min_len
    exactness = len(intersection) / max_len
    return base_score + (exactness * 0.1)


def normalize_location_alias(text):
    """Chuẩn hóa và gom nhóm các cụm địa danh đặc thù để AI matching chính xác."""
    if not text:
        return ""
    text_upper = str(text).upper()

    if any(kw in text_upper for kw in ["SCSC", "TCS", "TÂN SƠN NHẤT", "TAN SON NHAT"]):
        return "CUM_SAN_BAY_TSN_SCSC_TCS"

    text_upper = re.sub(r"TBS[\s\-]*\d+", "TBS", text_upper)
    text_upper = text_upper.replace("FIRSTEAM", "FIRST TEAM").replace("FIRSTTEAM", "FIRST TEAM")
    text_upper = re.sub(r"\b(F\.T|FT|FTVN|FTVM)\b", "FIRST TEAM", text_upper)

    if any(kw in text_upper for kw in ["CÁT LÁI", "CAT LAI", "CATLAI"]):
        text_upper = "CÁT LÁI"

    if "ICD TRANSIMEX" in text_upper:
        text_upper = "KHO ICD TRANSIMEX"

    text_upper = text_upper.replace("SONGTHAN", "SÓNG THẦN")
    text_upper = text_upper.replace("MYPHUOC", "MỸ PHƯỚC")
    text_upper = text_upper.replace("HIEPPHUOC", "HIỆP PHƯỚC")
    return text_upper


def tach_diem_di_den(lo_trinh: str):
    """Tách điểm đi và điểm đến ưu tiên ký tự mũi tên trước dấu gạch ngang."""
    if not lo_trinh:
        return "", ""
    for sep in ["➡️", "➡", "➔", "➜", "->", " - ", "-"]:
        if sep in lo_trinh:
            parts = lo_trinh.split(sep)
            if len(parts) >= 2:
                return parts[0].strip(), parts[-1].strip()
    return "", ""


def tra_cuu_bang_gia_tu_dong(
    kh_id,
    lo_trinh: str,
    tt_xe_tan: float,
    booked_cbm: float,
    is_hang_ve: bool,
    is_bao_chuyen: bool,
    loai_xe_bao: str,
    loai_hang: str,
    loai_cont: str,
    is_ghep: int = 0,
    stt_ghep: int = 1,
    is_thue_ngoai: bool = False,
    text_context: str = "",
):
    """
    Hàm dò bảng giá Rate Cards thống nhất cho cả Tab 1 và Tab 3.
    Trả về: (has_route_in_db, matched_price_di, matched_price_ve, tong_cuoc, matched_khoang_cach)
    """
    ddi_save, dden_save = tach_diem_di_den(lo_trinh)
    if not kh_id or not ddi_save or not dden_save:
        return False, 0.0, 0.0, 0.0, 0.0

    ddi_norm = normalize_location_alias(ddi_save)
    dden_norm = normalize_location_alias(dden_save)

    sql_rc = """
        SELECT id, diem_di, diem_den, don_gia_cuoc, gia_chuyen_tiep_noi,
               phan_loai_phuong_tien, loai_xe_quy_cach, is_hang_tra_ve,
               khoang_cach, gioi_han_kg, gioi_han_cbm
        FROM rate_cards
        WHERE khach_hang_id = %s
        ORDER BY id DESC
    """
    df_rc = get_cached_master_data(sql_rc, (kh_id,))
    if not isinstance(df_rc, pd.DataFrame) or df_rc.empty:
        return False, 0.0, 0.0, 0.0, 0.0

    matched_rc_rows = []
    for _, rc_row in df_rc.iterrows():
        di_db_norm = normalize_location_alias(str(rc_row.get("diem_di", "")))
        den_db_norm = normalize_location_alias(str(rc_row.get("diem_den", "")))

        di_score = keyword_match_score(ddi_norm, di_db_norm)
        den_score = keyword_match_score(dden_norm, den_db_norm)
        di_score_rev = keyword_match_score(ddi_norm, den_db_norm)
        den_score_rev = keyword_match_score(dden_norm, di_db_norm)

        is_direct = di_score >= 0.75 and den_score >= 0.75
        is_reverse = di_score_rev >= 0.75 and den_score_rev >= 0.75

        if is_direct or is_reverse:
            row_copy = rc_row.copy()
            row_copy["match_type"] = "direct" if is_direct else "reverse"
            row_copy["route_score"] = (di_score + den_score) if is_direct else (di_score_rev + den_score_rev)
            matched_rc_rows.append(row_copy)

    if not matched_rc_rows:
        return False, 0.0, 0.0, 0.0, 0.0

    df_matched = pd.DataFrame(matched_rc_rows)

    ctx_norm = unidecode_vn(text_context).lower().replace("_", " ")
    loai_hang_norm = unidecode_vn(loai_hang).lower().strip()
    loai_cont_norm = unidecode_vn(loai_cont).lower().strip()

    has_nguy_hiem = ("nguy hiem" in loai_hang_norm) or ("nguy hiem" in ctx_norm) or ("nguyhiem" in ctx_norm)
    has_lanh = any(kw in loai_cont_norm for kw in ["lanh", "rf"]) or any(kw in ctx_norm for kw in ["lanh", "rf"])

    is_cont = loai_cont_norm not in ["thuong", "khac", "", "nan", "none"]
    loai_cont_clean = loai_cont_norm.replace(" (lanh)", "").strip()
    is_xe_may_context = ("xe may" in ctx_norm) or ("xemay" in ctx_norm)

    valid_candidates_di = []
    valid_candidates_ve = []

    for _, rc in df_matched.iterrows():
        pl_pt_gia = str(rc.get("phan_loai_phuong_tien", "")).strip().lower()
        qc_gia = str(rc.get("loai_xe_quy_cach", "")).strip().lower().replace("_", " ").replace(",", ".")
        rc_pl_norm = unidecode_vn(pl_pt_gia).replace("_", " ")
        rc_qc_norm = unidecode_vn(qc_gia).replace("_", " ")

        is_gia_cont = ("container" in rc_pl_norm) or ("cont" in rc_pl_norm)
        is_gia_xemay = ("xe may" in rc_pl_norm) or ("xemay" in rc_pl_norm) or ("xe may" in rc_qc_norm) or ("xemay" in rc_qc_norm)

        if not is_cont and is_gia_cont:
            continue
        if is_cont and not is_gia_cont:
            continue
        if is_xe_may_context and not is_gia_xemay:
            continue
        if not is_xe_may_context and is_gia_xemay:
            continue

        raw_ve = rc.get("is_hang_tra_ve", 0)
        rc_hang_ve_check = 0
        if not pd.isna(raw_ve):
            if isinstance(raw_ve, bytes):
                rc_hang_ve_check = int.from_bytes(raw_ve, "big")
            else:
                try:
                    rc_hang_ve_check = int(float(raw_ve))
                except Exception:
                    rc_hang_ve_check = 1 if str(raw_ve).lower() in ["true", "1", "1.0"] else 0

        gia_goc = float(rc.get("don_gia_cuoc") or 0.0)
        gia_tiep_noi = float(rc.get("gia_chuyen_tiep_noi") or 0.0)
        m_price = gia_tiep_noi if (is_ghep == 1 and stt_ghep > 1 and gia_tiep_noi > 0) else gia_goc
        m_kc = float(rc.get("khoang_cach") or 0.0)
        penalty = (0.0 if rc["match_type"] == "direct" else 1000.0) - (rc.get("route_score", 0) * 10.0)

        if is_bao_chuyen:
            target_kw = "bao xe tai" if "tai" in unidecode_vn(loai_xe_bao).lower() else "bao xe cont"
            if target_kw in rc_qc_norm:
                if rc_hang_ve_check == 1:
                    valid_candidates_ve.append({"price": m_price, "kc": m_kc, "cap": penalty})
                else:
                    valid_candidates_di.append({"price": m_price, "kc": m_kc, "cap": penalty})
            continue
        else:
            if "bao xe tai" in rc_qc_norm or "bao xe cont" in rc_qc_norm:
                continue

        if is_cont:
            cont_sizes = ["20dc", "20", "40", "40dc", "40hc", "45hc", "20rf", "40rf"]
            if any(cs in qc_gia for cs in cont_sizes) and loai_cont_clean not in qc_gia:
                continue

        req_nguy_hiem = any(x in rc_qc_norm for x in ["nguy hiem", "nguyhiem"])
        req_lanh = any(x in rc_qc_norm for x in ["lanh", "rf"])
        req_thuong = "thuong" in rc_qc_norm

        if req_nguy_hiem and not has_nguy_hiem:
            continue
        if req_lanh and not has_lanh:
            continue
        if req_thuong and (has_nguy_hiem or has_lanh):
            continue

        if is_gia_cont or is_gia_xemay:
            if rc_hang_ve_check == 1:
                valid_candidates_ve.append({"price": m_price, "kc": m_kc, "cap": penalty})
            else:
                valid_candidates_di.append({"price": m_price, "kc": m_kc, "cap": penalty})
            continue

        # Xét tải trọng & thể tích cho Xe tải / Hàng lẻ
        is_weight_match = False
        gh_kg = float(rc.get("gioi_han_kg") or 0.0)
        gh_cbm = float(rc.get("gioi_han_cbm") or 0.0)
        cap_tan = (gh_kg / 1000.0) if gh_kg > 0 else None
        cap_cbm = gh_cbm if gh_cbm > 0 else None

        if cap_tan is None or cap_cbm is None:
            tan_m = re.search(r"(\d+\.?\d*)\s*(t|tấn|tan)\b", qc_gia)
            kg_m = re.search(r"(\d+\.?\d*)\s*(kg)\b", qc_gia)
            cbm_m = re.search(r"(\d+\.?\d*)\s*(khối|khoi|cbm|m3)\b", qc_gia)
            if tan_m:
                cap_tan = float(tan_m.group(1))
            elif kg_m:
                cap_tan = float(kg_m.group(1)) / 1000.0
            if cbm_m:
                cap_cbm = float(cbm_m.group(1))

        nums_in_str = [float(n) for n in re.findall(r"\d+\.?\d*", qc_gia)]

        if cap_tan is not None and cap_cbm is not None:
            is_weight_match = tt_xe_tan <= cap_tan and booked_cbm <= cap_cbm
        elif cap_tan is not None:
            is_weight_match = tt_xe_tan <= cap_tan
        elif cap_cbm is not None:
            is_weight_match = booked_cbm <= cap_cbm
        elif len(nums_in_str) >= 2 and "-" in qc_gia:
            is_weight_match = min(nums_in_str) <= tt_xe_tan <= max(nums_in_str)
        elif len(nums_in_str) == 1:
            val = nums_in_str[0]
            if any(op in qc_gia for op in ["<=", "dưới", "duoi"]):
                is_weight_match = tt_xe_tan <= val
            elif "<" in qc_gia:
                is_weight_match = tt_xe_tan < val
            elif any(op in qc_gia for op in [">=", "trên", "tren"]):
                is_weight_match = tt_xe_tan >= val
            elif ">" in qc_gia:
                is_weight_match = tt_xe_tan > val
            else:
                is_weight_match = tt_xe_tan <= val
        elif len(nums_in_str) == 0:
            is_weight_match = True

        if is_weight_match:
            base_score = (cap_tan or 999.0) + (cap_cbm or 999.0)
            score = base_score + penalty
            if rc_hang_ve_check == 1:
                valid_candidates_ve.append({"price": m_price, "kc": m_kc, "cap": score})
            else:
                valid_candidates_di.append({"price": m_price, "kc": m_kc, "cap": score})

    matched_price_di = 0.0
    matched_price_ve = 0.0
    matched_khoang_cach = 0.0

    if valid_candidates_di:
        best_di = min(valid_candidates_di, key=lambda x: (x["cap"], x["price"]))
        matched_price_di = best_di["price"]
        matched_khoang_cach = best_di["kc"]

    if valid_candidates_ve:
        best_ve = min(valid_candidates_ve, key=lambda x: (x["cap"], x["price"]))
        matched_price_ve = best_ve["price"]

    tong_cuoc = matched_price_di + (matched_price_ve if is_hang_ve else 0.0)
    return True, matched_price_di, matched_price_ve, tong_cuoc, matched_khoang_cach


# =========================================================================
# ĐỘNG CƠ LUẬT TÍNH PHỤ PHÍ (RULE ENGINE) - DÙNG CHUNG CHO TAB 1, 2 & 3
# =========================================================================
def rule_engine_calc(kh_id, tai_trong_xe_tan, doanh_thu, facts, db_instance=None):
    tong_tien_tu_dong = 0.0
    ghi_chu_tu_dong = []
    if not kh_id:
        return 0.0, []

    if tai_trong_xe_tan >= 50:
        tai_trong_xe_tan = tai_trong_xe_tan / 1000.0

    is_huy = bool(facts.get("is_huy_chuyen"))

    def tinh_tien_goc(gia_niem_yet, loai_chuoi, doanh_thu_chuyen):
        loai_str = str(loai_chuoi).strip().lower()
        is_phan_tram = ("%" in loai_str) or ("phan_tram" in loai_str) or ("phantram" in loai_str)
        if not is_phan_tram and loai_str not in ["co_dinh", "codinh", "vnd", ""]:
            try:
                val = float(loai_str)
                if 0 < val <= 1.0:
                    is_phan_tram = True
            except Exception:
                pass

        if is_phan_tram:
            if doanh_thu_chuyen <= 0:
                return 0.0
            nums = re.findall(r"\d+\.?\d*", loai_str)
            if nums:
                ty_le = float(nums[0])
                return (ty_le * doanh_thu_chuyen) if ty_le <= 1.0 else ((ty_le / 100.0) * doanh_thu_chuyen)
            if 0 < gia_niem_yet <= 1.0:
                return gia_niem_yet * doanh_thu_chuyen
            if gia_niem_yet > 1.0:
                return (gia_niem_yet / 100.0) * doanh_thu_chuyen
        return float(gia_niem_yet)

    try:
        sql_pp = "SELECT ten_phu_phi, don_gia_phu_phi, loai_ap_dung, dieu_kien_kich_hoat FROM phu_phi_khach_hang WHERE khach_hang_id = %s"
        df_pp = get_cached_master_data(sql_pp, (kh_id,))

        matched_candidates = []

        if isinstance(df_pp, pd.DataFrame) and not df_pp.empty:
            for _, pp in df_pp.iterrows():
                dk_str = str(pp.get("dieu_kien_kich_hoat", "")).strip()
                ten_pp = str(pp["ten_phu_phi"])
                loai = str(pp.get("loai_ap_dung", "Co_Dinh"))
                gia = float(pp.get("don_gia_phu_phi") or 0.0)

                tien_item = 0.0
                ly_do = ""
                ldk_key = ""
                range_size = 99999.0

                if dk_str.startswith("{") and dk_str.endswith("}"):
                    try:
                        dk_raw = json.loads(dk_str)
                        dk = {str(k).strip().lower(): v for k, v in dk_raw.items()}

                        ldk = str(dk.get("loai", "")).strip().lower()
                        ldk_key = ldk

                        raw_min = float(dk.get("tai_trong_min", 0.0))
                        raw_max = float(dk.get("tai_trong_max", 999.0))
                        tt_min = (raw_min / 1000.0) if raw_min >= 50 else raw_min
                        tt_max = (raw_max / 1000.0) if raw_max >= 50 else raw_max

                        range_size = tt_max - tt_min
                        has_weight_limit = raw_min > 0 or raw_max < 999.0
                        is_tt_ok = (tt_min <= tai_trong_xe_tan <= tt_max) if has_weight_limit else True

                        if ldk == "giao_diem_them" and facts.get("so_diem_giao_them", 0) > 0:
                            km_min = float(dk.get("km_min", 0.0))
                            km_max = float(dk.get("km_max", 9999.0))
                            km = facts.get("so_km_phat_sinh", 0.0)
                            if (km_min <= km <= km_max) and is_tt_ok:
                                kieu_tinh = str(dk.get("kieu_tinh", "")).strip().lower()
                                if kieu_tinh == "phan_tram_diem_xa_nhat":
                                    tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                                else:
                                    tien_item = gia * facts["so_diem_giao_them"]
                                ly_do = f"Giao {facts['so_diem_giao_them']} điểm, {km}km"

                        elif ldk == "boc_xep" and facts.get("is_boc_xep") and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = f"Bốc xếp {tai_trong_xe_tan:g}T"

                        elif ldk == "ve_khuya" and facts.get("is_ve_khuya") and not is_huy and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = f"Về khuya {tai_trong_xe_tan:g}T"

                        elif ldk in ["nang_ha_cont", "phi_qua_cang"] and facts.get("cang_nang_ha"):
                            cang_dk = str(dk.get("cang", "")).strip().lower()
                            cang_fact = str(facts.get("cang_nang_ha", "")).strip().lower()
                            if cang_dk == cang_fact:
                                tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                                ly_do = f"Qua cảng/Nâng hạ {dk.get('cang')}"

                        elif ldk == "phu_thu_chu_nhat" and facts.get("is_chu_nhat") and not is_huy and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = "Phụ thu Chủ Nhật"

                        elif ldk == "lay_seal_som" and facts.get("is_lay_seal_som") and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = "Lấy seal/cont sớm 1 ngày"

                        elif ldk == "lam_hang_cang" and facts.get("is_lam_hang_cang") and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = "Làm hàng cảng"

                        elif ldk in ["chuyen_cont_rong", "ha_cont_rong", "lay_cont_rong", "ha_xa_trai_tuyen"] and facts.get("is_cont_rong") and is_tt_ok:
                            nghiep_vu = str(dk.get("nghiep_vu", "")).strip().lower()
                            loai_text_ui = str(facts.get("loai_cont_rong_text", "")).lower()
                            is_match = True

                            if ldk == "ha_cont_rong" and ("lấy" in loai_text_ui or "lay " in loai_text_ui):
                                is_match = False
                            if ldk == "lay_cont_rong" and ("hạ" in loai_text_ui or "ha " in loai_text_ui):
                                is_match = False
                            if ldk == "ha_xa_trai_tuyen" and ("lấy" in loai_text_ui or "lay " in loai_text_ui):
                                is_match = False

                            is_tt_fact = facts.get("is_cont_rong_trai_tuyen", False)
                            is_tt_json = nghiep_vu == "trai_tuyen" or ldk == "ha_xa_trai_tuyen"
                            if is_tt_json != is_tt_fact:
                                is_match = False

                            if is_match:
                                tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                                ly_do = f"{facts.get('loai_cont_rong_text', 'Xử lý Cont rỗng')}"

                        elif ldk == "neo_xe_tai" and facts.get("so_ngay_neo_xe", 0) > 0 and is_tt_ok:
                            so_ngay = facts["so_ngay_neo_xe"]
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu) * so_ngay
                            ly_do = f"Neo Xe tải {so_ngay:g} ngày"

                        elif ldk == "neo_xe_tai_nha_may" and facts.get("so_ngay_neo_xe_nha_may", 0) > 0 and is_tt_ok:
                            so_ngay = facts["so_ngay_neo_xe_nha_may"]
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu) * so_ngay
                            ly_do = f"Neo Xe tải Nhà máy {so_ngay:g} ngày"

                        elif ldk == "neo_cont" and facts.get("so_ngay_neo_cont", 0) > 0 and is_tt_ok:
                            so_ngay = facts["so_ngay_neo_cont"]
                            chieu_dk = str(dk.get("chieu", "")).strip().lower()
                            chieu_fact = str(facts.get("chieu_cont", "")).strip().lower()
                            if not chieu_dk or chieu_dk == chieu_fact:
                                tien_item = tinh_tien_goc(gia, loai, doanh_thu) * so_ngay
                                ly_do = f"Neo Container {so_ngay:g} ngày"
                                if chieu_dk:
                                    ly_do += f" (Chiều {chieu_fact.title()})"
                                    ldk_key = f"{ldk}_{chieu_fact}"

                        elif ldk == "huy_chuyen" and is_huy and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = "Hủy chuyến"

                        elif ldk == "qua_tai_cont" and facts.get("is_overload_cont") and is_tt_ok:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = "Quá tải cont"

                        elif ldk == "xe_may" and facts.get("is_xe_may_cong_kenh"):
                            if str(dk.get("nghiep_vu", "")).strip().lower() == "cong_kenh":
                                tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                                ly_do = "Xe máy chở cồng kềnh/nặng"

                        elif ldk == "phu_phi_khac" or "khác khu" in ten_pp.lower() or "khac khu" in ten_pp.lower():
                            if facts.get("is_giao_khac_khu"):
                                tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                                ly_do = "Giao khác khu nội bộ"

                    except Exception:
                        pass
                else:
                    tl = ten_pp.lower()
                    ldk_key = "text_match_" + tl
                    if ("neo xe tải nhà máy" in tl or "neo xe tai nha may" in tl) and facts.get("so_ngay_neo_xe_nha_may", 0) > 0:
                        so_ngay = facts["so_ngay_neo_xe_nha_may"]
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu) * so_ngay
                        ly_do = f"Neo Xe tải Nhà máy {so_ngay:g} ngày"
                    elif ("neo xe tải" in tl or "neo xe tai" in tl) and facts.get("so_ngay_neo_xe", 0) > 0:
                        so_ngay = facts["so_ngay_neo_xe"]
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu) * so_ngay
                        ly_do = f"Neo Xe tải {so_ngay:g} ngày"
                    elif "neo cont" in tl and facts.get("so_ngay_neo_cont", 0) > 0:
                        so_ngay = facts["so_ngay_neo_cont"]
                        chieu_fact = str(facts.get("chieu_cont", "")).strip().lower()
                        is_match = True
                        if ("nhập" in tl or "nhap" in tl) and chieu_fact != "nhap":
                            is_match = False
                        if ("xuất" in tl or "xuat" in tl) and chieu_fact != "xuat":
                            is_match = False
                        if is_match:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu) * so_ngay
                            ly_do = f"Neo Container {so_ngay:g} ngày"
                            if chieu_fact:
                                ly_do += f" (Chiều {chieu_fact.title()})"
                                ldk_key = f"text_match_neocont_{chieu_fact}"
                    elif is_huy and ("huỷ" in tl or "hủy" in tl):
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                        ly_do = "Hủy chuyến"
                    elif facts.get("is_xe_may_cong_kenh") and ("cồng kềnh" in tl or "cong kenh" in tl or "hàng nặng" in tl):
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                        ly_do = "Xe máy chở cồng kềnh/nặng"
                    elif facts.get("is_chu_nhat") and not is_huy and ("chủ nhật" in tl or "chu nhat" in tl):
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                        ly_do = "Phụ thu Chủ Nhật"
                    elif facts.get("is_lay_seal_som") and ("seal sớm" in tl or "seal som" in tl or "trước 1 ngày" in tl):
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                        ly_do = "Lấy seal/cont sớm 1 ngày"
                    elif facts.get("is_cont_rong") and ("cont rỗng" in tl or "cont rong" in tl or "trái tuyến" in tl or "trai tuyen" in tl):
                        loai_text = str(facts.get("loai_cont_rong_text", "")).lower()
                        is_match = True
                        if "lấy" in loai_text and "hạ" in tl:
                            is_match = False
                        if "hạ" in loai_text and ("lấy" in tl or "lay " in tl):
                            is_match = False
                        is_tt_fee = "trái tuyến" in tl or "trai tuyen" in tl
                        is_tt_fact = facts.get("is_cont_rong_trai_tuyen", False)
                        if is_tt_fact != is_tt_fee:
                            is_match = False
                        if is_match:
                            tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                            ly_do = f"{facts.get('loai_cont_rong_text', 'Xử lý Cont rỗng')}"
                    elif facts.get("is_giao_khac_khu") and ("khác khu" in tl or "khac khu" in tl):
                        tien_item = tinh_tien_goc(gia, loai, doanh_thu)
                        ly_do = "Giao khác khu nội bộ"

                if tien_item > 0:
                    matched_candidates.append(
                        {
                            "ldk": ldk_key,
                            "ten_pp": ten_pp,
                            "tien": tien_item,
                            "ly_do": ly_do,
                            "range_size": range_size,
                        }
                    )

        final_fees = []
        best_per_ldk = {}
        for cand in matched_candidates:
            c_ldk = cand["ldk"]
            if c_ldk == "phu_phi_khac" or c_ldk.startswith("text_match_"):
                final_fees.append(cand)
            elif c_ldk not in best_per_ldk or cand["range_size"] < best_per_ldk[c_ldk]["range_size"]:
                best_per_ldk[c_ldk] = cand

        final_fees.extend(best_per_ldk.values())

        for f in final_fees:
            tong_tien_tu_dong += f["tien"]
            ghi_chu_tu_dong.append(f"{f['ten_pp']}: {f['tien']:,.0f}đ ({f['ly_do']})")

    except Exception as e:
        print(f"Lỗi DB Phụ phí: {e}")

    return tong_tien_tu_dong, ghi_chu_tu_dong


def tinh_phu_cap_tai_xe(db_instance, xe_id, danh_sach_tieu_chi_id):
    """Tính phụ cấp tài xế dùng dữ liệu ma trận đã cache để tối ưu hiệu năng."""
    if not danh_sach_tieu_chi_id or pd.isna(xe_id) or not xe_id:
        return 0.0, ""
    try:
        df_xe = get_cached_master_data("SELECT tai_trong_thiet_ke FROM xe WHERE id = %s", (int(xe_id),))
        if not isinstance(df_xe, pd.DataFrame) or df_xe.empty:
            return 0.0, ""
        tai_trong = float(df_xe.iloc[0]["tai_trong_thiet_ke"] or 0)
        if tai_trong >= 50:
            tai_trong = tai_trong / 1000.0

        df_khung = get_cached_master_data(
            "SELECT id FROM dm_tai_trong_phu_cap WHERE tai_trong_min <= %s AND tai_trong_max >= %s ORDER BY tai_trong_min ASC LIMIT 1",
            (tai_trong, tai_trong),
        )
        if not isinstance(df_khung, pd.DataFrame) or df_khung.empty:
            return 0.0, ""
        tt_id = int(df_khung.iloc[0]["id"])

        df_matrix = get_cached_master_data(
            """
            SELECT mt.tai_trong_id, mt.tieu_chi_id, mt.so_tien, tc.ten_tieu_chi
            FROM ma_tran_phu_cap mt
            JOIN dm_tieu_chi_phu_cap tc ON mt.tieu_chi_id = tc.id
            """
        )
        if not isinstance(df_matrix, pd.DataFrame) or df_matrix.empty:
            return 0.0, ""

        df_match = df_matrix[
            (df_matrix["tai_trong_id"].astype(int) == tt_id)
            & (df_matrix["tieu_chi_id"].astype(int).isin([int(x) for x in danh_sach_tieu_chi_id]))
        ]

        tong_tien = 0.0
        dien_giai = []
        for _, r in df_match.iterrows():
            so_tien = float(r["so_tien"] or 0)
            tong_tien += so_tien
            dien_giai.append(f"{r['ten_tieu_chi']} (+{so_tien:,.0f}đ)")

        return tong_tien, " | ".join(dien_giai)
    except Exception as e:
        print(f"Lỗi tính phụ cấp: {e}")
        return 0.0, ""


def loc_tieu_chi_phu_cap_tu_dong(kc_auto: float, lo_trinh: str, is_hang_ve: bool) -> list:
    """Tự động đề xuất danh sách ID tiêu chí phụ cấp dựa theo khoảng cách và chiều hàng."""
    auto_tc_ids = []
    if kc_auto <= 0:
        return auto_tc_ids
    try:
        df_find_tc = get_cached_master_data(
            "SELECT id, ten_tieu_chi FROM dm_tieu_chi_phu_cap WHERE %s >= km_min AND %s <= km_max",
            (kc_auto, kc_auto),
        )
        if isinstance(df_find_tc, pd.DataFrame) and not df_find_tc.empty:
            lo_trinh_lower = lo_trinh.lower()
            ds_dia_danh = [
                "nhơn trạch", "cát lái", "cái mép", "hiệp phước", "vict", "sóng thần",
                "mỹ phước", "ngoại quan", "phú hữu", "bến lức", "đức hòa", "củ chi",
                "daklak", "đắk lắk", "biên hoà", "tbs",
            ]
            phu_dinh_kws = [
                "không nhận hàng về", "khong nhan hang ve", "không có hàng về", "khong co hang ve",
                "không hàng về", "khong hang ve", "1 chiều", "1 chieu", "một chiều", "mot chieu",
                "giao đi", "giao di",
            ]
            khang_dinh_kws = ["hàng về", "hang ve", "2 chiều", "2 chieu", "hai chiều", "hai chieu", "nhận về", "nhan ve"]

            for _, r_tc in df_find_tc.iterrows():
                tc_id = int(r_tc["id"])
                ten_tc = str(r_tc["ten_tieu_chi"]).lower()

                if any((dd in ten_tc) and (dd not in lo_trinh_lower) for dd in ds_dia_danh):
                    continue

                is_khong_ve = any(kw in ten_tc for kw in phu_dinh_kws)
                is_co_ve = any(kw in ten_tc for kw in khang_dinh_kws) and not is_khong_ve

                if is_hang_ve:
                    if is_co_ve or (not is_co_ve and not is_khong_ve):
                        auto_tc_ids.append(tc_id)
                else:
                    if is_khong_ve or (not is_co_ve and not is_khong_ve):
                        auto_tc_ids.append(tc_id)
    except Exception:
        pass
    return auto_tc_ids


def _resolve_khach_hang_id(kh_id_raw, ten_kh):
    kh_id = int(float(kh_id_raw)) if pd.notna(kh_id_raw) and str(kh_id_raw).strip() != "" else None
    if not kh_id and pd.notna(ten_kh) and str(ten_kh).strip():
        df_find_kh = get_cached_master_data(
            "SELECT id FROM khach_hang WHERE ten_khach_hang LIKE %s LIMIT 1",
            (f"%{str(ten_kh).strip()}%",),
        )
        if isinstance(df_find_kh, pd.DataFrame) and not df_find_kh.empty:
            kh_id = int(df_find_kh.iloc[0]["id"])
    return kh_id


# ==========================================
# TAB 1: QUYẾT TOÁN ĐƠN CHUYẾN
# ==========================================
with tab1:
    tao_tieu_de_kem_nut_refresh("📋 Quyết toán và cập nhật chi phí chuyến đi", "ref_tab1")

    @st.fragment
    def vung_thao_tac_quyet_toan_chuyen_di():
        try:
            if "reset_chuyen_form" not in st.session_state:
                st.session_state["reset_chuyen_form"] = 0

            cache_key_cd = f"df_cd_cache_{st.session_state['reset_chuyen_form']}"
            if cache_key_cd not in st.session_state:
                sql_load = """
                    SELECT cd.id, cd.ngay_chuyen_di, cd.ten_khach_hang, cd.khach_hang_id, cd.xe_id,
                        COALESCE(x.bien_so_xe, cd.bien_so_xe_ngoai) AS bien_so_xe,
                        CAST(x.tai_trong_thiet_ke AS FLOAT) AS tai_trong,
                        x.loai_xe, x.quy_cach_thung, cd.loai_hinh_xe, cd.ghi_chu,
                        COALESCE(nv.ho_ten, cd.tai_xe_ngoai_ten) AS ten_tai_xe,
                        cd.trang_thai_chuyen, cd.doanh_thu, cd.dia_diem_giao_nhan,
                        cd.cong_chuyen, cd.tien_them,
                        cd.phi_hai_quan, cd.phi_boc_xep, cd.phi_khac, cd.ghi_chu_quyet_toan,
                        cd.is_gop_chuyen, cd.stt_chuyen_ghep, cd.is_ve_khuya, cd.khoi_luong_kg, cd.the_tich_cbm, cd.is_hang_tra_ve,
                        cd.is_thue_ngoai, cd.chi_phi_thue_ngoai, cd.hinh_thuc_thanh_toan_ngoai,
                        cd.chuyen_goc_id
                    FROM chuyen_di cd
                    LEFT JOIN xe x ON cd.xe_id = x.id
                    LEFT JOIN chuyen_di_tai_xe ctx ON cd.id = ctx.chuyen_di_id AND ctx.loai_tai_xe = 'Tai_Chinh'
                    LEFT JOIN nhan_vien nv ON ctx.tai_xe_id = nv.id
                    WHERE cd.trang_thai_chuyen IN ('Tao_Moi', 'Dang_Di', 'Quyet_Toan')
                        OR (
                            cd.trang_thai_chuyen = 'Hoan_Thanh'
                            AND (cd.doanh_thu IS NULL OR cd.doanh_thu <= 0)
                            AND cd.chuyen_goc_id IS NULL
                            AND COALESCE(cd.ghi_chu_quyet_toan, '') NOT LIKE '%KHÁCH HỦY CHUYẾN%'
                        )
                        OR (cd.trang_thai_chuyen = 'Hoan_Thanh' AND cd.chuyen_goc_id IS NOT NULL AND cd.ghi_chu LIKE '%WAIT_QUYET_TOAN%')
                    ORDER BY cd.ngay_chuyen_di DESC
                """
                st.session_state[cache_key_cd] = db.execute_query(sql_load)

            df_cd = st.session_state[cache_key_cd]

            if isinstance(df_cd, pd.DataFrame) and not df_cd.empty:
                trip_options = {}
                for _, row in df_cd.iterrows():
                    ten_kh_rut_gon = re.sub(r"(?i)công ty tnhh\s*|cty tnhh\s*|công ty\s*", "", str(row["ten_khach_hang"])).strip()
                    lo_trinh_gon = re.sub(r"(?i)công ty tnhh\s*|cty tnhh\s*|công ty\s*", "", str(row["dia_diem_giao_nhan"])).strip()
                    is_ngoai = int(row.get("is_thue_ngoai", 0) or 0) == 1
                    kieu_xe = "Thuê ngoài" if is_ngoai else "Nội bộ"
                    bien_so_hien_thi = str(row["bien_so_xe"]) if pd.notna(row["bien_so_xe"]) else "Không có BKS"
                    cg_id = row.get("chuyen_goc_id")
                    tag_phu = f"🔗 [PHỤ CỦA #{int(cg_id)}] " if pd.notna(cg_id) else "⭐ [CHÍNH] "

                    trip_options[row["id"]] = (
                        f"{tag_phu}Mã: {row['id']} | Ngày: {row['ngay_chuyen_di']} | "
                        f"Khách: {ten_kh_rut_gon} | Lộ trình: {lo_trinh_gon} | "
                        f"Xe: {bien_so_hien_thi} ({kieu_xe}) | TX: {row['ten_tai_xe']}"
                    )

                cd_id = st.selectbox(
                    "🔍 Chọn chuyến đi đang chờ quyết toán:",
                    options=list(trip_options.keys()),
                    format_func=lambda x: trip_options[x],
                    index=None,
                    placeholder="-- Vui lòng click chọn 1 chuyến đi --",
                    key=f"sel_trip_{st.session_state['reset_chuyen_form']}",
                )

                if cd_id is None:
                    st.info("👆 Vui lòng chọn một chuyến đi từ danh sách bên trên để tiến hành khai báo quyết toán.")
                    return

                row_sel = df_cd[df_cd["id"] == cd_id].iloc[0]
                is_thue_ngoai = bool(row_sel.get("is_thue_ngoai", 0))
                chuyen_goc_id_val = row_sel.get("chuyen_goc_id")
                is_chuyen_phu = pd.notna(chuyen_goc_id_val)

                if is_chuyen_phu:
                    st.info(
                        f"🔒 **ĐÂY LÀ CHUYẾN PHỤ (Ghép chung đơn hàng với chuyến gốc #{int(chuyen_goc_id_val)}).** "
                        "Hệ thống sẽ tự động ép doanh thu về 0đ để tránh nhân đôi số liệu kế toán. Bạn chỉ cần cập nhật chi phí."
                    )

                kh_id_qt = _resolve_khach_hang_id(row_sel.get("khach_hang_id"), row_sel.get("ten_khach_hang"))

                st.markdown("##### 📦 Khai báo Tính chất Hàng hóa & Container")
                db_ghi_chu = str(row_sel.get("ghi_chu", ""))
                loai_cont_default = "Thường"
                chieu_cont_default = "Không phân biệt"

                match_cont = re.search(r"\[CONT:.*?\| LOAI:\s*(.*?)\s*\| CHIEU:\s*(.*?)\s*\]", db_ghi_chu)
                if match_cont:
                    loai_cont_default = match_cont.group(1).strip()
                    chieu_cont_raw = match_cont.group(2).strip()
                    if chieu_cont_raw in ["Nhập", "Xuất"]:
                        chieu_cont_default = chieu_cont_raw

                cont_opts = ["Thường", "20HC", "20", "40", "20DC", "40DC", "40HC", "45HC", "20RF", "40RF", "Khác"]
                if loai_cont_default not in cont_opts and loai_cont_default != "Thường":
                    cont_opts.append(loai_cont_default)

                col_hh1, col_hh2, col_hh3, col_hh4 = st.columns(4)
                loai_hang_ui = col_hh1.selectbox("Tính chất hàng", options=["Thường", "Nguy hiểm"], key=f"lh_{cd_id}")
                loai_cont_ui = col_hh2.selectbox(
                    "Loại Container",
                    options=cont_opts,
                    index=cont_opts.index(loai_cont_default) if loai_cont_default in cont_opts else 0,
                    key=f"lc_{cd_id}",
                )
                chieu_opts = ["Không phân biệt", "Nhập", "Xuất"]
                chieu_cont_ui = col_hh3.selectbox(
                    "Chiều Cont",
                    options=chieu_opts,
                    index=chieu_opts.index(chieu_cont_default) if chieu_cont_default in chieu_opts else 0,
                    key=f"chieu_{cd_id}",
                )
                raw_is_ve = row_sel.get("is_hang_tra_ve", 0)
                is_hang_ve_db_val = bool(int(raw_is_ve) if pd.notna(raw_is_ve) else 0)
                is_hang_ve_ui = col_hh4.checkbox("🔄 Chở hàng về (Lấy giá 2 chiều)", value=is_hang_ve_db_val, key=f"is_ve_{cd_id}")

                st.markdown("##### 🚚 Khai báo Bao Chuyến (Cước cố định, ví dụ như JIFA)")
                col_bc1, col_bc2 = st.columns(2)
                is_bao_chuyen_ui = col_bc1.checkbox("📦 Chuyến đi này là Hàng Bao Chuyến: JIFA..", key=f"is_bao_{cd_id}")
                loai_xe_bao_ui = (
                    col_bc2.radio("Phân loại xe bao chuyến:", ["Xe Tải", "Container"], horizontal=True, key=f"loai_bao_{cd_id}")
                    if is_bao_chuyen_ui
                    else None
                )

                dt_raw = row_sel.get("doanh_thu")
                doanh_thu_hien_tai = 0.0 if pd.isna(dt_raw) or dt_raw == "" else float(dt_raw)
                if is_chuyen_phu:
                    doanh_thu_hien_tai = 0.0

                lo_trinh_hien_tai = str(row_sel.get("dia_diem_giao_nhan", ""))
                ddi_save, dden_save = tach_diem_di_den(lo_trinh_hien_tai)

                booked_kg = float(row_sel.get("khoi_luong_kg", 0.0) or 0.0)
                booked_cbm = float(row_sel.get("the_tich_cbm", 0.0) or 0.0)
                tt_xe_tan = (booked_kg / 1000.0) if booked_kg > 0 else 0.0
                if tt_xe_tan <= 0:
                    tt_xe_float = float(row_sel.get("tai_trong", 99.0) or 99.0)
                    tt_xe_tan = (tt_xe_float / 1000.0) if tt_xe_float >= 50 else tt_xe_float

                has_route_in_db = False
                matched_khoang_cach = 0.0

                if kh_id_qt and ddi_save and dden_save and not is_chuyen_phu:
                    text_ctx = f"{row_sel.get('loai_hinh_xe', '')} {row_sel.get('loai_xe', '')} {row_sel.get('quy_cach_thung', '')} {row_sel.get('ghi_chu', '')}"
                    has_route_in_db, _, matched_price_ve, tong_cuoc, matched_khoang_cach = tra_cuu_bang_gia_tu_dong(
                        kh_id=kh_id_qt,
                        lo_trinh=lo_trinh_hien_tai,
                        tt_xe_tan=tt_xe_tan,
                        booked_cbm=booked_cbm,
                        is_hang_ve=is_hang_ve_ui,
                        is_bao_chuyen=is_bao_chuyen_ui,
                        loai_xe_bao=loai_xe_bao_ui or "Xe Tải",
                        loai_hang=loai_hang_ui,
                        loai_cont=loai_cont_ui,
                        is_ghep=int(row_sel.get("is_gop_chuyen") or 0),
                        stt_ghep=int(row_sel.get("stt_chuyen_ghep") or 1),
                        is_thue_ngoai=is_thue_ngoai,
                        text_context=text_ctx,
                    )
                    if is_hang_ve_ui and matched_price_ve > 0:
                        st.session_state[f"note_ve_{cd_id}"] = "[Có doanh thu hướng về]"
                    elif f"note_ve_{cd_id}" in st.session_state:
                        del st.session_state[f"note_ve_{cd_id}"]

                    if tong_cuoc > 0 and (doanh_thu_hien_tai == 0 or (is_hang_ve_ui != is_hang_ve_db_val)):
                        doanh_thu_hien_tai = tong_cuoc

                with st.form(key=f"form_qt_{st.session_state['reset_chuyen_form']}", clear_on_submit=True):
                    st.markdown(f"##### 📍 1. Chi phí vận hành {'[THUÊ NGOÀI]' if is_thue_ngoai else '[NỘI BỘ]'}")
                    edit_cong_ty = st.text_input("Tên Khách hàng / Công ty", value=str(row_sel.get("ten_khach_hang") or ""))

                    show_save_rate = False
                    if not is_chuyen_phu:
                        if doanh_thu_hien_tai > 0:
                            if is_hang_ve_ui and st.session_state.get(f"note_ve_{cd_id}"):
                                st.success(f"💡 HỆ THỐNG ĐÃ XÁC NHẬN TỔNG CƯỚC 2 CHIỀU (ĐI + VỀ): **{doanh_thu_hien_tai:,.0f} VNĐ**")
                            else:
                                st.success(f"💡 HỆ THỐNG ĐÃ XÁC NHẬN CƯỚC BẢNG GIÁ: **{doanh_thu_hien_tai:,.0f} VNĐ**")
                        elif has_route_in_db:
                            st.warning(f"⚠️ Tuyến đường đã có trong Bảng giá nhưng **lệch tải trọng/quy cách** ({tt_xe_tan} Tấn). Vui lòng tự nhập cước và lưu lại!")
                            show_save_rate = True
                        else:
                            st.warning("⚠️ Tuyến đường này chưa có trong Bảng giá. Vui lòng tự nhập cước vào ô bên dưới:")

                    label_dt_html = (
                        "<p style='color: #0b5394; font-weight: bold; margin-bottom: 2px;'>Doanh thu cước khách (VNĐ) - TỔNG 2 CHIỀU:</p>"
                        if (is_hang_ve_ui and st.session_state.get(f"note_ve_{cd_id}"))
                        else "<p style='color: #0b5394; font-weight: bold; margin-bottom: 2px;'>Doanh thu cước khách (VNĐ):</p>"
                    )
                    st.markdown(label_dt_html, unsafe_allow_html=True)

                    dynamic_key = f"dt_input_{cd_id}_{is_hang_ve_ui}_{is_bao_chuyen_ui}_{loai_xe_bao_ui}_{loai_hang_ui}_{loai_cont_ui}"
                    doanh_thu_input = st.text_input(
                        label="Doanh thu cước khách",
                        value=f"{doanh_thu_hien_tai:,.0f}" if doanh_thu_hien_tai > 0 else ("0" if is_chuyen_phu else ""),
                        placeholder="0",
                        key=dynamic_key,
                        disabled=is_chuyen_phu,
                        label_visibility="collapsed",
                    )

                    is_save_to_rc = False
                    if show_save_rate and not is_chuyen_phu:
                        is_save_to_rc = st.checkbox(f"💾 Lưu mức giá này cho tải trọng {tt_xe_tan}T vào Bảng giá (rate_cards)", value=True)

                    if not is_thue_ngoai:
                        chi_phi_ngoai_input = ""
                        hinh_thuc_thanh_toan_ngoai = "Cong_No"
                    else:
                        col_n1, col_n2 = st.columns(2)
                        chi_phi_ngoai_val = float(row_sel.get("chi_phi_thue_ngoai", 0) or 0)
                        chi_phi_ngoai_input = col_n1.text_input(
                            "Chi phí thuê xe ngoài (VNĐ)*",
                            value=f"{chi_phi_ngoai_val:,.0f}" if chi_phi_ngoai_val > 0 else "",
                            placeholder="0",
                        )
                        tt_opts = ["Cong_No", "Tien_Mat"]
                        def_idx = (
                            tt_opts.index(row_sel["hinh_thuc_thanh_toan_ngoai"])
                            if pd.notna(row_sel.get("hinh_thuc_thanh_toan_ngoai")) and row_sel["hinh_thuc_thanh_toan_ngoai"] in tt_opts
                            else 0
                        )
                        hinh_thuc_thanh_toan_ngoai = col_n2.selectbox(
                            "Hình thức thanh toán",
                            options=tt_opts,
                            index=def_idx,
                            format_func=lambda x: "Công nợ" if x == "Cong_No" else "Tiền mặt",
                        )

                    st.divider()
                    st.markdown("##### 🤖 2. Khai báo phát sinh (AI sẽ tự động tính ra Phụ phí)")

                    c_f1, c_f2, c_f3, c_f4 = st.columns(4)
                    f_km = c_f1.number_input("🛣️ Số KM đi lố", min_value=0.0, value=None, placeholder="0", step=1.0, format="%g")
                    f_diem = c_f2.number_input("📍 Số điểm giao thêm", min_value=0, value=None, placeholder="0", step=1)
                    f_neo_xe = c_f3.number_input("⏳ Số ngày neo xe tải", min_value=0, value=None, placeholder="0", step=1)
                    f_neo_cont = c_f4.number_input("🧊 Số ngày neo Cont", min_value=0, value=None, placeholder="0", step=1)

                    c_f5, c_f6, c_f7, c_f8 = st.columns(4)
                    f_boc = c_f5.checkbox("📦 Có bốc xếp")
                    f_overload_cont = c_f6.checkbox("🛂 Quá tải Cont")
                    f_xe_may_cong_kenh = c_f7.checkbox("🛵 Xe máy cồng kềnh")
                    f_huy = c_f8.checkbox(
                        "❌ Khách Hủy chuyến",
                        help="Tick nếu khách hủy chuyến: Doanh thu chốt = 0đ, chỉ tính phụ phí hủy chuyến theo cấu hình khách hàng.",
                    )

                    c_f9, c_f10, c_f11, c_f12 = st.columns(4)
                    f_seal = c_f9.checkbox("🔒 Lấy Seal sớm 1 ngày")
                    f_khac_khu = c_f10.checkbox("🏢 Giao khác khu")
                    f_lam_hang_cang = c_f11.checkbox("📦 Có làm hàng cảng")
                    f_cang = c_f12.selectbox("⚓ Nâng hạ/Qua cảng", options=["", "Dong_Nai", "Hiep_Phuoc", "VICT", "Cai_Mep"])

                    c_f13, c_f14, _ = st.columns([1.2, 1.2, 1.6])
                    f_cont_rong = c_f13.selectbox(
                        "🔄 Xử lý Cont rỗng",
                        options=["Không", "Lấy Cont rỗng", "Hạ Cont rỗng", "Lấy Cont rỗng trái tuyến", "Hạ Cont rỗng trái tuyến"],
                    )
                    f_neo_xe_nha_may = c_f14.number_input("🏭 Neo xe tại Nhà máy (ngày)", min_value=0, value=None, placeholder="0", step=1)

                    st.divider()
                    selected_tc_ids = []
                    if not is_thue_ngoai:
                        st.markdown("##### 🎁 3. Khai báo Phụ cấp Tài xế (Tài xế hưởng lương cố định + phụ cấp)")
                        auto_tc_ids = loc_tieu_chi_phu_cap_tu_dong(matched_khoang_cach, lo_trinh_hien_tai, is_hang_ve_ui)

                        prev_is_ve_key = f"prev_is_ve_{cd_id}"
                        is_ve_changed = st.session_state.get(prev_is_ve_key) != is_hang_ve_ui
                        if is_ve_changed:
                            st.session_state[prev_is_ve_key] = is_hang_ve_ui

                        df_tc = get_cached_master_data("SELECT id, ten_tieu_chi FROM dm_tieu_chi_phu_cap")
                        if isinstance(df_tc, pd.DataFrame) and not df_tc.empty:
                            tc_cols = st.columns(2)
                            for i, r_tc in df_tc.iterrows():
                                tc_id = int(r_tc["id"])
                                is_checked = tc_id in auto_tc_ids
                                tc_widget_key = f"tc_{cd_id}_{tc_id}"
                                if is_ve_changed:
                                    st.session_state[tc_widget_key] = is_checked
                                if tc_cols[i % 2].checkbox(r_tc["ten_tieu_chi"].upper(), value=is_checked, key=tc_widget_key):
                                    selected_tc_ids.append(tc_id)

                    st.divider()
                    st.markdown("##### 🧾 4. Quyết toán Phí thủ công & Ghi chú")
                    col3_1, col3_2, col3_3 = st.columns(3)
                    val_hq = float(row_sel.get("phi_hai_quan", 0) or 0)
                    val_bx = float(row_sel.get("phi_boc_xep", 0) or 0)
                    val_k = float(row_sel.get("phi_khac", 0) or 0)

                    num_hq = col3_1.text_input("Phí Hải Quan/Bến bãi (Nhập tay)", value=f"{val_hq:,.0f}" if val_hq > 0 else "", placeholder="0")
                    num_bx = col3_2.text_input("Phí Bốc Xếp (Nhập tay)", value=f"{val_bx:,.0f}" if val_bx > 0 else "", placeholder="0")
                    num_k = col3_3.text_input("Phí Khác (Nhập tay)", value=f"{val_k:,.0f}" if val_k > 0 else "", placeholder="0")

                    gc_hien_thi = "" if pd.isna(row_sel.get("ghi_chu_quyet_toan")) else str(row_sel.get("ghi_chu_quyet_toan", ""))
                    note_ve = st.session_state.get(f"note_ve_{cd_id}", "")
                    if note_ve and note_ve not in gc_hien_thi:
                        gc_hien_thi = (gc_hien_thi + " " + note_ve).strip()

                    edit_gc = st.text_input("Ghi chú quyết toán", value=gc_hien_thi, placeholder="Nhập thêm ghi chú nếu cần...")

                    st.markdown("##### 🛡️ Xác nhận thao tác")
                    xac_nhan_chot = st.checkbox("⚠️ TÔI XÁC NHẬN SỐ LIỆU LÀ HỢP LÝ VÀ ĐỒNG Ý CHỐT SỔ CHUYẾN ĐI.")

                    b1, b2 = st.columns(2)
                    submit_chot = b1.form_submit_button("🏁 CHỐT SỔ CHUYẾN ĐI", type="primary")
                    submit_xoa = b2.form_submit_button("🗑️ XÓA CHUYẾN ĐI")

                    if submit_chot:
                        if not xac_nhan_chot:
                            st.error("✋ HỆ THỐNG ĐÃ CHẶN: Vui lòng tick vào ô 'Tôi xác nhận...' trước khi chốt sổ!")
                        else:
                            try:
                                st.toast("✅ Đang lưu số liệu bạn vui lòng đợi nha:")
                                raw_dt_nhap = parse_money_input(doanh_thu_input)
                                doanh_thu_goc = raw_dt_nhap if raw_dt_nhap > 0 else doanh_thu_hien_tai

                                if is_chuyen_phu:
                                    doanh_thu_val = 0.0
                                    doanh_thu_tinh_phi = doanh_thu_goc
                                    if doanh_thu_tinh_phi == 0 and pd.notna(chuyen_goc_id_val):
                                        df_goc = db.execute_query(
                                            "SELECT doanh_thu FROM chuyen_di WHERE id = %s",
                                            (int(chuyen_goc_id_val),),
                                        )
                                        if isinstance(df_goc, pd.DataFrame) and not df_goc.empty:
                                            doanh_thu_tinh_phi = float(df_goc.iloc[0]["doanh_thu"] or 0.0)
                                elif f_huy:
                                    # Khách hủy chuyến: Doanh thu thực thu = 0đ, giữ cước gốc làm căn cứ tính phụ phí hủy (%)
                                    doanh_thu_val = 0.0
                                    doanh_thu_tinh_phi = doanh_thu_goc
                                else:
                                    doanh_thu_val = doanh_thu_goc
                                    doanh_thu_tinh_phi = doanh_thu_val

                                phi_khac_nhap_tay = parse_money_input(num_k)
                                phi_bx_nhap_tay = parse_money_input(num_bx)
                                phi_hq_nhap_tay = parse_money_input(num_hq)

                                ngay_chd = row_sel.get("ngay_chuyen_di")
                                is_chu_nhat = False
                                if pd.notna(ngay_chd):
                                    try:
                                        is_chu_nhat = (
                                            ngay_chd.weekday() == 6
                                            if hasattr(ngay_chd, "weekday")
                                            else pd.to_datetime(ngay_chd).weekday() == 6
                                        )
                                    except Exception:
                                        pass

                                facts_dict = {
                                    "so_km_phat_sinh": f_km or 0.0,
                                    "so_diem_giao_them": f_diem or 0,
                                    "so_ngay_neo_xe": f_neo_xe or 0,
                                    "so_ngay_neo_xe_nha_may": f_neo_xe_nha_may or 0,
                                    "so_ngay_neo_cont": f_neo_cont or 0,
                                    "is_huy_chuyen": f_huy,
                                    "is_boc_xep": f_boc,
                                    "is_ve_khuya": bool(row_sel.get("is_ve_khuya", 0)),
                                    "is_overload_cont": f_overload_cont,
                                    "is_xe_may_cong_kenh": f_xe_may_cong_kenh,
                                    "cang_nang_ha": f_cang,
                                    "chieu_cont": "nhap" if chieu_cont_ui == "Nhập" else ("xuat" if chieu_cont_ui == "Xuất" else ""),
                                    "is_lay_seal_som": f_seal,
                                    "is_giao_khac_khu": f_khac_khu,
                                    "is_cont_rong": f_cont_rong != "Không",
                                    "is_cont_rong_trai_tuyen": "trái tuyến" in f_cont_rong.lower(),
                                    "loai_cont_rong_text": f_cont_rong,
                                    "is_lam_hang_cang": f_lam_hang_cang,
                                    "is_hang_tra_ve": is_hang_ve_ui,
                                    "is_chu_nhat": is_chu_nhat,
                                }

                                tong_phi_ai, chuoi_ghi_chu_ai = rule_engine_calc(kh_id_qt, tt_xe_tan, doanh_thu_tinh_phi, facts_dict, db)
                                tien_phu_cap_tx, chuoi_phu_cap_tx = tinh_phu_cap_tai_xe(db, row_sel.get("xe_id"), selected_tc_ids)

                                trang_thai_hien_tai = row_sel.get("trang_thai_chuyen")
                                tienthem_raw = row_sel.get("tien_them")
                                tien_them_hien_tai = 0.0 if pd.isna(tienthem_raw) or tienthem_raw == "" else float(tienthem_raw)

                                # Tránh nhân đôi phụ cấp nếu chuyến đã Hoàn Thành và được quyết toán lại
                                if trang_thai_hien_tai == "Hoan_Thanh":
                                    tien_them_final = tien_phu_cap_tx if tien_phu_cap_tx > 0 else tien_them_hien_tai
                                else:
                                    tien_them_final = tien_them_hien_tai + tien_phu_cap_tx

                                phi_khac_final = phi_khac_nhap_tay + tong_phi_ai

                                gc_final = str(edit_gc).strip()
                                if f_huy and "[KHÁCH HỦY CHUYẾN]" not in gc_final.upper():
                                    gc_final = f"{gc_final} [KHÁCH HỦY CHUYẾN]".strip()
                                if is_chuyen_phu and "[CHUYẾN PHỤ" not in gc_final:
                                    kg_hien_thi = f"{tt_xe_tan:g} Tấn" if tt_xe_tan > 0 else "0 Tấn"
                                    gc_final += f" [CHUYẾN PHỤ CỦA ĐƠN #{int(chuyen_goc_id_val)} - KL Book: {kg_hien_thi}]"
                                if chuoi_ghi_chu_ai:
                                    gc_final += f" [AI: {', '.join(chuoi_ghi_chu_ai)}]"
                                if chuoi_phu_cap_tx:
                                    gc_final += f" [Phụ cấp TX: +{tien_phu_cap_tx:,.0f}đ ({chuoi_phu_cap_tx})]"

                                db_ghi_chu_goc = str(row_sel.get("ghi_chu", ""))
                                ghi_chu_sach = db_ghi_chu_goc.replace("WAIT_QUYET_TOAN", "").strip()

                                data_dict_thu_cong = {
                                    "ten_khach_hang": edit_cong_ty,
                                    "doanh_thu": doanh_thu_val,
                                    "chi_phi_thue_ngoai": parse_money_input(chi_phi_ngoai_input),
                                    "hinh_thuc_thanh_toan_ngoai": hinh_thuc_thanh_toan_ngoai,
                                    "phi_hai_quan": phi_hq_nhap_tay,
                                    "phi_boc_xep": phi_bx_nhap_tay,
                                    "phi_khac": phi_khac_final,
                                    "tien_them": tien_them_final,
                                    "ghi_chu_quyet_toan": gc_final.strip(),
                                    "is_hang_tra_ve": 1 if is_hang_ve_ui else 0,
                                    "ghi_chu": ghi_chu_sach,
                                }

                                with st.spinner("⏳ Đang lưu hệ thống, kế toán vui lòng đợi..."):
                                    if is_save_to_rc and not f_huy and doanh_thu_val > 0 and ddi_save and dden_save:
                                        qc_moi = f"{tt_xe_tan:g}T"
                                        sql_insert_rc = """
                                            INSERT INTO rate_cards (khach_hang_id, diem_di, diem_den, phan_loai_phuong_tien, loai_xe_quy_cach, don_gia_cuoc, gia_chuyen_tiep_noi, is_hang_tra_ve)
                                            VALUES (%s, %s, %s, %s, %s, %s, 0, %s)
                                        """
                                        flag_luu_db = 1 if is_hang_ve_ui else 0
                                        res_rc = db.execute_query(
                                            sql_insert_rc,
                                            (kh_id_qt, ddi_save, dden_save, "Hang_Le", qc_moi, doanh_thu_val, flag_luu_db),
                                        )
                                        if isinstance(res_rc, int) and res_rc > 0:
                                            clear_master_cache()
                                            st.toast("✅ Đã thêm lộ trình mới vào Bảng giá!")
                                        else:
                                            st.warning(f"⚠️ Không lưu được vào Bảng giá: {res_rc}")

                                    if trang_thai_hien_tai == "Hoan_Thanh":
                                        is_ok, msg = update_trip_transaction(db.pool, data_dict_thu_cong, "Hoan_Thanh", cd_id)
                                    else:
                                        is_ok, msg = settle_trip_transaction(db.pool, data_dict_thu_cong, "Hoan_Thanh", cd_id)

                                if is_ok:
                                    if f_huy:
                                        st.toast(f"🚫 Khách hủy chuyến: Doanh thu = 0đ | Phụ phí hủy = {tong_phi_ai:,.0f}đ")
                                    else:
                                        st.toast("🎉 THÀNH CÔNG! Đã cập nhật và chốt chuyến đi!")
                                    if cache_key_cd in st.session_state:
                                        del st.session_state[cache_key_cd]
                                    st.session_state["reset_chuyen_form"] += 1
                                    time.sleep(1.2)
                                    st.rerun()
                                else:
                                    st.error(f"❌ Lỗi Database: {msg}")
                            except Exception as ex:
                                st.error(f"❌ Lỗi xử lý: {ex}")

                    if submit_xoa:
                        success, msg = delete_trip_safe(db.pool, cd_id)
                        if success:
                            st.toast("✅ Đã xóa chuyến đi thành công!")
                            if cache_key_cd in st.session_state:
                                del st.session_state[cache_key_cd]
                            st.session_state["reset_chuyen_form"] += 1
                            time.sleep(1)
                            st.rerun()
                        else:
                            st.error(f"❌ Lỗi xóa chuyến: {msg}")
            else:
                st.info("🎉 Tuyệt vời! Hiện tại không có chuyến đi nào đang chờ quyết toán.")
        except Exception as main_e:
            st.error(f"❌ Đã xảy ra lỗi tại màn hình Quyết Toán: {str(main_e)}")

    vung_thao_tac_quyet_toan_chuyen_di()


# ==========================================
# TAB 2: SỬA DỮ LIỆU ĐÃ QUYẾT TOÁN
# ==========================================
with tab2:
    tao_tieu_de_kem_nut_refresh("📋 Sửa dữ liệu chuyến đi đã quyết toán", "ref_sqt_tab2")

    @st.fragment
    def vung_thao_tac_sua_quyet_toan():
        try:
            if "reset_sqt" not in st.session_state:
                st.session_state["reset_sqt"] = 0
            if "sqt_searched" not in st.session_state:
                st.session_state["sqt_searched"] = False

            st.info("Tính năng này dùng để điều chỉnh doanh thu, phụ cấp và chi phí cho các chuyến đã chốt. Dữ liệu chỉ được tải khi bấm 'Tìm Kiếm'.")

            col_filter1, col_filter2, col_filter3 = st.columns(3)
            with col_filter1:
                ngay_tim_kiem = st.date_input("Chọn ngày chạy", value=datetime.date.today(), format="DD/MM/YYYY", key="sqt_date")
            with col_filter2:
                loai_tim_kiem = st.radio(
                    "Tìm kiếm theo:",
                    ["Theo Xe Nội Bộ", "Theo Tài xế", "Tất cả các chuyến trong ngày"],
                    horizontal=True,
                    key="sqt_type",
                )
            with col_filter3:
                if loai_tim_kiem == "Theo Xe Nội Bộ":
                    df_xe = get_cached_master_data("SELECT id, bien_so_xe FROM xe WHERE trang_thai = 'Dang_Hoat_Dong'")
                    if isinstance(df_xe, pd.DataFrame) and not df_xe.empty:
                        dict_xe = dict(zip(df_xe["id"], df_xe["bien_so_xe"]))
                        doi_tuong_id = st.selectbox("Chọn Xe", options=list(dict_xe.keys()), format_func=lambda x: dict_xe[x], key="sqt_obj_xe")
                    else:
                        st.warning("Không có dữ liệu xe")
                        doi_tuong_id = None
                elif loai_tim_kiem == "Theo Tài xế":
                    df_tx = get_cached_master_data("SELECT id, ho_ten FROM nhan_vien WHERE trang_thai = 'Dang_Lam_Viec'")
                    if isinstance(df_tx, pd.DataFrame) and not df_tx.empty:
                        dict_tx = dict(zip(df_tx["id"], df_tx["ho_ten"]))
                        doi_tuong_id = st.selectbox("Chọn Tài xế", options=list(dict_tx.keys()), format_func=lambda x: dict_tx[x], key="sqt_obj_tx")
                    else:
                        st.warning("Không có dữ liệu tài xế")
                        doi_tuong_id = None
                else:
                    doi_tuong_id = "ALL"

            if st.button("🔍 Tìm Kiếm Dữ Liệu", type="primary", use_container_width=True):
                st.session_state["sqt_searched"] = True
                st.session_state["sqt_date_val"] = ngay_tim_kiem
                st.session_state["sqt_type_val"] = loai_tim_kiem
                st.session_state["sqt_obj_val"] = doi_tuong_id

                select_key = f"chon_chuyen_sua_{st.session_state['reset_sqt']}"
                if select_key in st.session_state:
                    del st.session_state[select_key]

            st.divider()

            if st.session_state.get("sqt_searched") and st.session_state.get("sqt_obj_val") is not None:
                ngay_str = st.session_state["sqt_date_val"].strftime("%Y-%m-%d")
                saved_type = st.session_state["sqt_type_val"]
                saved_obj = st.session_state["sqt_obj_val"]

                base_query = """
                    SELECT cd.id, cd.ngay_chuyen_di, cd.dia_diem_giao_nhan, cd.ten_khach_hang, cd.khach_hang_id,
                        cd.xe_id, cd.doanh_thu, cd.khoi_luong_kg, cd.the_tich_cbm, cd.loai_hinh_xe,
                        cd.cong_chuyen, cd.is_thue_ngoai, cd.chi_phi_thue_ngoai, cd.hinh_thuc_thanh_toan_ngoai,
                        cd.tien_them, cd.phi_hai_quan, cd.phi_boc_xep, cd.phi_khac, cd.ghi_chu_quyet_toan,
                        cd.ghi_chu, cd.chuyen_goc_id, cd.is_ve_khuya, cd.is_hang_tra_ve,
                        cd.is_gop_chuyen, cd.stt_chuyen_ghep,
                        CAST(x.tai_trong_thiet_ke AS FLOAT) AS tai_trong, x.loai_xe, x.quy_cach_thung
                    FROM chuyen_di cd
                    LEFT JOIN xe x ON cd.xe_id = x.id
                """

                if saved_type == "Theo Xe Nội Bộ":
                    df_trips = db.execute_query(
                        base_query + " WHERE cd.ngay_chuyen_di = %s AND cd.xe_id = %s AND cd.trang_thai_chuyen = 'Hoan_Thanh'",
                        (ngay_str, saved_obj),
                    )
                elif saved_type == "Theo Tài xế":
                    df_trips = db.execute_query(
                        base_query + " JOIN chuyen_di_tai_xe ctx ON cd.id = ctx.chuyen_di_id WHERE cd.ngay_chuyen_di = %s AND ctx.tai_xe_id = %s AND cd.trang_thai_chuyen = 'Hoan_Thanh'",
                        (ngay_str, saved_obj),
                    )
                else:
                    df_trips = db.execute_query(
                        base_query + " WHERE cd.ngay_chuyen_di = %s AND cd.trang_thai_chuyen = 'Hoan_Thanh'",
                        (ngay_str,),
                    )

                if isinstance(df_trips, pd.DataFrame) and not df_trips.empty:
                    dict_trips = {}
                    for _, row in df_trips.iterrows():
                        tag_ngoai = "[NGOÀI]" if int(row.get("is_thue_ngoai") or 0) == 1 else "[NỘI BỘ]"
                        cg_id = row.get("chuyen_goc_id")
                        tag_phu = f"[PHỤ CỦA #{int(cg_id)}] " if pd.notna(cg_id) else "[CHÍNH] "
                        ten_kh_rut_gon = re.sub(r"(?i)công ty tnhh\s*|cty tnhh\s*|công ty\s*", "", str(row["ten_khach_hang"])).strip()
                        lo_trinh_rut_gon = re.sub(r"(?i)công ty tnhh\s*|cty tnhh\s*|công ty\s*", "", str(row["dia_diem_giao_nhan"])).strip()
                        dict_trips[row["id"]] = f"{tag_phu}Mã: {row['id']} {tag_ngoai} | Khách: {ten_kh_rut_gon} | Lộ trình: {lo_trinh_rut_gon}"

                    chuyen_can_sua = st.selectbox(
                        "📌 Chọn chuyến cần sửa quyết toán:",
                        options=list(dict_trips.keys()),
                        format_func=lambda x: dict_trips[x],
                        key=f"chon_chuyen_sua_{st.session_state['reset_sqt']}",
                        index=None,
                        placeholder="-- Vui lòng chọn 1 chuyến đi --",
                    )

                    if chuyen_can_sua is not None:
                        df_filtered = df_trips[df_trips["id"].astype(str) == str(chuyen_can_sua)]
                        if not df_filtered.empty:
                            trip_info = df_filtered.iloc[0]
                            is_thue_ngoai = bool(trip_info["is_thue_ngoai"])
                            is_chuyen_phu = pd.notna(trip_info.get("chuyen_goc_id"))
                            gc_cu = "" if pd.isna(trip_info["ghi_chu_quyet_toan"]) else str(trip_info["ghi_chu_quyet_toan"])
                            is_huy_hien_tai = "KHÁCH HỦY CHUYẾN" in gc_cu.upper()

                            def fmt_money(val):
                                if pd.isna(val) or val == "":
                                    return ""
                                try:
                                    return f"{int(float(val)):,}" if float(val) > 0 else ""
                                except Exception:
                                    return ""

                            with st.form("form_sua_quyet_toan", clear_on_submit=True):
                                st.markdown(
                                    f"**Đang sửa dữ liệu chuyến {chuyen_can_sua} {'(THUÊ XE NGOÀI)' if is_thue_ngoai else '(XE NỘI BỘ - LƯƠNG CỐ ĐỊNH + PHỤ CẤP)'}**"
                                )
                                if is_chuyen_phu:
                                    st.warning(f"🔒 Chuyến đi này là CHUYẾN PHỤ của đơn hàng #{int(trip_info['chuyen_goc_id'])}. Hệ thống khóa cập nhật Doanh Thu.")

                                edit_huy_chuyen = st.checkbox(
                                    "❌ Khách Hủy chuyến (Doanh thu = 0đ, tính phụ phí hủy chuyến theo hợp đồng)",
                                    value=is_huy_hien_tai,
                                    key=f"huy_sqt_{chuyen_can_sua}",
                                )

                                if not is_thue_ngoai:
                                    c1, c2, c3 = st.columns(3)
                                    val_kl = float(trip_info["khoi_luong_kg"]) if pd.notna(trip_info["khoi_luong_kg"]) else 0.0
                                    edit_khoi_luong = c1.number_input(
                                        "Trọng tải Kg",
                                        value=val_kl if val_kl > 0 else None,
                                        placeholder="0",
                                        format="%g",
                                        step=1.0,
                                        key=f"kholuong_{chuyen_can_sua}",
                                    )
                                    edit_doanh_thu_str = c2.text_input(
                                        "Doanh thu chuyến (VNĐ)",
                                        value="0" if (is_chuyen_phu or is_huy_hien_tai) else fmt_money(trip_info["doanh_thu"]),
                                        placeholder="0",
                                        key=f"doanhthu_{chuyen_can_sua}",
                                        disabled=is_chuyen_phu,
                                    )
                                    edit_tien_them_str = c3.text_input(
                                        "Tiền phụ cấp tài xế (VNĐ)",
                                        value=fmt_money(trip_info["tien_them"]),
                                        placeholder="0",
                                        key=f"them_{chuyen_can_sua}",
                                    )
                                    edit_chi_phi_ngoai = ""
                                    edit_thanh_toan_ngoai = "Cong_No"
                                else:
                                    c1, c2, c3, c4 = st.columns(4)
                                    val_kl = float(trip_info["khoi_luong_kg"]) if pd.notna(trip_info["khoi_luong_kg"]) else 0.0
                                    edit_khoi_luong = c1.number_input(
                                        "Trọng tải Kg",
                                        value=val_kl if val_kl > 0 else None,
                                        placeholder="0",
                                        format="%g",
                                        step=1.0,
                                        key=f"kholuong_{chuyen_can_sua}",
                                    )
                                    edit_doanh_thu_str = c2.text_input(
                                        "Doanh thu chuyến (VNĐ)",
                                        value="0" if (is_chuyen_phu or is_huy_hien_tai) else fmt_money(trip_info["doanh_thu"]),
                                        placeholder="0",
                                        key=f"doanhthu_{chuyen_can_sua}",
                                        disabled=is_chuyen_phu,
                                    )
                                    edit_tien_them_str = c3.text_input(
                                        "Tiền phụ cấp/phát sinh",
                                        value=fmt_money(trip_info["tien_them"]),
                                        placeholder="0",
                                        key=f"them_{chuyen_can_sua}",
                                    )
                                    edit_chi_phi_ngoai = c4.text_input(
                                        "Chi phí thuê ngoài (VNĐ)*",
                                        value=fmt_money(trip_info["chi_phi_thue_ngoai"]),
                                        placeholder="0",
                                    )
                                    tt_opts = ["Cong_No", "Tien_Mat"]
                                    def_tt_idx = (
                                        tt_opts.index(trip_info["hinh_thuc_thanh_toan_ngoai"])
                                        if pd.notna(trip_info["hinh_thuc_thanh_toan_ngoai"]) and trip_info["hinh_thuc_thanh_toan_ngoai"] in tt_opts
                                        else 0
                                    )
                                    edit_thanh_toan_ngoai = st.selectbox(
                                        "Thanh toán thuê xe",
                                        tt_opts,
                                        index=def_tt_idx,
                                        format_func=lambda x: "Công nợ" if x == "Cong_No" else "Tiền mặt",
                                    )

                                c7, c8, c9 = st.columns(3)
                                edit_hai_quan_str = c7.text_input("Phí hải quan", value=fmt_money(trip_info["phi_hai_quan"]), placeholder="0")
                                edit_boc_xep_str = c8.text_input("Phí bốc xếp", value=fmt_money(trip_info["phi_boc_xep"]), placeholder="0")
                                edit_khac_str = c9.text_input("Phí khác (Luật, cầu đường...)", value=fmt_money(trip_info["phi_khac"]), placeholder="0")
                                edit_ghi_chu = st.text_input(
                                    "Ghi chú quyết toán (Lý do sửa)",
                                    value=gc_cu,
                                )

                                if st.form_submit_button("💾 Lưu sửa đổi quyết toán", type="primary"):
                                    phi_khac_val = parse_money_input(edit_khac_str)
                                    gc_updated = str(edit_ghi_chu).strip()

                                    if edit_huy_chuyen:
                                        dt_final = 0.0
                                        if "[KHÁCH HỦY CHUYẾN]" not in gc_updated.upper():
                                            gc_updated = f"{gc_updated} [KHÁCH HỦY CHUYẾN]".strip()

                                        # Nếu chuyến mới được chuyển sang trạng thái Hủy chuyến, tự động tính phụ phí hủy theo setup
                                        if not is_huy_hien_tai:
                                            kh_id_sqt = _resolve_khach_hang_id(trip_info.get("khach_hang_id"), trip_info.get("ten_khach_hang"))
                                            kl_moi = float(edit_khoi_luong or 0.0)
                                            tt_tan_sqt = (kl_moi / 1000.0) if kl_moi > 0 else 0.0
                                            if tt_tan_sqt <= 0:
                                                tt_xe_f = float(trip_info.get("tai_trong") or 99.0)
                                                tt_tan_sqt = (tt_xe_f / 1000.0) if tt_xe_f >= 50 else tt_xe_f

                                            dt_goc_sqt = parse_money_input(edit_doanh_thu_str)
                                            if dt_goc_sqt <= 0:
                                                dt_goc_sqt = float(trip_info.get("doanh_thu") or 0.0)
                                            if dt_goc_sqt <= 0 and kh_id_sqt:
                                                text_ctx_sqt = f"{trip_info.get('loai_hinh_xe', '')} {trip_info.get('loai_xe', '')} {trip_info.get('quy_cach_thung', '')} {trip_info.get('ghi_chu', '')}"
                                                _, _, _, dt_goc_sqt, _ = tra_cuu_bang_gia_tu_dong(
                                                    kh_id=kh_id_sqt,
                                                    lo_trinh=str(trip_info.get("dia_diem_giao_nhan") or ""),
                                                    tt_xe_tan=tt_tan_sqt,
                                                    booked_cbm=float(trip_info.get("the_tich_cbm") or 0.0),
                                                    is_hang_ve=bool(int(trip_info.get("is_hang_tra_ve") or 0)),
                                                    is_bao_chuyen=False,
                                                    loai_xe_bao="Xe Tải",
                                                    loai_hang="Thường",
                                                    loai_cont="Thường",
                                                    is_ghep=int(trip_info.get("is_gop_chuyen") or 0),
                                                    stt_ghep=int(trip_info.get("stt_chuyen_ghep") or 1),
                                                    is_thue_ngoai=is_thue_ngoai,
                                                    text_context=text_ctx_sqt,
                                                )

                                            tong_phi_huy, note_phi_huy = rule_engine_calc(
                                                kh_id_sqt,
                                                tt_tan_sqt,
                                                dt_goc_sqt,
                                                {"is_huy_chuyen": True},
                                                db,
                                            )
                                            if tong_phi_huy > 0:
                                                phi_khac_val += tong_phi_huy
                                                gc_updated = f"{gc_updated} [AI: {', '.join(note_phi_huy)}]".strip()
                                    else:
                                        dt_final = 0.0 if is_chuyen_phu else parse_money_input(edit_doanh_thu_str)
                                        gc_updated = re.sub(r"(?i)\s*\[KHÁCH HỦY CHUYẾN\]", "", gc_updated).strip()

                                    cong_chuyen_preserved = float(trip_info["cong_chuyen"] or 0.0)
                                    data_update = {
                                        "khoi_luong_kg": edit_khoi_luong or 0.0,
                                        "doanh_thu": dt_final,
                                        "tien_them": parse_money_input(edit_tien_them_str),
                                        "cong_chuyen": cong_chuyen_preserved,
                                        "chi_phi_thue_ngoai": parse_money_input(edit_chi_phi_ngoai),
                                        "hinh_thuc_thanh_toan_ngoai": edit_thanh_toan_ngoai,
                                        "phi_hai_quan": parse_money_input(edit_hai_quan_str),
                                        "phi_boc_xep": parse_money_input(edit_boc_xep_str),
                                        "phi_khac": phi_khac_val,
                                        "ghi_chu_quyet_toan": gc_updated,
                                    }

                                    is_ok, msg = update_trip_transaction(
                                        db.pool,
                                        data_chuyen_di=data_update,
                                        trang_thai_enum="Hoan_Thanh",
                                        chuyen_di_id=chuyen_can_sua,
                                    )

                                    if is_ok:
                                        st.toast(f"✅ Đã cập nhật thành công quyết toán cho chuyến {chuyen_can_sua}!")
                                        select_key = f"chon_chuyen_sua_{st.session_state['reset_sqt']}"
                                        if select_key in st.session_state:
                                            del st.session_state[select_key]
                                        st.session_state["reset_sqt"] += 1
                                        time.sleep(1.2)
                                        st.rerun()
                                    else:
                                        st.error(f"❌ Lỗi khi lưu: {msg}")
                else:
                    st.info("📭 Không tìm thấy chuyến đi nào đã quyết toán khớp với điều kiện tìm kiếm của bạn.")
        except Exception as main_e:
            st.error(f"❌ Đã xảy ra lỗi tại màn hình Sửa Quyết Toán: {str(main_e)}")

    vung_thao_tac_sua_quyet_toan()


# ==========================================
# TAB 3: 🤖 TỰ ĐỘNG QUYẾT TOÁN & EXCEL TOOLS
# ==========================================
with tab3:
    tao_tieu_de_kem_nut_refresh("📋 Quyết toán và cập nhật chi phí chuyến đi theo file Excel", "ref_tab3")

    @st.fragment
    def vung_thao_tac_quyet_toan_auto():
        try:
            if "reset_file_upload" not in st.session_state:
                st.session_state["reset_file_upload"] = 0

            st.markdown("##### 📋 Danh sách chuyến đi chờ Quyết toán (Hoặc rỗng doanh thu)")
            cache_key_pending = f"df_pending_{st.session_state['reset_file_upload']}"
            if cache_key_pending not in st.session_state:
                sql_pending = """
                    SELECT cd.id AS 'MA_CHUYEN', cd.ngay_chuyen_di AS 'NGAY_CHAY', cd.ten_khach_hang AS 'KHACH_HANG',
                        COALESCE(x.bien_so_xe, cd.bien_so_xe_ngoai) AS 'BIEN_SO',
                        COALESCE(nv.ho_ten, cd.tai_xe_ngoai_ten) AS 'TAI_XE',
                        cd.dia_diem_giao_nhan AS 'LO_TRINH', cd.doanh_thu AS 'DOANH_THU_HIEN_TAI',
                        cd.trang_thai_chuyen AS 'TRANG_THAI', cd.ghi_chu AS 'GHI_CHU_DB',
                        cd.chuyen_goc_id
                    FROM chuyen_di cd
                    LEFT JOIN xe x ON cd.xe_id = x.id
                    LEFT JOIN chuyen_di_tai_xe ctx ON cd.id = ctx.chuyen_di_id AND ctx.loai_tai_xe = 'Tai_Chinh'
                    LEFT JOIN nhan_vien nv ON ctx.tai_xe_id = nv.id
                    WHERE cd.trang_thai_chuyen IN ('Tao_Moi', 'Dang_Di', 'Quyet_Toan')
                        OR (
                            cd.trang_thai_chuyen = 'Hoan_Thanh'
                            AND (cd.doanh_thu IS NULL OR cd.doanh_thu <= 0)
                            AND cd.chuyen_goc_id IS NULL
                            AND COALESCE(cd.ghi_chu_quyet_toan, '') NOT LIKE '%KHÁCH HỦY CHUYẾN%'
                        )
                        OR (cd.trang_thai_chuyen = 'Hoan_Thanh' AND cd.chuyen_goc_id IS NOT NULL AND cd.ghi_chu LIKE '%WAIT_QUYET_TOAN%')
                    ORDER BY cd.ngay_chuyen_di ASC
                """
                st.session_state[cache_key_pending] = db.execute_query(sql_pending)

            df_pending = st.session_state[cache_key_pending]

            if isinstance(df_pending, pd.DataFrame) and not df_pending.empty:
                df_display = df_pending.copy()
                df_display["NGAY_CHAY"] = pd.to_datetime(df_display["NGAY_CHAY"]).dt.strftime("%d/%m/%Y")
                df_display["MA_CHUYEN"] = df_display.apply(
                    lambda r: f"{r['MA_CHUYEN']} [Phụ của #{int(r['chuyen_goc_id'])}]" if pd.notna(r["chuyen_goc_id"]) else str(r["MA_CHUYEN"]),
                    axis=1,
                )
                df_display = df_display.drop(columns=["chuyen_goc_id"])
                df_display["DOANH_THU_HIEN_TAI"] = df_display["DOANH_THU_HIEN_TAI"].apply(lambda x: f"{x:,.0f}" if pd.notnull(x) else "0")
                st.dataframe(df_display, use_container_width=True, hide_index=True)

                template_data = []
                for _, row in df_pending.iterrows():
                    ghi_chu_db = str(row.get("GHI_CHU_DB", ""))
                    loai_cont_val = "Thường"
                    chieu_cont_val = "Không"
                    so_cont_val = ""
                    match = re.search(r"\[CONT:\s*(.*?)\s*\|\s*SEAL:\s*(.*?)\s*\|\s*LOAI:\s*(.*?)\s*\|\s*CHIEU:\s*(.*?)\s*\]", ghi_chu_db)
                    if match:
                        so_cont_val = match.group(1).strip()
                        loai_cont_val = match.group(3).strip()
                        chieu_cont_val = match.group(4).strip()

                    template_data.append(
                        {
                            "MA_CHUYEN": row["MA_CHUYEN"],
                            "LỘ TRÌNH (Tham khảo)": row["LO_TRINH"],
                            "TÀI XẾ (Tham khảo)": row["TAI_XE"],
                            "BIỂN SỐ (Tham khảo)": row["BIEN_SO"],
                            "DOANH_THU_CHUYEN": row["DOANH_THU_HIEN_TAI"] if pd.notnull(row["DOANH_THU_HIEN_TAI"]) and row["DOANH_THU_HIEN_TAI"] > 0 else 0,
                            "CHI_PHI_THUE_NGOAI": 0,
                            "PHI_HAI_QUAN": 0,
                            "PHI_BOC_XEP": 0,
                            "PHI_KHAC": 0,
                            "SO_NGAY_NEO_XE": 0,
                            "SO_NGAY_NEO_XE_NHA_MAY": 0,
                            "SO_NGAY_NEO_CONT": 0,
                            "DS_PHU_CAP_TAI_XE": "",
                            "IS_HANG_VE": 0,
                            "IS_VE_KHUYA": 0,
                            "SO_KM_PHAT_SINH": 0,
                            "SO_DIEM_GIAO_THEM": 0,
                            "IS_HUY_CHUYEN": 0,
                            "IS_BAO_CHUYEN": 0,
                            "XE_MAY_CONG_KENH": 0,
                            "LOAI_XE_BAO": "Xe Tải",
                            "IS_BOC_XEP": 0,
                            "IS_OVERLOAD_CONT": 0,
                            "CANG_NANG_HA": "",
                            "LOAI_HANG_HOA": "Thường",
                            "SO_CONT": so_cont_val,
                            "LOAI_CONT": loai_cont_val,
                            "CHIEU_CONT": chieu_cont_val,
                            "LAY_SEAL_SOM": 0,
                            "GIAO_KHAC_KHU": 0,
                            "CONT_RONG": "Không",
                            "GHI_CHU": "",
                        }
                    )
                df_tpl_close = pd.DataFrame(template_data)
            else:
                st.info("Hiện không có chuyến đi nào đang chờ quyết toán hoặc bị rỗng doanh thu.")
                df_tpl_close = pd.DataFrame(
                    [
                        {
                            "MA_CHUYEN": 1001,
                            "LỘ TRÌNH (Tham khảo)": "Bình Dương -> Cát Lái",
                            "TÀI XẾ (Tham khảo)": "Nguyễn Văn A",
                            "BIỂN SỐ (Tham khảo)": "51C-123.45",
                            "DOANH_THU_CHUYEN": 2000000,
                            "CHI_PHI_THUE_NGOAI": 0,
                            "PHI_HAI_QUAN": 0,
                            "PHI_BOC_XEP": 100000,
                            "PHI_KHAC": 0,
                            "SO_NGAY_NEO_XE": 0,
                            "SO_NGAY_NEO_XE_NHA_MAY": 0,
                            "SO_NGAY_NEO_CONT": 0,
                            "DS_PHU_CAP_TAI_XE": "1, 3 (Hoặc gõ chữ: Bốc xếp, Về khuya)",
                            "IS_HANG_VE": 0,
                            "IS_VE_KHUYA": 0,
                            "SO_KM_PHAT_SINH": 15,
                            "SO_DIEM_GIAO_THEM": 1,
                            "IS_HUY_CHUYEN": 0,
                            "IS_BAO_CHUYEN": 0,
                            "XE_MAY_CONG_KENH": 0,
                            "LOAI_XE_BAO": "Xe Tải",
                            "IS_BOC_XEP": 0,
                            "IS_OVERLOAD_CONT": 0,
                            "CANG_NANG_HA": "Dong_Nai",
                            "LOAI_HANG_HOA": "Thường",
                            "SO_CONT": "",
                            "LOAI_CONT": "20HC",
                            "CHIEU_CONT": "Nhập",
                            "LAY_SEAL_SOM": 0,
                            "GIAO_KHAC_KHU": 0,
                            "CONT_RONG": "Không",
                            "GHI_CHU": "Chốt cuối tháng",
                        }
                    ]
                )

            st.divider()
            st.markdown("##### 📥 1. Tải File Mẫu (Đã tự động nạp mã chuyến và thông tin tham khảo)")
            col_t1, _ = st.columns(2)
            with col_t1:
                df_dm_pc = get_cached_master_data("SELECT id, ten_tieu_chi FROM dm_tieu_chi_phu_cap")
                buffer_close = io.BytesIO()
                with pd.ExcelWriter(buffer_close, engine="xlsxwriter") as writer:
                    df_tpl_close.to_excel(writer, index=False, sheet_name="MAU_QUYET_TOAN")
                    workbook = writer.book
                    header_format = workbook.add_format({"bg_color": "#FF0000", "font_color": "#FFFFFF", "bold": True, "border": 1})
                    data_format = workbook.add_format({"border": 1})

                    worksheet1 = writer.sheets["MAU_QUYET_TOAN"]
                    for col_num, value in enumerate(df_tpl_close.columns.values):
                        worksheet1.write(0, col_num, value, header_format)
                    for row_num in range(len(df_tpl_close)):
                        for col_num in range(len(df_tpl_close.columns)):
                            val = df_tpl_close.iloc[row_num, col_num]
                            worksheet1.write(row_num + 1, col_num, "" if pd.isna(val) else val, data_format)

                    if isinstance(df_dm_pc, pd.DataFrame) and not df_dm_pc.empty:
                        df_dm_pc_export = df_dm_pc.copy()
                        df_dm_pc_export.columns = ["ID_PHU_CAP", "TEN_TIEU_CHI_COPPY_SANG_SHEET_1"]
                        df_dm_pc_export.to_excel(writer, index=False, sheet_name="TỪ ĐIN PHỤ CẤP")
                        worksheet2 = writer.sheets["TỪ ĐIN PHỤ CẤP"]
                        for col_num, value in enumerate(df_dm_pc_export.columns.values):
                            worksheet2.write(0, col_num, value, header_format)
                        for row_num in range(len(df_dm_pc_export)):
                            for col_num in range(len(df_dm_pc_export.columns)):
                                val = df_dm_pc_export.iloc[row_num, col_num]
                                worksheet2.write(row_num + 1, col_num, "" if pd.isna(val) else val, data_format)

                st.download_button(
                    label="⬇️ Tải mẫu Excel Quyết toán hàng loạt",
                    data=buffer_close.getvalue(),
                    file_name=f"Mau_Quyet_Toan_Tudong_{datetime.date.today().strftime('%d_%m_%Y')}.xlsx",
                    use_container_width=True,
                )

            with st.form("form_mass_close"):
                file_close = st.file_uploader(
                    "Chọn file Excel Quyết toán (Đuôi .xlsx, .csv)",
                    type=["xlsx", "xls", "csv"],
                    key=f"upload_qt_{st.session_state['reset_file_upload']}",
                )
                submit_close = st.form_submit_button("🏁 Khóa sổ & Chốt chuyến hàng loạt", type="primary")

                if submit_close:
                    if not file_close:
                        st.error("⚠️ Lỗi: Vui lòng upload file Excel quyết toán trước khi bấm Khóa sổ!")
                    else:
                        try:
                            df_close = pd.read_csv(file_close) if file_close.name.endswith(".csv") else pd.read_excel(file_close)
                            df_close.columns = [str(c).strip().upper() for c in df_close.columns]
                            closed_count = 0
                            error_list = []
                            total_rows = max(len(df_close), 1)

                            progress_bar = st.progress(0, text="🚀 Đang quét dữ liệu, chuẩn bị quyết toán...")

                            def parse_excel_bool(val):
                                if pd.isna(val) or val == "" or val is None:
                                    return False
                                return str(val).replace(".0", "").strip().lower() in ["1", "true", "yes", "có", "x", "v", "y"]

                            df_tc_db = get_cached_master_data("SELECT id, ten_tieu_chi FROM dm_tieu_chi_phu_cap")
                            tc_dict = {}
                            if isinstance(df_tc_db, pd.DataFrame) and not df_tc_db.empty:
                                for _, r_tc in df_tc_db.iterrows():
                                    tc_dict[str(r_tc["id"])] = int(r_tc["id"])
                                    tc_dict[str(r_tc["ten_tieu_chi"]).strip().lower()] = int(r_tc["id"])

                            for index, r in df_close.iterrows():
                                current_step = index + 1
                                raw_cid = r.get("MA_CHUYEN")
                                if pd.isna(raw_cid) or str(raw_cid).strip() == "":
                                    continue
                                try:
                                    cid = int(float(raw_cid))
                                except ValueError:
                                    continue

                                progress_bar.progress(
                                    min(current_step / total_rows, 1.0),
                                    text=f"⏳ Đang quyết toán dòng {current_step}/{total_rows} (Mã Chuyến: {cid})...",
                                )

                                try:
                                    sql_check = """
                                        SELECT cd.trang_thai_chuyen, cd.khach_hang_id, cd.ten_khach_hang, 
                                            cd.doanh_thu, cd.tien_them, cd.cong_chuyen, cd.dia_diem_giao_nhan, cd.chi_phi_thue_ngoai, 
                                            cd.hinh_thuc_thanh_toan_ngoai, cd.ghi_chu, cd.chuyen_goc_id,
                                            cd.ngay_chuyen_di, cd.khoi_luong_kg, cd.xe_id, cd.the_tich_cbm, cd.loai_hinh_xe,
                                            cd.is_gop_chuyen, cd.stt_chuyen_ghep, cd.is_thue_ngoai,
                                            x.tai_trong_thiet_ke, x.loai_xe, x.quy_cach_thung
                                        FROM chuyen_di cd
                                        LEFT JOIN xe x ON cd.xe_id = x.id
                                        WHERE cd.id = %s
                                    """
                                    df_check = db.execute_query(sql_check, (cid,))
                                    if not isinstance(df_check, pd.DataFrame) or df_check.empty:
                                        error_list.append(f"❌ Dòng {index + 2} (Mã {cid}): Không tồn tại chuyến đi.")
                                        continue

                                    row_db = df_check.iloc[0]
                                    trang_thai = row_db["trang_thai_chuyen"]
                                    ten_khach_hang_db = str(row_db.get("ten_khach_hang", ""))
                                    kh_id = _resolve_khach_hang_id(row_db.get("khach_hang_id"), ten_khach_hang_db)

                                    chuyen_goc_id_val = row_db.get("chuyen_goc_id")
                                    is_chuyen_phu = pd.notna(chuyen_goc_id_val)
                                    is_huy_excel = parse_excel_bool(r.get("IS_HUY_CHUYEN"))
                                    ghi_chu_goc = str(r.get("GHI_CHU", "")).strip() if pd.notna(r.get("GHI_CHU")) else ""
                                    if ghi_chu_goc.lower() == "nan":
                                        ghi_chu_goc = ""

                                    co_nhap_phu_cap_excel = (
                                        pd.notna(r.get("DS_PHU_CAP_TAI_XE"))
                                        and str(r.get("DS_PHU_CAP_TAI_XE")).strip() not in ["", "nan", "None"]
                                    )
                                    if (
                                        trang_thai == "Hoan_Thanh"
                                        and float(row_db.get("doanh_thu", 0.0) or 0.0) > 0
                                        and not co_nhap_phu_cap_excel
                                        and not is_huy_excel
                                    ):
                                        continue

                                    booked_kg = float(row_db.get("khoi_luong_kg") or 0.0)
                                    booked_cbm = float(row_db.get("the_tich_cbm") or 0.0)
                                    tai_trong_so_sanh_tan = booked_kg / 1000.0 if booked_kg > 0 else 0.0
                                    if tai_trong_so_sanh_tan <= 0:
                                        tt_xe_float = float(row_db.get("tai_trong_thiet_ke") or 99.0)
                                        tai_trong_so_sanh_tan = (tt_xe_float / 1000.0) if tt_xe_float >= 50 else tt_xe_float

                                    doanh_thu_db = float(row_db.get("doanh_thu") or 0.0)
                                    lo_trinh_excel = str(r.get("LỘ TRÌNH (THAM KHẢO)", "")).strip()
                                    lo_trinh_hien_tai = (
                                        lo_trinh_excel
                                        if lo_trinh_excel and lo_trinh_excel.lower() not in ["nan", "none", ""]
                                        else str(row_db.get("dia_diem_giao_nhan", "")).strip()
                                    )

                                    doanh_thu_chuyen = parse_money_input(r.get("DOANH_THU_CHUYEN"))
                                    if doanh_thu_chuyen == 0:
                                        doanh_thu_chuyen = doanh_thu_db

                                    is_hang_ve_excel = parse_excel_bool(r.get("IS_HANG_VE"))
                                    is_bao_excel = parse_excel_bool(r.get("IS_BAO_CHUYEN"))
                                    loai_xe_bao_excel = str(r.get("LOAI_XE_BAO", "Xe Tải")).strip()
                                    loai_hang_excel = str(r.get("LOAI_HANG_HOA", "Thường")).strip()
                                    loai_cont_excel = str(r.get("LOAI_CONT", "Thường")).strip()
                                    if loai_hang_excel.lower() in ["nan", "null", "none", ""]:
                                        loai_hang_excel = "Thường"
                                    if loai_cont_excel.lower() in ["nan", "null", "none", ""]:
                                        loai_cont_excel = "Thường"

                                    matched_khoang_cach = 0.0
                                    if kh_id and not is_chuyen_phu:
                                        text_ctx = f"{row_db.get('loai_hinh_xe', '')} {row_db.get('loai_xe', '')} {row_db.get('quy_cach_thung', '')} {row_db.get('ghi_chu', '')}"
                                        _, _, _, tong_cuoc, matched_khoang_cach = tra_cuu_bang_gia_tu_dong(
                                            kh_id=kh_id,
                                            lo_trinh=lo_trinh_hien_tai,
                                            tt_xe_tan=tai_trong_so_sanh_tan,
                                            booked_cbm=booked_cbm,
                                            is_hang_ve=is_hang_ve_excel,
                                            is_bao_chuyen=is_bao_excel,
                                            loai_xe_bao=loai_xe_bao_excel,
                                            loai_hang=loai_hang_excel,
                                            loai_cont=loai_cont_excel,
                                            is_ghep=int(row_db.get("is_gop_chuyen") or 0),
                                            stt_ghep=int(row_db.get("stt_chuyen_ghep") or 1),
                                            is_thue_ngoai=bool(row_db.get("is_thue_ngoai", 0)),
                                            text_context=text_ctx,
                                        )
                                        if tong_cuoc > 0 and doanh_thu_chuyen == 0:
                                            doanh_thu_chuyen = tong_cuoc

                                    # Giữ cước gốc làm căn cứ tính phụ phí hủy chuyến (nếu setup theo %)
                                    doanh_thu_tinh_phi = doanh_thu_chuyen

                                    if is_chuyen_phu:
                                        doanh_thu_chuyen = 0.0
                                        kg_hien_thi = f"{tai_trong_so_sanh_tan:g} Tấn" if tai_trong_so_sanh_tan > 0 else "0 Tấn"
                                        ghi_chu_goc = f"{ghi_chu_goc} [Lưu 0đ vì là chuyến phụ của #{int(chuyen_goc_id_val)} - KL Book: {kg_hien_thi}]".strip()
                                        if doanh_thu_tinh_phi == 0 and pd.notna(chuyen_goc_id_val):
                                            df_goc = db.execute_query(
                                                "SELECT doanh_thu FROM chuyen_di WHERE id = %s",
                                                (int(chuyen_goc_id_val),),
                                            )
                                            if isinstance(df_goc, pd.DataFrame) and not df_goc.empty:
                                                doanh_thu_tinh_phi = float(df_goc.iloc[0]["doanh_thu"] or 0.0)
                                    elif is_huy_excel:
                                        doanh_thu_chuyen = 0.0
                                        if "[KHÁCH HỦY CHUYẾN]" not in ghi_chu_goc.upper():
                                            ghi_chu_goc = f"{ghi_chu_goc} [KHÁCH HỦY CHUYẾN]".strip()

                                    ds_phu_cap_str = str(r.get("DS_PHU_CAP_TAI_XE", "")).strip()
                                    selected_tc_ids_excel = []
                                    if ds_phu_cap_str and ds_phu_cap_str.lower() not in ["nan", ""]:
                                        ds_phu_cap_str = re.sub(r"\.0\b", "", ds_phu_cap_str)
                                        for item in [x.strip() for x in ds_phu_cap_str.split(",") if x.strip()]:
                                            item_lower = item.lower()
                                            item_unaccent = unidecode_vn(item_lower)
                                            if item in tc_dict:
                                                selected_tc_ids_excel.append(tc_dict[item])
                                            elif item_lower in tc_dict:
                                                selected_tc_ids_excel.append(tc_dict[item_lower])
                                            else:
                                                for k_name, v_id in tc_dict.items():
                                                    if not k_name.isdigit() and (item_lower in k_name or item_unaccent in unidecode_vn(k_name)):
                                                        selected_tc_ids_excel.append(v_id)
                                                        break

                                    selected_tc_ids_excel.extend(
                                        loc_tieu_chi_phu_cap_tu_dong(matched_khoang_cach, lo_trinh_hien_tai, is_hang_ve_excel)
                                    )
                                    selected_tc_ids_excel = list(set(selected_tc_ids_excel))

                                    tien_phu_cap_tx, chuoi_phu_cap_tx = tinh_phu_cap_tai_xe(
                                        db, row_db.get("xe_id"), selected_tc_ids_excel
                                    )

                                    if selected_tc_ids_excel and tien_phu_cap_tx == 0:
                                        error_list.append(
                                            f"⚠️ Dòng {index + 2} (Mã {cid}): Đã chọn phụ cấp ID {selected_tc_ids_excel} nhưng Ma trận trả về 0đ "
                                            f"(Kiểm tra tải trọng thiết kế của xe hoặc cấu hình tiền tiêu chí ID {selected_tc_ids_excel} trong Ma trận phụ cấp)."
                                        )

                                    if doanh_thu_chuyen == 0 and not is_chuyen_phu and not is_huy_excel and tien_phu_cap_tx == 0:
                                        error_list.append(
                                            f"⚠️ Dòng {index + 2} (Mã {cid}): Không dò ra Doanh Thu (Khối lượng book {tai_trong_so_sanh_tan}T không khớp Rate Cards)."
                                        )
                                        continue

                                    is_chu_nhat = False
                                    ngay_chd = row_db.get("ngay_chuyen_di")
                                    if pd.notna(ngay_chd):
                                        try:
                                            is_chu_nhat = pd.to_datetime(ngay_chd).weekday() == 6
                                        except Exception:
                                            pass

                                    chieu_cont_excel = str(r.get("CHIEU_CONT", "")).strip().lower()
                                    chieu_val = (
                                        "nhap"
                                        if ("nhập" in chieu_cont_excel or "nhap" in chieu_cont_excel)
                                        else ("xuat" if ("xuất" in chieu_cont_excel or "xuat" in chieu_cont_excel) else "")
                                    )
                                    cont_rong_excel = str(r.get("CONT_RONG", "Không")).strip()

                                    facts = {
                                        "so_km_phat_sinh": parse_money_input(r.get("SO_KM_PHAT_SINH")),
                                        "so_diem_giao_them": parse_money_input(r.get("SO_DIEM_GIAO_THEM")),
                                        "so_ngay_neo_xe": parse_money_input(r.get("SO_NGAY_NEO_XE")),
                                        "so_ngay_neo_xe_nha_may": parse_money_input(r.get("SO_NGAY_NEO_XE_NHA_MAY")),
                                        "so_ngay_neo_cont": parse_money_input(r.get("SO_NGAY_NEO_CONT")),
                                        "is_huy_chuyen": is_huy_excel,
                                        "is_boc_xep": parse_excel_bool(r.get("IS_BOC_XEP")),
                                        "is_ve_khuya": parse_excel_bool(r.get("IS_VE_KHUYA")),
                                        "is_overload_cont": parse_excel_bool(r.get("IS_OVERLOAD_CONT")),
                                        "is_xe_may_cong_kenh": parse_excel_bool(r.get("XE_MAY_CONG_KENH")),
                                        "cang_nang_ha": str(r.get("CANG_NANG_HA", "")).strip() if pd.notna(r.get("CANG_NANG_HA")) else "",
                                        "chieu_cont": chieu_val,
                                        "is_lay_seal_som": parse_excel_bool(r.get("LAY_SEAL_SOM")),
                                        "is_giao_khac_khu": parse_excel_bool(r.get("GIAO_KHAC_KHU")),
                                        "is_cont_rong": cont_rong_excel.lower() not in ["không", "khong", "0", "nan", ""],
                                        "is_cont_rong_trai_tuyen": "trái tuyến" in cont_rong_excel.lower() or "trai tuyen" in cont_rong_excel.lower(),
                                        "loai_cont_rong_text": cont_rong_excel,
                                        "is_hang_tra_ve": is_hang_ve_excel,
                                        "is_chu_nhat": is_chu_nhat,
                                    }

                                    tong_phi_ai, chuoi_ghi_chu_ai = rule_engine_calc(kh_id, tai_trong_so_sanh_tan, doanh_thu_tinh_phi, facts, db)

                                    tien_them_db = float(row_db.get("tien_them") or 0.0)
                                    # Tránh cộng dồn lặp lại phụ cấp nếu chuyến đã Hoàn Thành trước đó
                                    if trang_thai == "Hoan_Thanh":
                                        tien_them_final = tien_phu_cap_tx if tien_phu_cap_tx > 0 else tien_them_db
                                    else:
                                        tien_them_final = tien_them_db + tien_phu_cap_tx

                                    phi_khac_excel = parse_money_input(r.get("PHI_KHAC"))
                                    tong_phi_khac_final = phi_khac_excel + tong_phi_ai

                                    if chuoi_ghi_chu_ai:
                                        ghi_chu_goc = f"{ghi_chu_goc} [Phụ phí Khách: {', '.join(chuoi_ghi_chu_ai)}]".strip()
                                    if chuoi_phu_cap_tx:
                                        ghi_chu_goc = f"{ghi_chu_goc} [Phụ cấp TX: {chuoi_phu_cap_tx}]".strip()

                                    chi_phi_thue_ngoai_val = parse_money_input(r.get("CHI_PHI_THUE_NGOAI"))
                                    if chi_phi_thue_ngoai_val == 0:
                                        chi_phi_thue_ngoai_val = float(row_db.get("chi_phi_thue_ngoai") or 0.0)

                                    cong_chuyen_preserved = (
                                        parse_money_input(r.get("TIEN_CONG_TAI_XE"))
                                        if "TIEN_CONG_TAI_XE" in df_close.columns and pd.notna(r.get("TIEN_CONG_TAI_XE"))
                                        else float(row_db.get("cong_chuyen") or 0.0)
                                    )

                                    if doanh_thu_chuyen > 0 or is_chuyen_phu or is_huy_excel or tien_phu_cap_tx > 0:
                                        db_ghi_chu_goc = str(row_db.get("ghi_chu", ""))
                                        ghi_chu_sach = db_ghi_chu_goc.replace("WAIT_QUYET_TOAN", "").strip()

                                        data_dict_excel = {
                                            "ten_khach_hang": ten_khach_hang_db,
                                            "dia_diem_giao_nhan": lo_trinh_hien_tai,
                                            "cong_chuyen": cong_chuyen_preserved,
                                            "doanh_thu": doanh_thu_chuyen,
                                            "chi_phi_thue_ngoai": chi_phi_thue_ngoai_val,
                                            "phi_hai_quan": parse_money_input(r.get("PHI_HAI_QUAN")),
                                            "phi_boc_xep": parse_money_input(r.get("PHI_BOC_XEP")),
                                            "phi_khac": tong_phi_khac_final,
                                            "tien_them": tien_them_final,
                                            "ghi_chu_quyet_toan": ghi_chu_goc,
                                            "ghi_chu": ghi_chu_sach,
                                        }

                                        if trang_thai == "Hoan_Thanh":
                                            success, msg = update_trip_transaction(db.pool, data_dict_excel, "Hoan_Thanh", cid)
                                        else:
                                            success, msg = settle_trip_transaction(db.pool, data_dict_excel, "Hoan_Thanh", cid)

                                        if success:
                                            closed_count += 1
                                        else:
                                            error_list.append(f"❌ Dòng {index + 2} (Mã {cid}): Lỗi DB - {msg}")
                                    else:
                                        error_list.append(f"⛔ Dòng {index + 2} (Mã {cid}): Đã chặn lưu! Doanh thu tính toán vẫn bằng 0đ.")

                                except Exception as ex:
                                    error_list.append(f"❌ Dòng {index + 2} (Mã {cid}): Lỗi tính toán - {str(ex)}")

                            progress_bar.progress(1.0, text="✅ Đã xử lý xong toàn bộ danh sách trong file!")

                            if error_list:
                                st.warning(f"⚠️ Đã chốt thành công {closed_count} chuyến. Có {len(error_list)} lỗi/cảnh báo:")
                                for err in error_list:
                                    st.error(err)

                            if closed_count > 0:
                                st.toast(f"🎉 TUYỆT VỜI! Đã chốt {closed_count} chuyến thành công! Danh sách File sẽ tự động dọn dẹp...")
                                if cache_key_pending in st.session_state:
                                    del st.session_state[cache_key_pending]
                                st.session_state["reset_file_upload"] += 1
                                time.sleep(2)
                                st.rerun()

                        except Exception as e:
                            st.error(f"❌ Lỗi đọc file Excel: {str(e)}")
        except Exception as main_e:
            st.error(f"❌ Đã xảy ra lỗi tại màn hình Quyết Toán Tự Động: {str(main_e)}")

    vung_thao_tac_quyet_toan_auto()


# ==========================================
# TAB 4: 📊 LỊCH SỬ & CẢNH BÁO QUYẾT TOÁN
# ==========================================
with tab4:
    tao_tieu_de_kem_nut_refresh("📋 Tra cứu các chuyến đi đã quyết toán (Hoàn Thành)", "ref_tab_ls_qt")

    @st.fragment
    def vung_thao_tac_tra_cuu_quyet_toan():
        try:
            st.markdown("##### 🔍 Lọc dữ liệu theo khoảng thời gian")
            col_d1, col_d2 = st.columns(2)
            today = datetime.date.today()
            start_of_month = today.replace(day=1)

            with col_d1:
                tu_ngay = st.date_input("Từ ngày", value=start_of_month, format="DD/MM/YYYY", key="ls_qt_tu_ngay")
            with col_d2:
                den_ngay = st.date_input("Đến ngày", value=today, format="DD/MM/YYYY", key="ls_qt_den_ngay")

            if st.button("🚀 Tra cứu dữ liệu", type="primary", use_container_width=True):
                sql_tra_cuu = """
                    SELECT cd.id AS 'Mã Chuyến', cd.ngay_chuyen_di AS 'Ngày', cd.ten_khach_hang AS 'Khách Hàng',
                        COALESCE(x.bien_so_xe, cd.bien_so_xe_ngoai) AS 'Biển Số',
                        COALESCE(nv.ho_ten, cd.tai_xe_ngoai_ten) AS 'Tài Xế',
                        cd.dia_diem_giao_nhan AS 'Lộ Trình',
                        cd.doanh_thu AS 'Doanh Thu',
                        cd.tien_them AS 'Phụ Cấp',
                        cd.phi_khac AS 'Phí Khác', cd.chi_phi_thue_ngoai AS 'Phí Thuê Ngoài',
                        cd.ghi_chu_quyet_toan AS 'Ghi Chú',
                        cd.chuyen_goc_id AS 'Chuyen_Goc_ID'
                    FROM chuyen_di cd
                    LEFT JOIN xe x ON cd.xe_id = x.id
                    LEFT JOIN chuyen_di_tai_xe ctx ON cd.id = ctx.chuyen_di_id AND ctx.loai_tai_xe = 'Tai_Chinh'
                    LEFT JOIN nhan_vien nv ON ctx.tai_xe_id = nv.id
                    WHERE cd.trang_thai_chuyen = 'Hoan_Thanh'
                      AND cd.ngay_chuyen_di >= %s AND cd.ngay_chuyen_di <= %s
                    ORDER BY cd.ngay_chuyen_di DESC, cd.id DESC
                """
                df_kq = db.execute_query(sql_tra_cuu, (tu_ngay.strftime("%Y-%m-%d"), den_ngay.strftime("%Y-%m-%d")))
                st.divider()

                if isinstance(df_kq, pd.DataFrame) and not df_kq.empty:
                    df_kq["Doanh Thu"] = pd.to_numeric(df_kq["Doanh Thu"], errors="coerce").fillna(0)
                    df_kq["Khách Hàng"] = df_kq["Khách Hàng"].astype(str).apply(
                        lambda x: re.sub(r"(?i)công ty tnhh\s*|cty tnhh\s*|công ty\s*", "", x).strip()
                    )
                    df_kq["Lộ Trình"] = df_kq["Lộ Trình"].astype(str).apply(
                        lambda x: re.sub(r"(?i)công ty tnhh\s*|cty tnhh\s*|công ty\s*", "", x).strip()
                    )

                    is_huy_series = df_kq["Ghi Chú"].fillna("").astype(str).str.contains("KHÁCH HỦY CHUYẾN", case=False, regex=False)
                    df_loi = df_kq[(df_kq["Doanh Thu"] <= 0) & (df_kq["Chuyen_Goc_ID"].isna()) & (~is_huy_series)]
                    if not df_loi.empty:
                        st.error(f"🚨 PHÁT HIỆN {len(df_loi)} CHUYẾN ĐI ĐÃ QUYẾT TOÁN NHƯNG BỊ SÓT DOANH THU (0 VNĐ)!")
                        st.markdown("⚠️ Kế toán vui lòng copy **Mã Chuyến** bên dưới, sang tab **Sửa chuyến đi đã quyết toán** để cập nhật lại mức cước chuẩn:")
                        df_loi_hien_thi = df_loi[["Mã Chuyến", "Ngày", "Khách Hàng", "Biển Số", "Lộ Trình"]].copy()
                        df_loi_hien_thi["Ngày"] = pd.to_datetime(df_loi_hien_thi["Ngày"]).dt.strftime("%d/%m/%Y")
                        st.dataframe(df_loi_hien_thi, use_container_width=True, hide_index=True)
                        st.divider()

                    df_hien_thi = df_kq.drop(columns=["Chuyen_Goc_ID"]).copy()
                    df_hien_thi["Ngày"] = pd.to_datetime(df_hien_thi["Ngày"]).dt.strftime("%d/%m/%Y")
                    for col in ["Doanh Thu", "Phụ Cấp", "Phí Khác", "Phí Thuê Ngoài"]:
                        df_hien_thi[col] = df_hien_thi[col].apply(lambda x: f"{x:,.0f}" if pd.notnull(x) else "0")

                    st.toast(f"✅ Tìm thấy {len(df_kq)} chuyến đi đã quyết toán trong khoảng thời gian này.")
                    st.dataframe(df_hien_thi, use_container_width=True, hide_index=True)
                else:
                    st.info("📭 Không có chuyến đi nào được quyết toán trong khoảng thời gian bạn chọn.")
        except Exception as main_e:
            st.error(f"❌ Đã xảy ra lỗi tại màn hình Tra Cứu Quyết Toán: {str(main_e)}")

    vung_thao_tac_tra_cuu_quyet_toan()