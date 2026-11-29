import streamlit as st
import pandas as pd
import datetime, time, re
import tempfile, os, io
import urllib.request
import unicodedata

from db_config import Database
from utils_core import parse_money_input, tao_tieu_de_kem_nut_refresh
from co_manager import save_co_transaction, delete_co_transaction, get_don_gia_co_theo_khach_hang
from dotenv import load_dotenv

# Vẫn load file .env cho môi trường Local
load_dotenv(override=False)


# --- HỆ THỐNG CACHE BỘ NHỚ ĐỆM (CHỈ CACHE DATAFRAME HỢP LỆ) ---
@st.cache_data(ttl=900, show_spinner=False)
def _cached_query_df(_db_instance, query, params=None):
    res = _db_instance.execute_query(query, params)
    if not isinstance(res, pd.DataFrame):
        raise RuntimeError(str(res))
    return res


def get_cached_master_data(db_instance, query, params=None):
    try:
        return _cached_query_df(db_instance, query, params)
    except Exception:
        return pd.DataFrame()


def clear_master_cache():
    _cached_query_df.clear()


# --- HÀM ĐỌC & CHUẨN HÓA FILE EXCEL C/O (HỖ TRỢ FILE CHƯA ĐÚNG CHUẨN / THIẾU HEADER) ---
CO_HEADER_ALIASES = {
    "số co", "so co", "mã co", "ma co",
    "số c/o bản gốc", "so c/o ban goc", "số c/o", "so c/o",
    "c/o", "co", "mã c/o", "ma c/o", "số chứng từ c/o", "so chung tu c/o"
}


def chuan_hoa_chuoi(text):
    if pd.isna(text):
        return ""
    s = unicodedata.normalize("NFC", str(text)).strip().lower()
    s = re.sub(r"[:：.*]+$", "", s).strip()
    return " ".join(s.split())


def format_ngay_cell(val):
    if pd.isna(val) or str(val).strip() == "" or str(val).strip().lower() == "nan":
        return ""
    if isinstance(val, (datetime.date, datetime.datetime, pd.Timestamp)):
        return val.strftime("%d/%m/%Y")
    s = str(val).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        try:
            return pd.to_datetime(s).strftime("%d/%m/%Y")
        except Exception:
            return s
    return s


def doc_va_chuan_hoa_excel_co(uploaded_file):
    uploaded_file.seek(0)
    xl = pd.ExcelFile(uploaded_file)
    chosen_sheet = xl.sheet_names[0]
    header_row_idx = None
    ten_dai_ly_tu_file = ""

    # Quét qua các sheet và 25 dòng đầu để tự nhận diện dòng tiêu đề bảng
    for sheet in xl.sheet_names:
        df_raw = xl.parse(sheet, header=None)
        if df_raw.empty:
            continue

        for idx in range(min(25, len(df_raw))):
            row_vals = [chuan_hoa_chuoi(v) for v in df_raw.iloc[idx].tolist()]
            for cell_raw in df_raw.iloc[idx].tolist():
                if pd.notna(cell_raw) and (
                    "gởi công ty:" in chuan_hoa_chuoi(cell_raw)
                    or "gửi công ty:" in chuan_hoa_chuoi(cell_raw)
                ):
                    ten_dai_ly_tu_file = str(cell_raw).split(":", 1)[-1].strip()

            if any(col in CO_HEADER_ALIASES for col in row_vals):
                chosen_sheet = sheet
                header_row_idx = idx
                break

        if header_row_idx is not None:
            break

    # Trường hợp file thô không có dòng tiêu đề cột (chỉ liệt kê danh sách mã C/O)
    if header_row_idx is None:
        df_raw = xl.parse(chosen_sheet, header=None).dropna(how="all")
        co_col_idx = None
        for col_i in range(df_raw.shape[1]):
            vals = df_raw.iloc[:, col_i].dropna().astype(str).str.strip()
            if any(re.search(r"(VN[\.\-\s]?[A-Z]{2}|^\d{2}/\d{2}/\d+)", v, re.IGNORECASE) for v in vals):
                co_col_idx = col_i
                break

        if co_col_idx is None:
            return None, "Không tìm thấy cột 'Số CO' hoặc 'SỐ C/O BẢN GỐC' trong file Excel."

        df = pd.DataFrame()
        df["SỐ C/O BẢN GỐC"] = df_raw.iloc[:, co_col_idx]
        df["KÝ NHẬN"] = ""
        df["NGÀY NHẬN"] = ""
        has_top_header = False
    else:
        df = xl.parse(chosen_sheet, header=header_row_idx)

        rename_map = {}
        for col in df.columns:
            c_norm = chuan_hoa_chuoi(col)
            if c_norm in ["stt", "số tt", "so tt", "tt"]:
                rename_map[col] = "STT"
            elif c_norm in CO_HEADER_ALIASES:
                rename_map[col] = "SỐ C/O BẢN GỐC"
            elif c_norm in ["ký nhận", "kí nhận", "ky nhan", "ki nhan", "tên người nhận", "ten nguoi nhan", "người nhận", "nguoi nhan"]:
                rename_map[col] = "KÝ NHẬN"
            elif c_norm in ["ngày nhận", "ngay nhan", "ngày bàn giao", "ngay ban giao"]:
                rename_map[col] = "NGÀY NHẬN"

        df = df.rename(columns=rename_map)

        if "SỐ C/O BẢN GỐC" not in df.columns:
            return None, "File thiếu cột bắt buộc: Số CO."

        has_top_header = header_row_idx > 0

    for required_col in ["STT", "SỐ C/O BẢN GỐC", "KÝ NHẬN", "NGÀY NHẬN"]:
        if required_col not in df.columns:
            df[required_col] = ""

    df = df[
        df["SỐ C/O BẢN GỐC"].notna()
        & (df["SỐ C/O BẢN GỐC"].astype(str).str.strip() != "")
        & (df["SỐ C/O BẢN GỐC"].astype(str).str.strip().str.lower() != "nan")
    ].copy()

    df["SỐ C/O BẢN GỐC"] = df["SỐ C/O BẢN GỐC"].astype(str).str.strip()
    df["STT"] = range(1, len(df) + 1)
    df["KÝ NHẬN"] = df["KÝ NHẬN"].fillna("").astype(str).str.strip().replace({"nan": "", "None": ""})
    df["NGÀY NHẬN"] = df["NGÀY NHẬN"].apply(format_ngay_cell)

    header_info = {
        "cong_ty": "CÔNG TY FORTUNATE HONGKONG VIỆT NAM",
        "dai_ly": ten_dai_ly_tu_file,
        "bo_sung_header": not has_top_header
    }

    return (df[["STT", "SỐ C/O BẢN GỐC", "KÝ NHẬN", "NGÀY NHẬN"]], header_info), None


# --- HÀM HỖ TRỢ FONT UNICODE & TEXT AN TOÀN CHO PDF ---
def get_roboto_font_path(font_filename, url):
    local_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), font_filename)
    if os.path.exists(local_path) and os.path.getsize(local_path) > 10000:
        return local_path

    temp_path = os.path.join(tempfile.gettempdir(), font_filename)
    if not os.path.exists(temp_path) or os.path.getsize(temp_path) < 10000:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=5) as resp, open(temp_path, 'wb') as out_f:
                out_f.write(resp.read())
        except Exception as dl_err:
            print(f"Cảnh báo: Không tải được {font_filename} từ GitHub ({dl_err})")
            return None

    if os.path.exists(temp_path) and os.path.getsize(temp_path) > 10000:
        return temp_path
    return None


def safe_pdf_text(text_val, use_unicode=True):
    s = str(text_val)
    if use_unicode:
        return s
    s = s.replace('đ', 'd').replace('Đ', 'D')
    return ''.join(c for c in unicodedata.normalize('NFD', s) if unicodedata.category(c) != 'Mn')


def tinh_kich_thuoc_anh_pdf(img_obj, max_w=125.0, max_h=75.0):
    """Tính kích thước hiển thị ảnh trên PDF an toàn, tránh TypeError/ZeroDivisionError."""
    try:
        w_img_px = float(img_obj.size[0])
        h_img_px = float(img_obj.size[1])
    except Exception:
        w_img_px, h_img_px = float(max_w), float(max_h)

    if w_img_px <= 0 or h_img_px <= 0:
        return float(max_w), float(max_h)

    render_w = float(max_w)
    render_h = (h_img_px / w_img_px) * render_w
    if render_h > float(max_h):
        render_h = float(max_h)
        render_w = (w_img_px / h_img_px) * render_h
    return float(render_w), float(render_h)


def lam_sach_anh_chu_ky(img_data):
    """Chuyển nền xám #f0f2f6 của canvas sang trắng tinh và cắt gọn khoảng trắng xung quanh nét ký."""
    from PIL import Image
    import numpy as np

    arr = img_data.astype("uint8").copy()
    # Các pixel gần màu nền #f0f2f6 (240, 242, 246) được ép về trắng tinh (255, 255, 255)
    is_bg = (arr[:, :, 0] > 225) & (arr[:, :, 1] > 225) & (arr[:, :, 2] > 225)
    arr[is_bg] = [255, 255, 255, 255]

    img_rgb = Image.fromarray(arr[:, :, :3], "RGB")
    non_white = np.where(~is_bg)
    if len(non_white[0]) > 0:
        pad = 12
        y_min = max(0, int(non_white[0].min()) - pad)
        y_max = min(arr.shape[0], int(non_white[0].max()) + pad)
        x_min = max(0, int(non_white[1].min()) - pad)
        x_max = min(arr.shape[1], int(non_white[1].max()) + pad)
        img_rgb = img_rgb.crop((x_min, y_min, x_max, y_max))
    return img_rgb


# ---------------------------------

# 1. KIỂM TRA ĐĂNG NHẬP (Bắt buộc)
if 'username' not in st.session_state or not st.session_state['username']:
    st.error("⚠️ Phiên đăng nhập đã hết hạn hoặc bạn chưa đăng nhập. Vui lòng đăng nhập lại!")
    st.stop()

# 2. LẤY CHÍNH XÁC USERNAME ĐÃ LOGIN
current_user = st.session_state['username']

# 3. KIỂM TRA & TỰ KHÔI PHỤC KẾT NỐI DATABASE KHI F5
db = st.session_state.get('db')
if not db:
    db = Database()
    st.session_state['db'] = db


def get_idx(lst, val, default=0):
    try:
        return lst.index(val)
    except Exception:
        return default


st.markdown("<h3 style='text-align: center; color: #0b5394;'>📄 PHÂN HỆ QUẢN LÝ CHỨNG TỪ C/O (XUẤT KHẨU)</h3>", unsafe_allow_html=True)
if not st.session_state.get("co_page_toast_shown"):
    st.toast("✅ Sẵn sàng dữ liệu phân hệ C/O!")
    st.session_state["co_page_toast_shown"] = True
st.divider()

tab_ocr_co, = st.tabs([
    "🤖 TRÍCH XUẤT C/O TẠO FILE GIAO ĐẠI LÝ"
])


# ==========================================
# TAB 3: TRÍCH XUẤT C/O BẰNG AI & ĐẠI LÝ KÝ NHẬN BẢN GỐC
# ==========================================
with tab_ocr_co:
    st.markdown("#### 🤖 Trích Xuất Dữ Liệu C/O & Ký Nhận Bàn Giao")

    @st.fragment
    def vung_trich_xuat_va_ky_nhan():
        st.markdown("""
            <style>
                div[data-testid="stVerticalBlock"] > div { padding-bottom: 0.1rem !important; }
                div[data-testid="stHorizontalBlock"] > div { padding-bottom: 0.1rem !important; }
                .stTextInput > div, .stDateInput > div { margin-bottom: -15px; }
                h4, h5 { margin-top: 5px !important; margin-bottom: 5px !important; }
                div[role="radiogroup"] { margin-bottom: -10px !important; margin-top: -10px !important; }
                div[data-testid="stWebComponentContainer"] { touch-action: none !important; overscroll-behavior: none !important; }
                iframe[title="streamlit_drawable_canvas.st_canvas"] { touch-action: none !important; }
            </style>
        """, unsafe_allow_html=True)

        try:
            from streamlit_drawable_canvas import st_canvas
            from PIL import Image, ImageOps
            import pdfplumber
            import pypdf
            from fpdf import FPDF
        except ImportError:
            st.error("⚠️ Server thiếu thư viện. Chạy lệnh: `pip install streamlit-drawable-canvas openpyxl pdfplumber pypdf fpdf2 pillow`")
            st.stop()

        che_do_tab3 = st.radio(
            "Lựa chọn luồng công việc:",
            ["1️⃣ Quét PDF Mới & Chỉnh Sửa", "2️⃣ Tải File Excel Cũ Lên (Làm tiếp)", "3️⃣ Ghép Ảnh C/O Vào File Đã Ký"],
            horizontal=True
        )

        st.markdown("<hr style='margin: 10px 0px 5px 0px; border: 1px solid #e0e0e0;'>", unsafe_allow_html=True)

        if "ocr_data" not in st.session_state:
            st.session_state["ocr_data"] = []
        if "reset_uploader_key" not in st.session_state:
            st.session_state["reset_uploader_key"] = 0

        # ---------------------------------------------------------
        # CHẾ ĐỘ 1: QUÉT PDF MỚI VÀ CHỈNH SỬA TRỰC TIẾP
        # ---------------------------------------------------------
        if che_do_tab3 == "1️⃣ Quét PDF Mới & Chỉnh Sửa":
            current_pdf_key = f"upload_pdfs_ocr_{st.session_state['reset_uploader_key']}"
            uploaded_pdfs = st.file_uploader("📂 Kéo thả file PDF C/O vào đây", type=["pdf"], accept_multiple_files=True, key=current_pdf_key)

            if uploaded_pdfs:
                if st.button("🚀 Bắt Đầu Quét & Trích Xuất", type="primary"):
                    with st.spinner("⏳ Đang xử lý siêu tốc..."):
                        extracted_data = []
                        pattern = r'([A-Z0-9.\-\s]{0,20})(\d{2})\s*[-/|17lI\.]\s*(\d{2})\s*[-/|17lI\.]\s*([0-9A-Z\s]{5,15})'

                        # Khởi tạo Gemini API 1 lần ngoài vòng lặp
                        gemini_model = None
                        api_key = None
                        try:
                            if "api_keys" in st.secrets and "gemini" in st.secrets["api_keys"]:
                                api_key = st.secrets["api_keys"]["gemini"]
                            elif "GEMINI_API_KEY" in st.secrets:
                                api_key = st.secrets["GEMINI_API_KEY"]
                        except Exception:
                            pass
                        if not api_key:
                            api_key = os.getenv("GEMINI_API_KEY")

                        if api_key:
                            try:
                                import google.generativeai as genai
                                genai.configure(api_key=api_key)
                                gemini_model = genai.GenerativeModel("gemini-2.5-flash")
                            except Exception:
                                gemini_model = None

                        for pdf_file in uploaded_pdfs:
                            try:
                                with pdfplumber.open(pdf_file) as pdf:
                                    for page in pdf.pages:
                                        co_number = "Không nhận diện được"
                                        text_fast = (page.extract_text() or "").upper()
                                        match = re.search(pattern, text_fast)

                                        if not match:
                                            if gemini_model is not None:
                                                try:
                                                    bounding_box = (page.width * 0.35, 0, page.width, page.height * 0.35)
                                                    micro_crop = page.crop(bounding_box)
                                                    pil_img = micro_crop.to_image(resolution=300).original
                                                    prompt = (
                                                        "Hãy tìm và trích xuất duy nhất dòng chứa mã số C/O (Certificate of Origin) trong hình ảnh. "
                                                        "Mã này thường có chứa số tham chiếu, mã quốc gia hoặc ngày tháng (ví dụ: VN-... hoặc VN.IN...). "
                                                        "Chỉ trả về chuỗi mã số đó, tuyệt đối không trích xuất văn bản khác và không giải thích thêm."
                                                    )
                                                    response = gemini_model.generate_content([prompt, pil_img])
                                                    text_ai = (response.text or "").upper()
                                                    match = re.search(pattern, text_ai)
                                                except Exception as ai_err:
                                                    print(f"Lỗi Gemini OCR: {ai_err}")
                                            elif not api_key:
                                                st.warning("⚠️ Chưa cấu hình GEMINI_API_KEY cho các file PDF dạng ảnh scan.")

                                        if match:
                                            prefix_raw, dd, mm = match.group(1), match.group(2), match.group(3)
                                            raw_suffix = match.group(4)
                                            num_clean = re.sub(r'\s+', '', raw_suffix).replace('O', '0')

                                            m_strict = re.match(r'^(\d{5,8})([A-Z]?)', num_clean)
                                            if m_strict:
                                                digits = m_strict.group(1)
                                                letter = m_strict.group(2)
                                                if len(digits) >= 7 and digits[6] == '8':
                                                    digits = digits[:6]
                                                    letter = 'B'
                                                elif len(digits) > 6:
                                                    digits = digits[:6]
                                                if letter != 'B':
                                                    letter = ''
                                                num_clean = digits + letter

                                            suffix_clean = f"{dd}/{mm}/{num_clean}"
                                            use_dot_prefix = "VN.IN" in prefix_raw.upper()
                                            prefix_clean = re.sub(r'[\s.\-]', '', prefix_raw)
                                            for noise in ['EUR1', 'EUR', 'NO', 'NUM']:
                                                prefix_clean = prefix_clean.replace(noise, '')

                                            country = "??"
                                            for c in ['DE', 'NL', 'SE', 'UK', 'KZ', 'K2', 'K7', 'IN', 'CN', 'KR', 'JP', 'AU', 'NZ']:
                                                if c in prefix_clean:
                                                    country = c.replace('K2', 'KZ').replace('K7', 'KZ')
                                                    break
                                            if country == "??" and len(prefix_clean) >= 2:
                                                country = prefix_clean[-2:]
                                            if country == "??" and prefix_clean.endswith('E'):
                                                country = 'DE'

                                            if country == "IN" and use_dot_prefix:
                                                co_number = f"VN.IN {suffix_clean}"
                                            elif country != "??":
                                                co_number = f"VN-{country} {suffix_clean}"
                                            else:
                                                co_number = f"VN-?? {suffix_clean}"

                                        extracted_data.append({
                                            "STT": len(extracted_data) + 1,
                                            "SỐ C/O BẢN GỐC": co_number,
                                            "KÝ NHẬN": "",
                                            "NGÀY NHẬN": ""
                                        })
                            except Exception as inner_e:
                                st.warning(f"Lỗi đọc {pdf_file.name}: {inner_e}")

                        if extracted_data:
                            st.session_state["ocr_data"] = extracted_data
                            st.session_state["signed_pdf_bytes"] = None
                            st.session_state["show_signed_pdf_preview"] = False
                            st.rerun()

        # ---------------------------------------------------------
        # CHẾ ĐỘ 2: TẢI LÊN FILE EXCEL (KHÔI PHỤC PHIÊN LÀM VIỆC)
        # ---------------------------------------------------------
        elif che_do_tab3 == "2️⃣ Tải File Excel Cũ Lên (Làm tiếp)":
            current_excel_key = f"upload_excel_to_sign_{st.session_state['reset_uploader_key']}"
            uploaded_excel = st.file_uploader("📂 Kéo thả file Excel (Bản chưa ký) vào đây", type=["xlsx", "xls"], key=current_excel_key)
            if uploaded_excel:
                file_sig = f"{uploaded_excel.name}_{uploaded_excel.size}"
                if file_sig != st.session_state.get("last_loaded_excel_sig"):
                    try:
                        result, err_msg = doc_va_chuan_hoa_excel_co(uploaded_excel)
                        if err_msg:
                            st.error(f"❌ {err_msg}")
                        else:
                            df_load, header_info = result
                            st.session_state["ocr_data"] = df_load.to_dict('records')
                            st.session_state["ten_file_goc"] = uploaded_excel.name
                            st.session_state["tab3_header_info"] = header_info
                            st.session_state["last_loaded_excel_sig"] = file_sig
                            st.session_state["signed_pdf_bytes"] = None
                            st.session_state["show_signed_pdf_preview"] = False
                            if header_info.get("bo_sung_header"):
                                st.info("ℹ️ File chưa có tiêu đề đầu trang — hệ thống đã tự động bổ sung header chuẩn để ký và xuất PDF.")
                            st.success(f"✅ Đã nạp thành công {len(df_load)} mã C/O từ file Excel!")
                    except Exception as e:
                        st.error(f"Lỗi đọc file Excel: {e}")

        # ---------------------------------------------------------
        # CHẾ ĐỘ 3: GHÉP ẢNH BỔ SUNG VÀO FILE PDF ĐÃ KÝ
        # ---------------------------------------------------------
        elif che_do_tab3 == "3️⃣ Ghép Ảnh C/O Vào File Đã Ký":
            st.info("💡 Mẹo: Ở công ty/cảng anh chỉ cần cho đại lý ký rồi tải file PDF chứa chữ ký về máy. Sau đó về nhà có mạng Wifi mạnh, anh tải ngược file PDF đó lên đây cùng với mớ hình ảnh C/O để hệ thống tự ghép ảnh vào đuôi PDF nhé!")

            col_up1, col_up2 = st.columns(2)

            current_pdf_key = f"upload_pdf_da_ky_{st.session_state['reset_uploader_key']}"
            current_img_key = f"upload_img_bo_sung_{st.session_state['reset_uploader_key']}"

            file_pdf_da_ky = col_up1.file_uploader("1️⃣ Tải lên Phiếu bàn giao ĐÃ KÝ (PDF)", type=["pdf"], key=current_pdf_key)
            imgs_bo_sung = col_up2.file_uploader("2️⃣ Tải lên hình ảnh C/O gốc bổ sung", type=["jpg", "jpeg", "png"], accept_multiple_files=True, key=current_img_key)

            if st.button("⚙️ BẮT ĐẦU GHÉP ẢNH VÀO PDF", type="primary"):
                if not file_pdf_da_ky:
                    st.error("⚠️ Vui lòng tải lên file PDF Phiếu bàn giao đã ký.")
                elif not imgs_bo_sung:
                    st.error("⚠️ Vui lòng tải lên ít nhất 1 hình ảnh C/O.")
                else:
                    with st.spinner("⏳ Đang tính toán không gian và nối ảnh, vui lòng chờ trong giây lát..."):
                        try:
                            file_bytes = file_pdf_da_ky.getvalue()
                            lowest_y_mm = 0.0
                            try:
                                with pdfplumber.open(io.BytesIO(file_bytes)) as p_pdf:
                                    last_page = p_pdf.pages[-1]
                                    all_objs = last_page.chars + last_page.images + last_page.rects + last_page.curves
                                    if all_objs:
                                        max_bottom_pt = max([float(obj['bottom']) for obj in all_objs if 'bottom' in obj and obj['bottom'] is not None], default=0.0)
                                        lowest_y_mm = max_bottom_pt / 2.83465
                            except Exception as e:
                                print("Lỗi quét không gian PDF:", e)

                            # Chỉ ghép cùng trang nếu còn dư ít nhất 110mm (12mm header + 75mm ảnh + lề)
                            if 0.0 < lowest_y_mm < 100.0:
                                start_y = lowest_y_mm + 12.0
                                is_overlay = True
                            else:
                                start_y = 12.0
                                is_overlay = False

                            font_bold_path = get_roboto_font_path(
                                "Roboto-Bold.ttf",
                                "https://raw.githubusercontent.com/PolymerElements/font-roboto-local/master/fonts/roboto/Roboto-Bold.ttf"
                            )
                            use_unicode = bool(font_bold_path)

                            pdf_imgs = FPDF(orientation="L", unit="mm", format="A4")
                            pdf_imgs.add_page()
                            pdf_imgs.set_y(float(start_y))

                            if use_unicode:
                                pdf_imgs.add_font("Roboto", style="B", fname=font_bold_path)
                                pdf_imgs.set_font("Roboto", style="B", size=10)
                            else:
                                pdf_imgs.set_font("Helvetica", style="B", size=10)

                            header_text = safe_pdf_text("HÌNH ẢNH ĐỐI CHỨNG CHỨNG TỪ C/O GỐC (BỔ SUNG SAU):", use_unicode)
                            pdf_imgs.cell(0, 6, header_text, new_x="LMARGIN", new_y="NEXT")
                            pdf_imgs.ln(3)

                            temp_dir = tempfile.gettempdir()
                            img_pairs = [imgs_bo_sung[i:i + 2] for i in range(0, len(imgs_bo_sung), 2)]
                            for row_idx, pair in enumerate(img_pairs):
                                row_imgs_info = []
                                for idx_in_pair, img_file in enumerate(pair):
                                    img_file.seek(0)
                                    eb_img = ImageOps.exif_transpose(Image.open(img_file)).convert('RGB')
                                    eb_path = os.path.join(temp_dir, f"temp_evidence_bs_{row_idx}_{idx_in_pair}.png")
                                    eb_img.save(eb_path, format="PNG", optimize=True)

                                    render_w, render_h = tinh_kich_thuoc_anh_pdf(eb_img, max_w=125.0, max_h=75.0)
                                    row_imgs_info.append({'path': eb_path, 'w': render_w, 'h': render_h})

                                max_row_h = max(float(item['h']) for item in row_imgs_info)

                                if float(pdf_imgs.get_y()) + max_row_h + 6.0 > 195.0:
                                    pdf_imgs.add_page()

                                current_y = float(pdf_imgs.get_y()) + 2.0
                                x_positions = [15.0, 148.0]
                                for col_idx, item in enumerate(row_imgs_info):
                                    x_pos = float(x_positions[col_idx])
                                    pdf_imgs.image(item['path'], x=x_pos, y=current_y, w=float(item['w']), h=float(item['h']))
                                    try:
                                        if os.path.exists(item['path']):
                                            os.remove(item['path'])
                                    except Exception:
                                        pass

                                pdf_imgs.set_y(current_y + max_row_h + 5.0)

                            imgs_pdf_buffer = io.BytesIO(pdf_imgs.output())

                            merger = pypdf.PdfWriter()
                            original_pdf = pypdf.PdfReader(io.BytesIO(file_bytes))
                            new_imgs_pdf = pypdf.PdfReader(imgs_pdf_buffer)

                            if is_overlay:
                                for i in range(len(original_pdf.pages) - 1):
                                    merger.add_page(original_pdf.pages[i])

                                merger.add_page(original_pdf.pages[-1])
                                merger.pages[-1].merge_page(new_imgs_pdf.pages[0])

                                for i in range(1, len(new_imgs_pdf.pages)):
                                    merger.add_page(new_imgs_pdf.pages[i])
                            else:
                                for page in original_pdf.pages:
                                    merger.add_page(page)
                                for page in new_imgs_pdf.pages:
                                    merger.add_page(page)

                            final_buffer = io.BytesIO()
                            merger.write(final_buffer)

                            st.session_state["pdf_ready_opt3"] = final_buffer.getvalue()
                            st.session_state["ten_pdf_goc_opt3"] = file_pdf_da_ky.name
                            st.session_state["show_opt3_pdf_preview"] = False
                            st.rerun()

                        except Exception as e:
                            st.error(f"Lỗi khi ghép file: {e}")

            if st.session_state.get("pdf_ready_opt3"):
                st.success("✅ Đã xử lý phân tích và ghép ảnh thành công! Nút tải đã sẵn sàng.")

                ten_goc = st.session_state.get("ten_pdf_goc_opt3", "Ban_Giao_CO.pdf")
                ten_khong_duoi = os.path.splitext(ten_goc)[0]
                filename = f"{ten_khong_duoi}_Kem_Hinh.pdf"

                col_btn1, col_btn2, col_btn3 = st.columns([2, 1, 1.3])

                with col_btn1:
                    st.download_button(
                        label="📥 TẢI FILE PDF KÈM HÌNH VỀ MÁY / ĐIỆN THOẠI",
                        data=st.session_state["pdf_ready_opt3"],
                        file_name=filename,
                        mime="application/octet-stream",
                        type="primary",
                        use_container_width=True
                    )

                with col_btn2:
                    is_previewing_opt3 = st.session_state.get("show_opt3_pdf_preview", False)
                    btn_preview_opt3_label = "❌ ĐÓNG XEM TRƯỚC" if is_previewing_opt3 else "👁️ XEM TRƯỚC PDF"
                    if st.button(btn_preview_opt3_label, use_container_width=True, key="btn_toggle_preview_opt3_pdf"):
                        st.session_state["show_opt3_pdf_preview"] = not is_previewing_opt3
                        st.rerun()

                with col_btn3:
                    if st.button("🔄 Chèn ảnh file khác", use_container_width=True):
                        st.session_state["pdf_ready_opt3"] = None
                        st.session_state["show_opt3_pdf_preview"] = False
                        st.session_state["reset_uploader_key"] += 1
                        st.rerun()

                if st.session_state.get("show_opt3_pdf_preview", False):
                    with st.container(border=True):
                        st.markdown(f"**📄 Xem trước: {filename}**")
                        try:
                            with pdfplumber.open(io.BytesIO(st.session_state["pdf_ready_opt3"])) as pdf_prev_opt3:
                                total_pages_opt3 = len(pdf_prev_opt3.pages)
                                for p_idx, p_page in enumerate(pdf_prev_opt3.pages, start=1):
                                    st.caption(f"Trang {p_idx}/{total_pages_opt3}")
                                    page_img = p_page.to_image(resolution=150).original
                                    st.image(page_img, use_container_width=True)
                        except Exception as prev_err:
                            st.warning(f"Không thể hiển thị bản xem trước: {prev_err}")

        # ==========================================
        # HIỂN THỊ LƯỚI DATA VÀ KHUNG KÝ (CHỈ DÀNH CHO OPTION 1 & 2)
        # ==========================================
        if st.session_state.get("ocr_data") and che_do_tab3 in ["1️⃣ Quét PDF Mới & Chỉnh Sửa", "2️⃣ Tải File Excel Cũ Lên (Làm tiếp)"]:

            st.markdown("<h4 style='margin-bottom: 5px; margin-top: 0px;'>🏢 Thông tin Đại lý nhận bàn giao</h4>", unsafe_allow_html=True)
            col_dl1, col_dl2 = st.columns([2, 3])

            ds_dai_ly = ["EXPEDITORS", "DSV AIR & SEA CO. LTD", "KUEHNE+NAGEL", "DHL", "KHÁC (Tự nhập tay)"]
            dai_ly_tu_file = st.session_state.get("tab3_header_info", {}).get("dai_ly", "")
            default_dl_idx = ds_dai_ly.index(dai_ly_tu_file) if dai_ly_tu_file in ds_dai_ly else (len(ds_dai_ly) - 1 if dai_ly_tu_file else 0)

            cong_ty_dai_ly_chon = col_dl1.selectbox(
                "Chọn Công ty Đại lý:",
                options=ds_dai_ly,
                index=default_dl_idx
            )

            if cong_ty_dai_ly_chon == "KHÁC (Tự nhập tay)":
                ten_cong_ty_dai_ly = col_dl2.text_input("Nhập tên công ty đại lý:", value=dai_ly_tu_file if dai_ly_tu_file not in ds_dai_ly else "", placeholder="VD: CÔNG TY LOGISTICS ABC...")
            else:
                ten_cong_ty_dai_ly = cong_ty_dai_ly_chon

            st.markdown("<hr style='margin: 10px 0px; border: 1px solid #ddd;'>", unsafe_allow_html=True)

            df_current = pd.DataFrame(st.session_state["ocr_data"])
            st.markdown(f"<h5 style='margin-bottom: 0px; margin-top: 0px;'>📝 Danh sách {len(df_current)} mã C/O</h5>", unsafe_allow_html=True)

            st.info("💡 **Mẹo:** Nhấp đúp chuột vào ô để sửa chữ. Để **XÓA DÒNG**, hãy click vào ô vuông đầu dòng bên trái cùng và nhấn phím **Delete** trên bàn phím (hoặc biểu tượng 🗑️).")

            edited_df = st.data_editor(
                df_current,
                use_container_width=True,
                num_rows="dynamic",
                disabled=["STT", "KÝ NHẬN", "NGÀY NHẬN"],
                key="co_data_editor"
            )

            # Đánh lại số thứ tự liên tục sau khi xóa/thêm dòng
            clean_df = edited_df.copy()
            if not clean_df.empty:
                clean_df = clean_df[clean_df["SỐ C/O BẢN GỐC"].notna() & (clean_df["SỐ C/O BẢN GỐC"].astype(str).str.strip() != "")].reset_index(drop=True)
                clean_df["STT"] = range(1, len(clean_df) + 1)

            # [TẢI BẢN NHÁP EXCEL]
            excel_nhap_buffer = io.BytesIO()
            with pd.ExcelWriter(excel_nhap_buffer, engine='xlsxwriter') as writer:
                workbook = writer.book
                worksheet = writer.sheets.setdefault('So_Giao_Nhan', workbook.add_worksheet('So_Giao_Nhan'))
                worksheet.write('A1', "CÔNG TY FORTUNATE HONGKONG VIỆT NAM")
                worksheet.write('A2', f"GỞI CÔNG TY: {ten_cong_ty_dai_ly}")
                clean_df.to_excel(writer, sheet_name='So_Giao_Nhan', index=False, startrow=3)
                worksheet.set_column('A:A', 10)
                worksheet.set_column('B:B', 35)
                worksheet.set_column('C:C', 30)
                worksheet.set_column('D:D', 25)

            st.download_button(
                label="📥 OPTION 1: Tải File Nháp (Chưa Ký) Để Lưu Trữ",
                data=excel_nhap_buffer.getvalue(),
                file_name=f"Ban_Giao_CO_{datetime.date.today().strftime('%d_%m_%Y')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

            st.markdown("<hr style='margin: 10px 0px; border: 1px solid #ddd;'>", unsafe_allow_html=True)

            # [KHUNG KÝ TÊN VÀ XUẤT PDF]
            st.markdown("<h4 style='margin-bottom: 5px; margin-top: 0px;'>🤝 OPTION 2: Ký Nhận & Xuất Phiếu Bàn Giao</h4>", unsafe_allow_html=True)

            st.markdown("<p style='margin-bottom: 0px; margin-top: 5px;'>📸 <b>Chụp/Upload hình ảnh C/O gốc làm bằng chứng (Không bắt buộc):</b></p>", unsafe_allow_html=True)
            imgs_bang_chung = st.file_uploader("Tải ảnh chụp tập C/O gốc (Thấy rõ mộc đỏ/số seri)", type=["jpg", "jpeg", "png"], accept_multiple_files=True, key="upload_evidence_co", label_visibility="collapsed")

            c_ten, c_ngay = st.columns(2)
            ten_dai_ly = c_ten.text_input("Tên nhân viên nhận (Đại lý):", placeholder="Nhập họ tên nhân viên nhận...")
            ngay_nhan = c_ngay.date_input("Ngày nhận:", value=datetime.date.today())

            st.markdown("<p style='margin-bottom: 0px; margin-top: 10px; font-weight: bold;'>Đại lý vẽ chữ ký xác nhận vào khung bên dưới:</p>", unsafe_allow_html=True)

            try:
                canvas_result = st_canvas(
                    fill_color="rgba(255, 165, 0, 0.3)",
                    stroke_width=2.5,
                    stroke_color="#FF0000",
                    background_color="#f0f2f6",
                    height=150,
                    width=350,
                    drawing_mode="freedraw",
                    key="canvas_ky_ten_2"
                )
            except Exception:
                st.warning("⚠️ Không thể tải khung chữ ký do lỗi mạng hoặc bộ nhớ đệm. Vui lòng bấm F5 để thử lại.")
                canvas_result = None

            st.markdown("<div style='margin-top: -10px;'></div>", unsafe_allow_html=True)

            if st.button("🤝 KÝ VÀ TẠO FILE PDF", type="primary"):
                if clean_df.empty:
                    st.error("Danh sách C/O đang trống. Vui lòng giữ lại ít nhất 1 mã C/O.")
                elif not ten_cong_ty_dai_ly.strip():
                    st.error("Vui lòng nhập Tên công ty đại lý.")
                elif not ten_dai_ly.strip():
                    st.error("Vui lòng nhập Tên nhân viên nhận của đại lý.")
                elif canvas_result is None or canvas_result.image_data is None or canvas_result.image_data.sum() == 0:
                    st.error("Đại lý chưa ký xác nhận vào khung.")
                else:
                    with st.spinner("Đang chèn chữ ký và xử lý File..."):
                        # Lưu lại danh sách đã re-index STT
                        st.session_state["ocr_data"] = clean_df.to_dict('records')

                        try:
                            from audit_logger import ghi_log_he_thong
                            chi_tiet_log = f"Bàn giao {len(clean_df)} C/O gốc cho đại lý: {ten_cong_ty_dai_ly} (Nhân viên: {ten_dai_ly})"
                            ghi_log_he_thong(db.pool, "QUAN_LY_CO", None, current_user, "BAN_GIAO_CO", chi_tiet_log)
                        except Exception:
                            pass

                        img_rgb = lam_sach_anh_chu_ky(canvas_result.image_data)

                        font_path = get_roboto_font_path(
                            "Roboto-Regular.ttf",
                            "https://raw.githubusercontent.com/PolymerElements/font-roboto-local/master/fonts/roboto/Roboto-Regular.ttf"
                        )
                        font_bold_path = get_roboto_font_path(
                            "Roboto-Bold.ttf",
                            "https://raw.githubusercontent.com/PolymerElements/font-roboto-local/master/fonts/roboto/Roboto-Bold.ttf"
                        )

                        use_unicode_font = bool(font_path and font_bold_path)

                        pdf = FPDF(orientation="L", unit="mm", format="A4")
                        pdf.add_page()

                        if use_unicode_font:
                            pdf.add_font("Roboto", style="", fname=font_path)
                            pdf.add_font("Roboto", style="B", fname=font_bold_path)
                            font_family = "Roboto"
                        else:
                            font_family = "Helvetica"

                        pdf.set_font(font_family, style="B", size=18)
                        pdf.cell(0, 10, safe_pdf_text("CÔNG TY FORTUNATE HONGKONG VIỆT NAM", use_unicode_font), align="C", new_x="LMARGIN", new_y="NEXT")
                        pdf.cell(0, 10, safe_pdf_text(f"GỞI CÔNG TY: {ten_cong_ty_dai_ly}", use_unicode_font), align="C", new_x="LMARGIN", new_y="NEXT")
                        pdf.ln(5)

                        pdf.set_font(font_family, style="B", size=11)
                        pdf.set_fill_color(220, 220, 220)

                        col_widths = [20, 100, 80, 50]
                        headers = ['STT', 'SỐ C/O BẢN GỐC', 'TÊN NGƯỜI NHẬN', 'NGÀY NHẬN']

                        for i, h in enumerate(headers):
                            pdf.cell(col_widths[i], 8, safe_pdf_text(h, use_unicode_font), border=1, align="C", fill=True)
                        pdf.ln(8)

                        pdf.set_font(font_family, style="", size=11)
                        ngay_format = ngay_nhan.strftime('%d/%m/%Y')

                        for r_idx in range(len(clean_df)):
                            so_dong_con_lai = len(clean_df) - r_idx
                            space_needed = (so_dong_con_lai * 8) + 55

                            if so_dong_con_lai <= 3 and (pdf.get_y() + space_needed) > 190:
                                pdf.add_page()
                                pdf.set_font(font_family, style="B", size=11)
                                for i, h in enumerate(headers):
                                    pdf.cell(col_widths[i], 8, safe_pdf_text(h, use_unicode_font), border=1, align="C", fill=True)
                                pdf.ln(8)
                                pdf.set_font(font_family, style="", size=11)

                            pdf.cell(col_widths[0], 8, str(r_idx + 1), border=1, align="C")
                            pdf.cell(col_widths[1], 8, safe_pdf_text(str(clean_df.iloc[r_idx]["SỐ C/O BẢN GỐC"]), use_unicode_font), border=1, align="C")
                            pdf.cell(col_widths[2], 8, safe_pdf_text(ten_dai_ly, use_unicode_font), border=1, align="C")
                            pdf.cell(col_widths[3], 8, ngay_format, border=1, align="C")
                            pdf.ln(8)

                        if imgs_bang_chung:
                            try:
                                if pdf.get_y() > 125:
                                    pdf.add_page()
                                else:
                                    pdf.ln(4)

                                pdf.set_font(font_family, style="B", size=10)
                                pdf.cell(0, 6, safe_pdf_text("HÌNH ẢNH ĐỐI CHỨNG CHỨNG TỪ C/O GỐC THỰC TẾ KHI BÀN GIAO:", use_unicode_font), new_x="LMARGIN", new_y="NEXT")

                                img_pairs = [imgs_bang_chung[i:i + 2] for i in range(0, len(imgs_bang_chung), 2)]
                                for row_idx, pair in enumerate(img_pairs):
                                    row_imgs_info = []
                                    for idx_in_pair, img_file in enumerate(pair):
                                        global_idx = row_idx * 2 + idx_in_pair
                                        img_file.seek(0)
                                        eb_img = ImageOps.exif_transpose(Image.open(img_file)).convert('RGB')
                                        eb_path = os.path.join(tempfile.gettempdir(), f"temp_evidence_co_{global_idx}.png")
                                        eb_img.save(eb_path, format="PNG", optimize=True)

                                        render_w, render_h = tinh_kich_thuoc_anh_pdf(eb_img, max_w=125.0, max_h=75.0)
                                        row_imgs_info.append({'path': eb_path, 'w': render_w, 'h': render_h})

                                    max_row_h = max(float(item['h']) for item in row_imgs_info)
                                    if float(pdf.get_y()) + max_row_h + 6.0 > 195.0:
                                        pdf.add_page()

                                    start_y = float(pdf.get_y()) + 2.0
                                    x_positions = [15.0, 148.0]
                                    for col_idx, item in enumerate(row_imgs_info):
                                        x_pos = float(x_positions[col_idx])
                                        pdf.image(item['path'], x=x_pos, y=start_y, w=float(item['w']), h=float(item['h']))
                                        try:
                                            if os.path.exists(item['path']):
                                                os.remove(item['path'])
                                        except Exception:
                                            pass

                                    pdf.set_y(start_y + max_row_h + 5.0)
                            except Exception as e_img:
                                print(f"Lỗi chèn ảnh bằng chứng: {e_img}")

                        # Nếu phần bảng/ảnh gần kín trang, tự động chuyển cụm Xác nhận & Chữ ký sang trang mới
                        if float(pdf.get_y()) + 55.0 > 195.0:
                            pdf.add_page()
                        else:
                            pdf.ln(4)

                        pdf.set_font(font_family, style="", size=9)
                        pdf.multi_cell(
                            0, 5,
                            safe_pdf_text(
                                "XÁC NHẬN: Đại lý cam kết đã kiểm tra kỹ, đếm và nhận đủ các bản C/O GỐC (có mộc đỏ) ghi trong danh sách trên. "
                                "Mọi sự thất lạc sau thời điểm ký nhận này hoàn toàn thuộc trách nhiệm của Đại lý.",
                                use_unicode_font,
                            ),
                            align="L",
                        )
                        pdf.ln(3)

                        pdf.set_font(font_family, style="B", size=12)
                        pdf.cell(135, 8, safe_pdf_text("ĐẠI DIỆN BÀN GIAO", use_unicode_font), align="C")
                        pdf.cell(135, 8, safe_pdf_text("ĐẠI LÝ KÍ NHẬN - ĐÃ NHẬN ĐỦ", use_unicode_font), align="C", new_x="LMARGIN", new_y="NEXT")

                        img_temp_path = os.path.join(tempfile.gettempdir(), "temp_signature.png")
                        img_rgb.save(img_temp_path, format="PNG")
                        current_y = float(pdf.get_y()) + 2.0
                        sig_w = 50.0
                        sig_h = min(22.0, (float(img_rgb.height) / max(1.0, float(img_rgb.width))) * sig_w)
                        pdf.image(img_temp_path, x=188.0, y=current_y, w=sig_w, h=sig_h)

                        try:
                            if os.path.exists(img_temp_path):
                                os.remove(img_temp_path)
                        except Exception:
                            pass

                        pdf.ln(sig_h + 4.0)
                        pdf.set_font(font_family, style="B", size=11)
                        pdf.cell(135, 6, "", align="C")
                        pdf.cell(135, 6, safe_pdf_text(ten_dai_ly, use_unicode_font), align="C", new_x="LMARGIN", new_y="NEXT")

                        pdf_bytes = bytes(pdf.output())

                        ten_goc = st.session_state.get("ten_file_goc", "")
                        if ten_goc:
                            ten_file_xuat_ra = f"{os.path.splitext(ten_goc)[0]}_Da_Ky.pdf"
                        else:
                            ten_file_xuat_ra = f"Phieu_Ban_Giao_CO_{ten_dai_ly}_{datetime.date.today().strftime('%d_%m_%Y')}.pdf"

                        st.session_state["signed_pdf_bytes"] = pdf_bytes
                        st.session_state["signed_pdf_name"] = ten_file_xuat_ra
                        st.session_state["show_signed_pdf_preview"] = False

            if st.session_state.get("signed_pdf_bytes"):
                st.success(f"✅ File đã ký sẵn sàng: **{st.session_state['signed_pdf_name']}**")
                col_dl_pdf, col_prev_pdf = st.columns([2, 1])
                with col_dl_pdf:
                    st.download_button(
                        label="📥 TẢI FILE PDF ĐÃ KÝ VỀ MÁY / ĐIỆN THOẠI",
                        data=st.session_state["signed_pdf_bytes"],
                        file_name=st.session_state["signed_pdf_name"],
                        mime="application/octet-stream",
                        type="primary",
                        use_container_width=True,
                    )
                with col_prev_pdf:
                    is_previewing = st.session_state.get("show_signed_pdf_preview", False)
                    btn_preview_label = "❌ ĐÓNG XEM TRƯỚC" if is_previewing else "👁️ XEM TRƯỚC PDF"
                    if st.button(btn_preview_label, use_container_width=True, key="btn_toggle_preview_signed_pdf"):
                        st.session_state["show_signed_pdf_preview"] = not is_previewing
                        st.rerun()

                if st.session_state.get("show_signed_pdf_preview", False):
                    with st.container(border=True):
                        st.markdown(f"**📄 Xem trước: {st.session_state['signed_pdf_name']}**")
                        try:
                            with pdfplumber.open(io.BytesIO(st.session_state["signed_pdf_bytes"])) as pdf_prev:
                                total_pages = len(pdf_prev.pages)
                                for p_idx, p_page in enumerate(pdf_prev.pages, start=1):
                                    st.caption(f"Trang {p_idx}/{total_pages}")
                                    page_img = p_page.to_image(resolution=150).original
                                    st.image(page_img, use_container_width=True)
                        except Exception as prev_err:
                            st.warning(f"Không thể hiển thị bản xem trước: {prev_err}")

            st.markdown("<div style='margin-top: 10px;'></div>", unsafe_allow_html=True)
            if st.button("🔄 Tải Lại Phiên Mới (Xóa Trắng)"):
                st.session_state["ocr_data"] = []
                st.session_state["ten_file_goc"] = ""
                st.session_state["tab3_header_info"] = {}
                st.session_state["last_loaded_excel_sig"] = ""
                st.session_state["signed_pdf_bytes"] = None
                st.session_state["signed_pdf_name"] = ""
                st.session_state["show_signed_pdf_preview"] = False
                keys_to_reset = ["upload_pdfs_ocr", "upload_excel_to_sign", "co_data_editor", "canvas_ky_ten_2"]
                for key in keys_to_reset:
                    if key in st.session_state:
                        del st.session_state[key]
                st.session_state["reset_uploader_key"] += 1
                st.rerun()

    vung_trich_xuat_va_ky_nhan()