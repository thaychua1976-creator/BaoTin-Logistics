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
# --- GIẢI THUẬT SCAN ẢNH CHỨNG TỪ C/O SANG PDF A4 (CHUYỂN THỂ TỪ INDEX.HTML) ---
def _fit_line_ransac_py(points, is_horizontal=True):
    """Ước lượng đường biên giấy bằng RANSAC + bình phương tối thiểu (tương đương fitLineRansac)."""
    if not points or len(points) < 10:
        return None
    n = len(points)
    best_inliers = []
    tol = 2.6
    step = max(1, n // 60)

    for i in range(0, n, step):
        for j in range(i + step, n, step):
            p1, p2 = points[i], points[j]
            if is_horizontal:
                dx = p2[0] - p1[0]
                if abs(dx) < 12:
                    continue
                m = (p2[1] - p1[1]) / dx
                if abs(m) > 0.35:
                    continue
                c = p1[1] - m * p1[0]
                inliers = [p for p in points if abs(p[1] - (m * p[0] + c)) <= tol]
            else:
                dy = p2[1] - p1[1]
                if abs(dy) < 12:
                    continue
                m = (p2[0] - p1[0]) / dy
                if abs(m) > 0.35:
                    continue
                c = p1[0] - m * p1[1]
                inliers = [p for p in points if abs(p[0] - (m * p[1] + c)) <= tol]
            if len(inliers) > len(best_inliers):
                best_inliers = inliers

    pts = best_inliers if len(best_inliers) >= 6 else points
    us = [p[0] if is_horizontal else p[1] for p in pts]
    vs = [p[1] if is_horizontal else p[0] for p in pts]
    count = len(pts)
    sum_u = sum(us)
    sum_v = sum(vs)
    sum_uu = sum(u * u for u in us)
    sum_uv = sum(u * v for u, v in zip(us, vs))
    denom = count * sum_uu - sum_u * sum_u
    if abs(denom) < 1e-6:
        return (0.0, sum_v / count)
    m = (count * sum_uv - sum_u * sum_v) / denom
    if abs(m) > 0.35:
        m = 0.0
    c = (sum_v - m * sum_u) / count
    return (m, c)


def phat_hien_khung_a4_tu_anh(pil_img, crop_mode="auto"):
    """
    Nhận diện 4 góc tờ giấy A4 hoặc vùng chữ, bảo vệ nội dung không bị cắt lẹm
    (tương đương detectDocumentQuadFromImage trong index.html).
    Trả về tuple 4 điểm chuẩn hóa (tl, tr, br, bl) theo tỷ lệ [0..1].
    """
    import numpy as np
    from collections import deque

    full_quad = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    if crop_mode == "full":
        return full_quad

    orig_w, orig_h = pil_img.size
    max_side = 440
    scale = min(1.0, max_side / max(1, max(orig_w, orig_h)))
    W = max(40, int(round(orig_w * scale)))
    H = max(40, int(round(orig_h * scale)))

    small = pil_img.resize((W, H))
    arr = np.asarray(small, dtype=np.float32)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)

    y0_c, y1_c = int(H * 0.35), int(H * 0.65)
    x0_c, x1_c = int(W * 0.35), int(W * 0.65)
    core_mask = (lum[y0_c:y1_c, x0_c:x1_c] > 125) & (sat[y0_c:y1_c, x0_c:x1_c] < 45)
    if np.any(core_mask):
        core_l = lum[y0_c:y1_c, x0_c:x1_c][core_mask]
        core_r = r[y0_c:y1_c, x0_c:x1_c][core_mask]
        core_g = g[y0_c:y1_c, x0_c:x1_c][core_mask]
        core_b = b[y0_c:y1_c, x0_c:x1_c][core_mask]
        order = np.argsort(-core_l)
        pick = order[int(len(order) * 0.25)]
        ref_l, ref_r, ref_g, ref_b = float(core_l[pick]), float(core_r[pick]), float(core_g[pick]), float(core_b[pick])
    else:
        ref_l = ref_r = ref_g = ref_b = 215.0

    ink_mask = ((lum < ref_l - 48) | ((sat > 42) & (lum < ref_l - 15))).astype(np.uint8)
    ink_mask[:2, :] = 0
    ink_mask[-2:, :] = 0
    ink_mask[:, :2] = 0
    ink_mask[:, -2:] = 0

    padded_ink = np.pad(ink_mask, 2, mode="constant")
    neighbor_sum = sum(
        padded_ink[dy:dy + H, dx:dx + W]
        for dy in range(5) for dx in range(5)
    )
    valid_ink = (ink_mask == 1) & (neighbor_sum >= 3)

    dilate_r = max(3, int(round(min(W, H) * 0.012)))
    safe_content = np.zeros((H, W), dtype=bool)
    ys_ink, xs_ink = np.where(valid_ink)
    for y, x in zip(ys_ink, xs_ink):
        safe_content[max(0, y - dilate_r):min(H, y + dilate_r + 1),
                     max(0, x - dilate_r):min(W, x + dilate_r + 1)] = True

    ys_safe, xs_safe = np.where(safe_content)
    content_count = len(xs_safe)
    if content_count > 50:
        min_cx, max_cx = int(xs_safe.min()), int(xs_safe.max())
        min_cy, max_cy = int(ys_safe.min()), int(ys_safe.max())
    else:
        min_cx, max_cx, min_cy, max_cy = 0, W - 1, 0, H - 1

    if crop_mode == "content" and content_count > 50:
        pad_x = int(round(W * 0.025))
        pad_y = int(round(H * 0.02))
        x0 = max(0, min_cx - pad_x) / W
        y0 = max(0, min_cy - pad_y) / H
        x1 = min(W, max_cx + pad_x) / W
        y1 = min(H, max_cy + pad_y) / H
        return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))

    color_diff = np.maximum(np.maximum(np.abs(r - ref_r), np.abs(g - ref_g)), np.abs(b - ref_b))
    is_paper = (lum >= ref_l - 52) & (sat <= 34) & (color_diff <= 46) & (np.abs(lum - ref_l) <= 55)

    bg_mask = np.zeros((H, W), dtype=bool)
    q = deque()
    for x in range(W):
        for y in (0, H - 1):
            if not bg_mask[y, x] and not safe_content[y, x] and not is_paper[y, x]:
                bg_mask[y, x] = True
                q.append((x, y))
    for y in range(H):
        for x in (0, W - 1):
            if not bg_mask[y, x] and not safe_content[y, x] and not is_paper[y, x]:
                bg_mask[y, x] = True
                q.append((x, y))

    while q:
        cx, cy = q.popleft()
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < W and 0 <= ny < H and not bg_mask[ny, nx] and not safe_content[ny, nx]:
                ndiff = max(abs(float(r[ny, nx]) - float(r[cy, cx])),
                            abs(float(g[ny, nx]) - float(g[cy, cx])),
                            abs(float(b[ny, nx]) - float(b[cy, cx])))
                if not is_paper[ny, nx] and ndiff <= 28:
                    bg_mask[ny, nx] = True
                    q.append((nx, ny))

    top_pts, bot_pts, left_pts, right_pts = [], [], [], []
    for x in range(int(W * 0.08), int(W * 0.92), 2):
        non_bg = np.where(~bg_mask[:, x])[0]
        if len(non_bg) > 0 and (non_bg[-1] - non_bg[0]) > H * 0.45:
            top_pts.append((float(x), float(non_bg[0])))
            bot_pts.append((float(x), float(non_bg[-1])))

    for y in range(int(H * 0.08), int(H * 0.92), 2):
        non_bg = np.where(~bg_mask[y, :])[0]
        if len(non_bg) > 0 and (non_bg[-1] - non_bg[0]) > W * 0.45:
            left_pts.append((float(non_bg[0]), float(y)))
            right_pts.append((float(non_bg[-1]), float(y)))

    top_l = _fit_line_ransac_py(top_pts, True)
    bot_l = _fit_line_ransac_py(bot_pts, True)
    left_l = _fit_line_ransac_py(left_pts, False)
    right_l = _fit_line_ransac_py(right_pts, False)

    if not (top_l and bot_l and left_l and right_l):
        return full_quad

    def _intersect(h_line, v_line):
        denom = 1.0 - h_line[0] * v_line[0]
        if abs(denom) < 1e-4:
            return (v_line[1], h_line[1])
        y = (h_line[0] * v_line[1] + h_line[1]) / denom
        x = v_line[0] * y + v_line[1]
        return (x, y)

    tl_px = _intersect(top_l, left_l)
    tr_px = _intersect(top_l, right_l)
    br_px = _intersect(bot_l, right_l)
    bl_px = _intersect(bot_l, left_l)

    clamp01 = lambda v: max(0.0, min(1.0, float(v)))
    pad_x, pad_y = 0.015, 0.015
    tl = [clamp01(tl_px[0] / W - pad_x), clamp01(tl_px[1] / H - pad_y)]
    tr = [clamp01(tr_px[0] / W + pad_x), clamp01(tr_px[1] / H - pad_y)]
    br = [clamp01(br_px[0] / W + pad_x), clamp01(br_px[1] / H + pad_y)]
    bl = [clamp01(bl_px[0] / W - pad_x), clamp01(bl_px[1] / H + pad_y)]

    if content_count > 40:
        min_sx = clamp01(min_cx / W - 0.02)
        max_sx = clamp01(max_cx / W + 0.02)
        min_sy = clamp01(min_cy / H - 0.018)
        max_sy = clamp01(max_cy / H + 0.018)
        tl[0] = min(tl[0], min_sx)
        bl[0] = min(bl[0], min_sx)
        tr[0] = max(tr[0], max_sx)
        br[0] = max(br[0], max_sx)
        tl[1] = min(tl[1], min_sy)
        tr[1] = min(tr[1], min_sy)
        bl[1] = max(bl[1], max_sy)
        br[1] = max(br[1], max_sy)

    import math
    w_top = math.hypot(tr[0] - tl[0], tr[1] - tl[1])
    w_bot = math.hypot(br[0] - bl[0], br[1] - bl[1])
    h_left = math.hypot(bl[0] - tl[0], bl[1] - tl[1])
    h_right = math.hypot(br[0] - tr[0], br[1] - tr[1])
    if min(w_top, w_bot, h_left, h_right) < 0.35:
        return full_quad

    return (tuple(tl), tuple(tr), tuple(br), tuple(bl))


def xu_ly_anh_scan_a4(pil_img, rotation_deg=0, filter_mode="magic", crop_mode="auto", max_side=2400):
    """
    Nắn phẳng 4 góc A4 (Perspective Transform), xoay và khử bóng đổ nền giấy
    nhưng giữ nguyên mộc đỏ tươi & chữ xanh (tương đương buildProcessedScanCanvas).
    """
    import numpy as np
    from PIL import Image, ImageOps, ImageFilter

    img = ImageOps.exif_transpose(pil_img).convert("RGB")
    orig_w, orig_h = img.size

    quad = phat_hien_khung_a4_tu_anh(img, crop_mode=crop_mode)
    tl, tr, br, bl = [(q[0] * orig_w, q[1] * orig_h) for q in quad]

    import math
    crop_w = max(20, int(round(max(math.hypot(tr[0] - tl[0], tr[1] - tl[1]),
                                   math.hypot(br[0] - bl[0], br[1] - bl[1])))))
    crop_h = max(20, int(round(max(math.hypot(bl[0] - tl[0], bl[1] - tl[1]),
                                   math.hypot(br[0] - tr[0], br[1] - tr[1])))))

    pre_scale = min(1.0, max_side / max(1, max(crop_w, crop_h)))
    crop_w = max(20, int(round(crop_w * pre_scale)))
    crop_h = max(20, int(round(crop_h * pre_scale)))

    dst_pts = [(0.0, 0.0), (float(crop_w), 0.0), (float(crop_w), float(crop_h)), (0.0, float(crop_h))]
    src_pts = [tl, tr, br, bl]
    matrix = []
    for (x, y), (u, v) in zip(dst_pts, src_pts):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    A = np.array(matrix, dtype=np.float64)
    B = np.array([coord for pt in src_pts for coord in pt], dtype=np.float64)
    coeffs = np.linalg.solve(A, B)

    warped = img.transform((crop_w, crop_h), Image.Transform.PERSPECTIVE, tuple(coeffs), resample=Image.Resampling.BICUBIC)

    rot = int(rotation_deg) % 360
    if rot != 0:
        warped = warped.rotate(-rot, expand=True, fillcolor=(255, 255, 255))

    if filter_mode == "original":
        return warped

    arr = np.asarray(warped, dtype=np.float32)
    H, W, _ = arr.shape
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b

    grid_rows, grid_cols = 44, 32
    small_lum = np.asarray(
        Image.fromarray(np.clip(lum, 0, 255).astype(np.uint8)).resize((grid_cols * 4, grid_rows * 4)),
        dtype=np.float32
    )
    blocks = small_lum.reshape(grid_rows, 4, grid_cols, 4).transpose(0, 2, 1, 3).reshape(grid_rows, grid_cols, 16)
    p90_grid = np.maximum(130.0, np.percentile(blocks, 90, axis=2))
    illum_map = np.asarray(
        Image.fromarray(p90_grid.astype(np.uint8)).resize((W, H), resample=Image.Resampling.BILINEAR),
        dtype=np.float32
    )

    gain = (250.0 if filter_mode == "bw" else 251.0) / np.maximum(105.0, illum_map)
    r = np.minimum(255.0, r * gain)
    g = np.minimum(255.0, g * gain)
    b = np.minimum(255.0, b * gain)

    if filter_mode == "bw":
        gray = 0.299 * r + 0.587 * g + 0.114 * b
        out = np.where(gray >= 212.0, 255.0,
              np.where(gray <= 145.0, 0.0,
                       np.power((gray - 145.0) / 67.0, 1.35) * 255.0))
        res_img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="L").convert("RGB")
        return res_img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=135, threshold=4))

    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    sat = max_c - min_c
    red_excess = r - np.maximum(g, b)
    blue_excess = b - np.maximum(r, g)

    red_mask = (red_excess > 22.0) & (r > 90.0)
    boost = np.minimum(1.24, 1.08 + (red_excess / 255.0) * 0.25)
    r = np.where(red_mask, np.minimum(255.0, r * boost + 10.0), r)
    g = np.where(red_mask, np.maximum(0.0, g * 0.78 - 6.0), g)
    b = np.where(red_mask, np.maximum(0.0, b * 0.78 - 6.0), b)

    blue_mask = (blue_excess > 24.0) & (b > 85.0)
    neutral_mask = (~red_mask) & (~blue_mask) & (sat <= 40.0)
    lum_n = 0.299 * r + 0.587 * g + 0.114 * b

    header_rows = np.zeros((H, W), dtype=bool)
    header_rows[:int(H * 0.30), :] = True
    hi_thresh = np.where(header_rows, 210.0, 218.0)
    span = np.where(header_rows, 68.0, 76.0)

    clean_lum = np.where(
        lum_n >= hi_thresh,
        255.0,
        np.where(
            lum_n <= 142.0,
            np.maximum(0.0, lum_n * 0.62),
            68.0 + np.power(np.clip((lum_n - 142.0) / span, 0.0, 1.0), 1.55) * 187.0
        )
    )

    r = np.where(neutral_mask, clean_lum, r)
    g = np.where(neutral_mask, clean_lum, g)
    b = np.where(neutral_mask, clean_lum, b)

    out_rgb = np.stack([r, g, b], axis=-1)
    res_img = Image.fromarray(np.clip(out_rgb, 0, 255).astype(np.uint8), mode="RGB")
    return res_img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=140, threshold=4))


# ---------------------------------
# --- GIẢI THUẬT CAMERA SCAN TÀI LIỆU / ẢNH -> PDF (KHỬ BÓNG MỜ HÌNH THÁI HỌC, CHỐNG NGHIÊNG CHUẨN, GIỮ MÀU GỐC) ---
def _uoc_luong_nen_giay_hinh_thai(pil_rgb, filter_size=29, blur_radius=11):
    """
    Ước lượng bản đồ ánh sáng bề mặt giấy bằng phép giãn nở hình thái học (MaxFilter)
    kết hợp làm mượt Gaussian -> loại bỏ hoàn toàn bóng đổ tay/đèn nhưng không bao giờ
    tạo vết đen hay halos quanh chữ.
    """
    import numpy as np
    from PIL import Image, ImageFilter

    W, H = pil_rgb.size
    work_max = 800
    scale = min(1.0, work_max / max(1, max(W, H)))
    aw = max(40, int(round(W * scale)))
    ah = max(40, int(round(H * scale)))

    small = pil_rgb.resize((aw, ah), Image.Resampling.BILINEAR)
    r_ch, g_ch, b_ch = small.split()

    bg_channels = []
    for ch in (r_ch, g_ch, b_ch):
        dilated = ch.filter(ImageFilter.MaxFilter(size=filter_size))
        smoothed = dilated.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        full_bg = np.asarray(smoothed.resize((W, H), Image.Resampling.BILINEAR), dtype=np.float32)
        bg_floor = max(110.0, float(np.percentile(full_bg, 35)) * 0.72)
        bg_channels.append(np.maximum(bg_floor, full_bg))

    return bg_channels[0], bg_channels[1], bg_channels[2]


def _chong_nghieng_tai_lieu(pil_norm_rgb):
    """
    Đo góc nghiêng dòng chữ trên ảnh đã khử bóng bằng cách nối liền các ký tự theo chiều ngang
    và tìm góc cho biên ngang dòng chữ sắc nét nhất (phạm vi -18° đến +18°, bước tinh 0.15°).
    Trả về (ảnh_đã_xoay_thẳng, góc_nghiêng_đã_sửa).
    """
    import numpy as np
    from PIL import Image

    W, H = pil_norm_rgb.size
    if W < 100 or H < 100:
        return pil_norm_rgb, 0.0

    max_side = 500
    scale = min(1.0, max_side / max(W, H))
    pw = max(64, int(round(W * scale)))
    ph = max(64, int(round(H * scale)))

    gray = np.asarray(pil_norm_rgb.convert("L").resize((pw, ph), Image.Resampling.BILINEAR), dtype=np.float32)

    # Trích xuất cường độ mực chữ (trên nền đã khử bóng ~250, mực chữ có giá trị < 220)
    ink = np.clip(235.0 - gray, 0.0, 255.0)
    ink = np.where(ink > 24.0, ink, 0.0)

    # Loại bỏ vùng rìa 8% để không bị viền bàn/khung ảnh làm nhiễu
    mx, my = int(pw * 0.08), int(ph * 0.08)
    ink[:my, :] = 0.0
    ink[ph - my:, :] = 0.0
    ink[:, :mx] = 0.0
    ink[:, pw - mx:] = 0.0

    # Nối liền các chữ cái thành dải ngang liên tục (cửa sổ ngang 15px)
    csum = np.cumsum(ink, axis=1)
    h_band = np.zeros_like(ink)
    h_band[:, 15:] = (csum[:, 15:] - csum[:, :-15]) / 15.0

    # Lấy biên trên/dưới của các dòng chữ ngang (loại bỏ đường kẻ dọc bảng)
    v_edge = np.abs(h_band[2:, :] - h_band[:-2, :])
    ey, ex = np.where(v_edge > 14.0)
    if len(ex) < 90:
        return pil_norm_rgb, 0.0

    # Giữ tối đa 4500 điểm biên mạnh nhất để tính nhanh & chuẩn
    if len(ex) > 4500:
        weights = v_edge[ey, ex]
        top_idx = np.argpartition(weights, -4500)[-4500:]
        ey, ex = ey[top_idx], ex[top_idx]

    cx, cy = pw * 0.5, ph * 0.5
    dx = ex.astype(np.float32) - cx
    dy = (ey + 1.0).astype(np.float32) - cy
    max_r = float(np.hypot(cx, cy))
    bins = int(np.ceil(max_r * 2.0)) + 8
    half_bins = bins // 2

    def _score_angle(deg):
        rad = np.deg2rad(deg)
        ry = np.rint(dx * np.sin(rad) + dy * np.cos(rad)).astype(np.int32) + half_bins
        valid = (ry >= 0) & (ry < bins)
        hist = np.bincount(ry[valid], minlength=bins)
        return float(np.sum(hist.astype(np.int64) ** 2))

    zero_score = _score_angle(0.0)
    best_angle = 0.0
    best_score = zero_score

    for deg in np.arange(-18.0, 18.01, 0.6):
        sc = _score_angle(float(deg))
        if sc > best_score:
            best_score = sc
            best_angle = float(deg)

    for deg in np.arange(best_angle - 0.8, best_angle + 0.81, 0.15):
        sc = _score_angle(float(deg))
        if sc > best_score:
            best_score = sc
            best_angle = float(deg)

    if abs(best_angle) < 0.6 or best_score < zero_score * 1.12:
        return pil_norm_rgb, 0.0

    rotated = pil_norm_rgb.rotate(
        -best_angle,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=(255, 255, 255)
    )
    return rotated, round(best_angle, 2)


def _xu_ly_camera_scan_chat_luong_cao(
    pil_img,
    rotation_deg=0,
    fine_angle_deg=0.0,
    auto_deskew=True,
    crop_mode="full",
    sharpness_level="Cao (Khử nhòe mạnh)",
    max_side=2400
):
    """
    Quy trình khôi phục tài liệu chụp từ Camera / Ảnh:
    1. Cắt viền giấy nếu chọn, nâng độ phân giải ảnh webcam nhỏ để tránh vỡ chữ.
    2. Khử bóng đổ hình thái học (MaxFilter + GaussianBlur) từng kênh R-G-B -> nền trắng sạch, không vết đen.
    3. Tự động cân thẳng dòng chữ nghiêng + áp dụng góc tinh chỉnh.
    4. Kéo đậm nét chữ mờ theo độ chênh cục bộ & giữ nguyên màu mộc đỏ, mực xanh.
    5. Làm sắc nét biên chữ (UnsharpMask).
    Trả về (pil_ket_qua, goc_nghieng_tu_dong).
    """
    import math
    import numpy as np
    from PIL import Image, ImageOps, ImageFilter

    img = ImageOps.exif_transpose(pil_img).convert("RGB")
    orig_w, orig_h = img.size

    if crop_mode != "full":
        quad = phat_hien_khung_a4_tu_anh(img, crop_mode=crop_mode)
        tl, tr, br, bl = [(q[0] * orig_w, q[1] * orig_h) for q in quad]
        crop_w = max(20, int(round(max(math.hypot(tr[0] - tl[0], tr[1] - tl[1]),
                                       math.hypot(br[0] - bl[0], br[1] - bl[1])))))
        crop_h = max(20, int(round(max(math.hypot(bl[0] - tl[0], bl[1] - tl[1]),
                                       math.hypot(br[0] - tr[0], br[1] - tr[1])))))
        pre_scale = min(1.0, max_side / max(1, max(crop_w, crop_h)))
        crop_w = max(20, int(round(crop_w * pre_scale)))
        crop_h = max(20, int(round(crop_h * pre_scale)))

        dst_pts = [(0.0, 0.0), (float(crop_w), 0.0), (float(crop_w), float(crop_h)), (0.0, float(crop_h))]
        src_pts = [tl, tr, br, bl]
        matrix = []
        for (x, y), (u, v) in zip(dst_pts, src_pts):
            matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
            matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        coeffs = np.linalg.solve(
            np.array(matrix, dtype=np.float64),
            np.array([coord for pt in src_pts for coord in pt], dtype=np.float64)
        )
        warped = img.transform((crop_w, crop_h), Image.Transform.PERSPECTIVE, tuple(coeffs), resample=Image.Resampling.BICUBIC)
    else:
        pre_scale = min(1.0, max_side / max(1, max(orig_w, orig_h)))
        warped = img.resize(
            (max(20, int(round(orig_w * pre_scale))), max(20, int(round(orig_h * pre_scale)))),
            Image.Resampling.BICUBIC
        )

    # Nếu ảnh chụp trực tiếp từ webcam/camera có độ phân giải thấp (< 1600px), nâng độ phân giải trước khi làm nét
    w_cur, h_cur = warped.size
    if max(w_cur, h_cur) < 1600:
        up_scale = min(float(max_side) / max(w_cur, h_cur), 1800.0 / max(w_cur, h_cur))
        if up_scale > 1.05:
            warped = warped.resize(
                (int(round(w_cur * up_scale)), int(round(h_cur * up_scale))),
                Image.Resampling.LANCZOS
            )

    # Bước 1: Khử bóng đổ bằng hình thái học từng kênh R-G-B (không tạo vết đen)
    bg_r, bg_g, bg_b = _uoc_luong_nen_giay_hinh_thai(warped, filter_size=29, blur_radius=11)
    arr_raw = np.asarray(warped, dtype=np.float32)
    r_norm = np.clip((arr_raw[:, :, 0] * 252.0) / bg_r, 0.0, 255.0)
    g_norm = np.clip((arr_raw[:, :, 1] * 252.0) / bg_g, 0.0, 255.0)
    b_norm = np.clip((arr_raw[:, :, 2] * 252.0) / bg_b, 0.0, 255.0)
    norm_img = Image.fromarray(np.stack([r_norm, g_norm, b_norm], axis=-1).astype(np.uint8), mode="RGB")

    # Bước 2: Chống nghiêng dòng chữ trên nền đã khử bóng
    detected_skew = 0.0
    if auto_deskew:
        norm_img, detected_skew = _chong_nghieng_tai_lieu(norm_img)

    if abs(float(fine_angle_deg)) >= 0.1:
        norm_img = norm_img.rotate(
            -float(fine_angle_deg),
            resample=Image.Resampling.BICUBIC,
            expand=True,
            fillcolor=(255, 255, 255)
        )

    rot = int(rotation_deg) % 360
    if rot != 0:
        norm_img = norm_img.rotate(-rot, expand=True, fillcolor=(255, 255, 255))

    # Bước 3: Kéo đậm nét chữ mờ theo độ chênh cục bộ & giữ nguyên màu tài liệu
    arr = np.asarray(norm_img, dtype=np.float32)
    W_f, H_f = norm_img.size
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    sat = max_c - min_c

    # Tính nền cục bộ quanh từng ký tự để phát hiện nét chữ mờ
    ref_scale = min(1.0, 900.0 / max(1, max(W_f, H_f)))
    rw = max(40, int(round(W_f * ref_scale)))
    rh = max(40, int(round(H_f * ref_scale)))
    local_bg_small = Image.fromarray(np.clip(lum, 0, 255).astype(np.uint8)).resize((rw, rh), Image.Resampling.BILINEAR)
    local_bg_small = local_bg_small.filter(ImageFilter.GaussianBlur(radius=10))
    local_bg = np.asarray(local_bg_small.resize((W_f, H_f), Image.Resampling.BILINEAR), dtype=np.float32)

    ink_drop = np.maximum(0.0, local_bg - lum)
    is_colored = sat > 22.0
    is_paper_bg = (lum >= 216.0) & (ink_drop < 8.5) & (~is_colored)

    boost_strength = 1.65 if "Mạnh" in sharpness_level else (1.20 if "Vừa" in sharpness_level else 0.75)
    # Vùng có màu (mộc đỏ, chữ ký xanh) chỉ tăng độ đậm nhẹ để giữ nguyên sắc màu tươi
    effective_boost = np.where(is_colored, 0.22, boost_strength)

    target_lum = np.where(
        is_paper_bg,
        255.0,
        np.clip(lum - ink_drop * effective_boost, 0.0, 255.0)
    )

    lum_safe = np.maximum(lum, 1.0)
    ratio = target_lum / lum_safe

    r_out = np.where(is_paper_bg, 255.0, np.clip(r * ratio, 0.0, 255.0))
    g_out = np.where(is_paper_bg, 255.0, np.clip(g * ratio, 0.0, 255.0))
    b_out = np.where(is_paper_bg, 255.0, np.clip(b * ratio, 0.0, 255.0))

    # Giữ và tăng nhẹ độ tươi cho mộc đỏ / mực xanh
    mean_c = (r_out + g_out + b_out) / 3.0
    r_out = np.where(is_colored, np.clip(mean_c + (r_out - mean_c) * 1.18, 0.0, 255.0), r_out)
    g_out = np.where(is_colored, np.clip(mean_c + (g_out - mean_c) * 1.18, 0.0, 255.0), g_out)
    b_out = np.where(is_colored, np.clip(mean_c + (b_out - mean_c) * 1.18, 0.0, 255.0), b_out)

    res_img = Image.fromarray(np.clip(np.stack([r_out, g_out, b_out], axis=-1), 0, 255).astype(np.uint8), mode="RGB")

    # Bước 4: Làm nét biên chữ
    if "Mạnh" in sharpness_level:
        res_img = res_img.filter(ImageFilter.UnsharpMask(radius=1.5, percent=175, threshold=2))
    elif "Vừa" in sharpness_level:
        res_img = res_img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=135, threshold=3))
    else:
        res_img = res_img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=95, threshold=4))

    return res_img, detected_skew
####################################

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

tab_ocr_co, tab_scan_co, tab_cam_scan = st.tabs([
    "🤖 TRÍCH XUẤT C/O TẠO FILE GIAO ĐẠI LÝ",
    "📸 SCAN ẢNH C/O -> PDF & LỌC MÃ",
    "📷 CAMERA SCAN TÀI LIỆU / ẢNH -> PDF"
])


# ==========================================
# TAB 1: TRÍCH XUẤT C/O BẰNG AI & ĐẠI LÝ KÝ NHẬN BẢN GỐC (GIỮ NGUYÊN)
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

        if che_do_tab3 == "1️⃣ Quét PDF Mới & Chỉnh Sửa":
            current_pdf_key = f"upload_pdfs_ocr_{st.session_state['reset_uploader_key']}"
            uploaded_pdfs = st.file_uploader("📂 Kéo thả file PDF C/O vào đây", type=["pdf"], accept_multiple_files=True, key=current_pdf_key)

            if uploaded_pdfs:
                if st.button("🚀 Bắt Đầu Quét & Trích Xuất", type="primary"):
                    with st.spinner("⏳ Đang xử lý siêu tốc..."):
                        extracted_data = []
                        pattern = r'([A-Z0-9.\-\s]{0,20})(\d{2})\s*[-/|17lI\.]\s*(\d{2})\s*[-/|17lI\.]\s*([0-9A-Z\s]{5,15})'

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

            clean_df = edited_df.copy()
            if not clean_df.empty:
                clean_df = clean_df[clean_df["SỐ C/O BẢN GỐC"].notna() & (clean_df["SỐ C/O BẢN GỐC"].astype(str).str.strip() != "")].reset_index(drop=True)
                clean_df["STT"] = range(1, len(clean_df) + 1)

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


# ==========================================
# TAB 2: SCAN ẢNH C/O -> TẠO PDF A4 & LỌC MÃ C/O (GIỮ NGUYÊN)
# ==========================================
with tab_scan_co:
    st.markdown("#### 📸 Scan Ảnh Chứng Từ C/O Sang PDF A4 & Trích Xuất Mã C/O")
    st.caption("Tự động nhận diện viền giấy A4, cắt bỏ nền thừa, giữ mộc đỏ tươi & chữ xanh, cho nút tải PDF trực tiếp về điện thoại và tự động trích xuất mã C/O.")

    @st.fragment
    def vung_scan_anh_tao_pdf():
        from PIL import Image
        from fpdf import FPDF
        import pdfplumber

        if "scan_rotations" not in st.session_state:
            st.session_state["scan_rotations"] = {}
        if "scan_reset_key" not in st.session_state:
            st.session_state["scan_reset_key"] = 0

        col_opt1, col_opt2, col_opt3, col_opt4 = st.columns([1.4, 1.4, 1.1, 1.3])
        crop_mode_label = col_opt1.selectbox(
            "Chế độ cắt bỏ nền thừa:",
            [
                "Tự động cắt gọn nền thừa (Trọn trang A4)",
                "Cắt sát vùng chữ / bảng nội dung",
                "Giữ nguyên toàn bộ khung ảnh gốc"
            ],
            index=0
        )
        crop_mode_map = {
            "Tự động cắt gọn nền thừa (Trọn trang A4)": "auto",
            "Cắt sát vùng chữ / bảng nội dung": "content",
            "Giữ nguyên toàn bộ khung ảnh gốc": "full"
        }
        crop_mode = crop_mode_map[crop_mode_label]

        filter_mode_label = col_opt2.selectbox(
            "Chế độ xử lý màu Scan:",
            [
                "Scan Sắc Nét (Xóa bóng, mộc đỏ tươi)",
                "Scan Trắng Đen (Độ nét cao)",
                "Giữ Màu Ảnh Gốc"
            ],
            index=0
        )
        filter_mode_map = {
            "Scan Sắc Nét (Xóa bóng, mộc đỏ tươi)": "magic",
            "Scan Trắng Đen (Độ nét cao)": "bw",
            "Giữ Màu Ảnh Gốc": "original"
        }
        filter_mode = filter_mode_map[filter_mode_label]

        page_size_mode = col_opt3.selectbox(
            "Khổ giấy PDF:",
            ["A4 Tự động", "A4 Dọc", "A4 Ngang"],
            index=0
        )

        default_pdf_name = f"CO_Scan_{datetime.date.today().strftime('%Y-%m-%d')}"
        raw_pdf_name = col_opt4.text_input("Tên file PDF xuất ra:", value=default_pdf_name)

        c_q1, c_q2, c_q3 = st.columns([1.2, 1.2, 1.6])
        margin_mm = c_q1.selectbox("Canh lề trang PDF:", [0, 5, 10], format_func=lambda x: "Tràn lề (0 mm)" if x == 0 else f"Lề {x} mm", index=0)
        quality_mode = c_q2.selectbox("Chất lượng ảnh:", ["Siêu nét 300 DPI", "Tiêu chuẩn", "Nén nhẹ gửi Zalo"], index=0)
        auto_extract_co = c_q3.checkbox("Tự động trích xuất mã C/O sang lưới bên dưới sau khi tạo PDF", value=True)

        max_side = 2500 if quality_mode == "Siêu nét 300 DPI" else (1850 if quality_mode == "Tiêu chuẩn" else 1400)
        jpeg_quality = 92 if quality_mode == "Siêu nét 300 DPI" else (82 if quality_mode == "Tiêu chuẩn" else 72)

        uploaded_scan_imgs = st.file_uploader(
            "📷 Chọn hoặc chụp nhiều ảnh chứng từ C/O (JPG, PNG, WEBP)",
            type=["jpg", "jpeg", "png", "webp"],
            accept_multiple_files=True,
            key=f"scan_img_uploader_{st.session_state['scan_reset_key']}"
        )

        if uploaded_scan_imgs:
            c_act1, c_act2, c_act3 = st.columns([1.2, 1.2, 2.6])
            if c_act1.button("🔄 Xoay tất cả +90°", use_container_width=True):
                for idx in range(len(uploaded_scan_imgs)):
                    k = f"rot_{idx}_{uploaded_scan_imgs[idx].name}"
                    st.session_state["scan_rotations"][k] = (st.session_state["scan_rotations"].get(k, 0) + 90) % 360
                st.rerun()

            if c_act2.button("🗑️ Xóa chọn lại ảnh", use_container_width=True):
                st.session_state["scan_rotations"] = {}
                st.session_state["scan_pdf_ready_bytes"] = None
                st.session_state["show_scan_pdf_preview"] = False
                st.session_state["scan_reset_key"] += 1
                st.rerun()

            st.markdown(f"**📑 Danh sách {len(uploaded_scan_imgs)} trang ảnh đã nạp (bấm xoay từng trang nếu cần):**")
            cols_per_row = 4
            for row_start in range(0, len(uploaded_scan_imgs), cols_per_row):
                row_files = uploaded_scan_imgs[row_start:row_start + cols_per_row]
                grid_cols = st.columns(cols_per_row)
                for offset, img_f in enumerate(row_files):
                    idx = row_start + offset
                    rot_key = f"rot_{idx}_{img_f.name}"
                    cur_rot = st.session_state["scan_rotations"].get(rot_key, 0)
                    with grid_cols[offset]:
                        with st.container(border=True):
                            st.caption(f"Trang {idx + 1} • Xoay: {cur_rot}°")
                            img_f.seek(0)
                            thumb = Image.open(img_f).convert("RGB")
                            if cur_rot != 0:
                                thumb = thumb.rotate(-cur_rot, expand=True)
                            thumb.thumbnail((420, 560))
                            st.image(thumb, use_container_width=True)
                            b1, b2 = st.columns(2)
                            if b1.button("↺ -90°", key=f"rot_l_{idx}_{st.session_state['scan_reset_key']}", use_container_width=True):
                                st.session_state["scan_rotations"][rot_key] = (cur_rot - 90) % 360
                                st.rerun()
                            if b2.button("↻ +90°", key=f"rot_r_{idx}_{st.session_state['scan_reset_key']}", use_container_width=True):
                                st.session_state["scan_rotations"][rot_key] = (cur_rot + 90) % 360
                                st.rerun()

            if st.button("🚀 TẠO FILE PDF SCAN & LỌC MÃ C/O", type="primary", use_container_width=True):
                with st.spinner("⏳ Đang quét viền A4, khử bóng đổ, đóng gói PDF & trích xuất mã C/O..."):
                    try:
                        pdf = FPDF(unit="mm")
                        pdf.set_auto_page_break(auto=False)
                        temp_dir = tempfile.gettempdir()
                        processed_pil_pages = []

                        for idx, img_f in enumerate(uploaded_scan_imgs):
                            img_f.seek(0)
                            pil_raw = Image.open(img_f)
                            rot_key = f"rot_{idx}_{img_f.name}"
                            cur_rot = st.session_state["scan_rotations"].get(rot_key, 0)

                            scanned_img = xu_ly_anh_scan_a4(
                                pil_raw,
                                rotation_deg=cur_rot,
                                filter_mode=filter_mode,
                                crop_mode=crop_mode,
                                max_side=max_side
                            )
                            processed_pil_pages.append(scanned_img)

                            w_px, h_px = scanned_img.size
                            if page_size_mode == "A4 Dọc":
                                orient = "P"
                            elif page_size_mode == "A4 Ngang":
                                orient = "L"
                            else:
                                orient = "L" if w_px > h_px else "P"

                            pdf.add_page(orientation=orient, format="A4")
                            page_w = 297.0 if orient == "L" else 210.0
                            page_h = 210.0 if orient == "L" else 297.0
                            avail_w = max(10.0, page_w - float(margin_mm) * 2.0)
                            avail_h = max(10.0, page_h - float(margin_mm) * 2.0)

                            scale = min(avail_w / float(w_px), avail_h / float(h_px))
                            draw_w = float(w_px) * scale
                            draw_h = float(h_px) * scale
                            off_x = float(margin_mm) + (avail_w - draw_w) / 2.0
                            off_y = float(margin_mm) + (avail_h - draw_h) / 2.0

                            tmp_jpg = os.path.join(temp_dir, f"scan_co_page_{idx}_{int(time.time())}.jpg")
                            scanned_img.save(tmp_jpg, format="JPEG", quality=jpeg_quality, optimize=True)
                            pdf.image(tmp_jpg, x=off_x, y=off_y, w=draw_w, h=draw_h)
                            try:
                                if os.path.exists(tmp_jpg):
                                    os.remove(tmp_jpg)
                            except Exception:
                                pass

                        clean_name = (raw_pdf_name or default_pdf_name).strip()
                        if not clean_name.lower().endswith(".pdf"):
                            clean_name = f"{clean_name}.pdf"

                        pdf_bytes = bytes(pdf.output())
                        st.session_state["scan_pdf_ready_bytes"] = pdf_bytes
                        st.session_state["scan_pdf_ready_name"] = clean_name
                        st.session_state["show_scan_pdf_preview"] = False

                        if auto_extract_co:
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

                            pattern = r'([A-Z0-9.\-\s]{0,20})(\d{2})\s*[-/|17lI\.]\s*(\d{2})\s*[-/|17lI\.]\s*([0-9A-Z\s]{5,15})'
                            extracted_list = []

                            for p_img in processed_pil_pages:
                                co_number = "Không nhận diện được"
                                if gemini_model is not None:
                                    try:
                                        w_p, h_p = p_img.size
                                        crop_header = p_img.crop((int(w_p * 0.35), 0, w_p, int(h_p * 0.35)))
                                        prompt = (
                                            "Hãy tìm và trích xuất duy nhất dòng chứa mã số C/O (Certificate of Origin) trong hình ảnh. "
                                            "Mã này thường có chứa số tham chiếu, mã quốc gia hoặc ngày tháng (ví dụ: VN-... hoặc VN.IN...). "
                                            "Chỉ trả về chuỗi mã số đó, tuyệt đối không trích xuất văn bản khác và không giải thích thêm."
                                        )
                                        resp = gemini_model.generate_content([prompt, crop_header])
                                        text_ai = (resp.text or "").upper()
                                        match = re.search(pattern, text_ai)
                                        if match:
                                            prefix_raw, dd, mm, raw_suffix = match.group(1), match.group(2), match.group(3), match.group(4)
                                            num_clean = re.sub(r'\s+', '', raw_suffix).replace('O', '0')
                                            m_strict = re.match(r'^(\d{5,8})([A-Z]?)', num_clean)
                                            if m_strict:
                                                digits = m_strict.group(1)
                                                letter = m_strict.group(2)
                                                if len(digits) >= 7 and digits[6] == '8':
                                                    digits, letter = digits[:6], 'B'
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
                                    except Exception as ocr_err:
                                        print(f"Lỗi OCR ảnh scan: {ocr_err}")

                                extracted_list.append({
                                    "STT": len(extracted_list) + 1,
                                    "SỐ C/O BẢN GỐC": co_number,
                                    "KÝ NHẬN": "",
                                    "NGÀY NHẬN": ""
                                })

                            if extracted_list:
                                st.session_state["scan_extracted_co_df"] = pd.DataFrame(extracted_list)

                        st.rerun()
                    except Exception as scan_err:
                        st.error(f"❌ Lỗi xử lý ảnh scan sang PDF: {scan_err}")

        if st.session_state.get("scan_pdf_ready_bytes"):
            ready_name = st.session_state.get("scan_pdf_ready_name", "CO_Scan.pdf")
            st.success(f"✅ File PDF Scan đã sẵn sàng: **{ready_name}**")

            col_dl_scan, col_prev_scan = st.columns([2, 1])
            with col_dl_scan:
                st.download_button(
                    label="📥 TẢI FILE PDF SCAN VỀ ĐIỆN THOẠI / MÁY (.PDF)",
                    data=st.session_state["scan_pdf_ready_bytes"],
                    file_name=ready_name,
                    mime="application/octet-stream",
                    type="primary",
                    use_container_width=True,
                    key="btn_download_scan_pdf_octet"
                )
            with col_prev_scan:
                is_prev_scan = st.session_state.get("show_scan_pdf_preview", False)
                lbl_prev_scan = "❌ ĐÓNG XEM TRƯỚC" if is_prev_scan else "👁️ XEM TRƯỚC PDF"
                if st.button(lbl_prev_scan, use_container_width=True, key="btn_toggle_preview_scan_pdf"):
                    st.session_state["show_scan_pdf_preview"] = not is_prev_scan
                    st.rerun()

            if st.session_state.get("show_scan_pdf_preview", False):
                with st.container(border=True):
                    st.markdown(f"**📄 Xem trước file scan: {ready_name}**")
                    try:
                        with pdfplumber.open(io.BytesIO(st.session_state["scan_pdf_ready_bytes"])) as pdf_prev_s:
                            total_p = len(pdf_prev_s.pages)
                            for p_i, p_pg in enumerate(pdf_prev_s.pages, start=1):
                                st.caption(f"Trang {p_i}/{total_p}")
                                st.image(p_pg.to_image(resolution=140).original, use_container_width=True)
                    except Exception as e_prev:
                        st.warning(f"Không thể hiển thị xem trước: {e_prev}")

        if isinstance(st.session_state.get("scan_extracted_co_df"), pd.DataFrame) and not st.session_state["scan_extracted_co_df"].empty:
            st.divider()
            st.markdown("##### 📋 Danh sách Mã C/O trích xuất từ ảnh Scan")
            edited_scan_df = st.data_editor(
                st.session_state["scan_extracted_co_df"],
                use_container_width=True,
                num_rows="dynamic",
                disabled=["STT"],
                key="scan_co_data_editor"
            )
            clean_scan_df = edited_scan_df[
                edited_scan_df["SỐ C/O BẢN GỐC"].notna()
                & (edited_scan_df["SỐ C/O BẢN GỐC"].astype(str).str.strip() != "")
            ].reset_index(drop=True)
            clean_scan_df["STT"] = range(1, len(clean_scan_df) + 1)

            c_ex1, c_ex2 = st.columns(2)
            excel_scan_buf = io.BytesIO()
            with pd.ExcelWriter(excel_scan_buf, engine="xlsxwriter") as writer:
                clean_scan_df.to_excel(writer, sheet_name="Ma_CO_Scan", index=False)
                ws = writer.sheets["Ma_CO_Scan"]
                ws.set_column("A:A", 10)
                ws.set_column("B:B", 34)
                ws.set_column("C:C", 18)
                ws.set_column("D:D", 18)

            with c_ex1:
                st.download_button(
                    label="📊 Tải Danh Sách Mã C/O (.XLSX)",
                    data=excel_scan_buf.getvalue(),
                    file_name=f"Danh_Sach_Ma_CO_Scan_{datetime.date.today().strftime('%Y-%m-%d')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True
                )
            with c_ex2:
                if st.button("➡️ Chuyển Sang Tab Ký Nhận Đại Lý", use_container_width=True):
                    st.session_state["ocr_data"] = clean_scan_df.to_dict("records")
                    st.session_state["signed_pdf_bytes"] = None
                    st.toast("✅ Đã chuyển danh sách mã C/O sang Tab 1 để ký nhận!")

    vung_scan_anh_tao_pdf()


# ==========================================
# TAB 3: CAMERA SCAN TÀI LIỆU / ẢNH -> PDF (CHỐNG NGHIÊNG, KHỬ BÓNG MỜ, GIỮ MÀU GỐC)
# ==========================================
with tab_cam_scan:
    st.markdown("#### 📷 Camera Scan Tài Liệu Hoặc Ảnh Sang PDF (Sắc Nét & Giữ Nguyên Màu)")
    st.caption("Chụp trực tiếp từ camera hoặc chọn ảnh có sẵn — khử bóng đổ hình thái học sạch vết đen, cân thẳng dòng chữ nghiêng, tăng nét chữ mờ nhưng giữ nguyên màu gốc, mộc đỏ và chữ ký.")

    @st.fragment
    def vung_camera_scan_tai_lieu():
        from PIL import Image, ImageOps
        from fpdf import FPDF
        import hashlib

        if "cam_scan_pages" not in st.session_state:
            st.session_state["cam_scan_pages"] = []
        if "cam_scan_seen_hashes" not in st.session_state:
            st.session_state["cam_scan_seen_hashes"] = set()
        if "cam_scan_widget_key" not in st.session_state:
            st.session_state["cam_scan_widget_key"] = 0

        c_cfg1, c_cfg2, c_cfg3, c_cfg4 = st.columns([1.3, 1.3, 1.1, 1.3])
        cam_crop_label = c_cfg1.selectbox(
            "Khung cắt tài liệu:",
            [
                "Giữ nguyên toàn bộ khung ảnh",
                "Tự động cắt gọn viền giấy A4",
                "Cắt sát vùng nội dung chữ"
            ],
            index=0,
            key="cam_scan_crop_mode"
        )
        cam_crop_map = {
            "Giữ nguyên toàn bộ khung ảnh": "full",
            "Tự động cắt gọn viền giấy A4": "auto",
            "Cắt sát vùng nội dung chữ": "content"
        }
        cam_crop_mode = cam_crop_map[cam_crop_label]

        cam_sharp_level = c_cfg2.selectbox(
            "Mức khử mờ & làm đậm nét chữ:",
            ["Cao (Khử nhòe mạnh)", "Vừa (Tiêu chuẩn)", "Nhẹ (Tự nhiên)"],
            index=0,
            key="cam_scan_sharp_level"
        )

        cam_page_orient = c_cfg3.selectbox(
            "Khổ trang PDF:",
            ["A4 Tự động", "A4 Dọc", "A4 Ngang"],
            index=0,
            key="cam_scan_orient"
        )

        default_cam_pdf = f"Camera_Scan_{datetime.date.today().strftime('%Y-%m-%d')}"
        cam_pdf_name = c_cfg4.text_input("Tên file PDF:", value=default_cam_pdf, key="cam_scan_filename")

        c_sub1, c_sub2, c_sub3, c_sub4 = st.columns([1.3, 1.2, 1.1, 1.4])
        cam_auto_deskew = c_sub1.checkbox("Tự động chống nghiêng dòng chữ", value=True, key="cam_scan_deskew")
        cam_fine_angle = c_sub2.number_input(
            "Tinh chỉnh góc (°):",
            min_value=-15.0,
            max_value=15.0,
            value=0.0,
            step=0.5,
            help="Xoay thêm góc nhỏ (âm = ngược chiều kim đồng hồ, dương = cùng chiều kim đồng hồ)",
            key="cam_scan_fine_angle"
        )
        cam_margin_mm = c_sub3.selectbox(
            "Canh lề PDF:",
            [0, 5, 10],
            format_func=lambda x: "Tràn lề (0 mm)" if x == 0 else f"Lề {x} mm",
            index=0,
            key="cam_scan_margin"
        )
        cam_quality = c_sub4.selectbox(
            "Chất lượng xuất PDF:",
            ["Siêu nét 300 DPI (Khuyên dùng)", "Tiêu chuẩn (Cân bằng dung lượng)"],
            index=0,
            key="cam_scan_quality"
        )

        max_side_cam = 2500 if "300 DPI" in cam_quality else 1850
        jpeg_q_cam = 92 if "300 DPI" in cam_quality else 84

        col_src1, col_src2 = st.columns(2)
        with col_src1:
            cam_photo = st.camera_input(
                "📸 Chụp trực tiếp tài liệu (Bấm chụp từng trang)",
                key=f"cam_input_live_{st.session_state['cam_scan_widget_key']}"
            )
            if cam_photo is not None:
                raw_bytes = cam_photo.getvalue()
                img_hash = hashlib.md5(raw_bytes).hexdigest()
                if img_hash not in st.session_state["cam_scan_seen_hashes"]:
                    st.session_state["cam_scan_seen_hashes"].add(img_hash)
                    st.session_state["cam_scan_pages"].append({
                        "name": f"Camera_Trang_{len(st.session_state['cam_scan_pages']) + 1}.jpg",
                        "bytes": raw_bytes,
                        "rot": 0
                    })
                    st.toast(f"✅ Đã thêm trang {len(st.session_state['cam_scan_pages'])} từ camera!")

        with col_src2:
            uploaded_cam_files = st.file_uploader(
                "🖼️ Hoặc chọn/chụp ảnh HD từ thiết bị (JPG, PNG, WEBP)",
                type=["jpg", "jpeg", "png", "webp"],
                accept_multiple_files=True,
                help="Trên điện thoại, bấm vào đây và chọn 'Chụp ảnh' sẽ lấy được ảnh gốc độ phân giải cao nhất của camera.",
                key=f"cam_upload_files_{st.session_state['cam_scan_widget_key']}"
            )
            if uploaded_cam_files:
                added_cnt = 0
                for uf in uploaded_cam_files:
                    ub = uf.getvalue()
                    uh = hashlib.md5(ub).hexdigest()
                    if uh not in st.session_state["cam_scan_seen_hashes"]:
                        st.session_state["cam_scan_seen_hashes"].add(uh)
                        st.session_state["cam_scan_pages"].append({
                            "name": uf.name,
                            "bytes": ub,
                            "rot": 0
                        })
                        added_cnt += 1
                if added_cnt > 0:
                    st.toast(f"✅ Đã nạp thêm {added_cnt} ảnh tài liệu!")

        pages = st.session_state["cam_scan_pages"]
        if pages:
            st.divider()
            c_bar1, c_bar2, c_bar3 = st.columns([1.3, 1.3, 2.4])
            if c_bar1.button("🔄 Xoay tất cả +90°", use_container_width=True, key="cam_rot_all"):
                for p in pages:
                    p["rot"] = (p["rot"] + 90) % 360
                st.rerun()

            if c_bar2.button("🗑️ Xóa tất cả trang", use_container_width=True, key="cam_clear_all"):
                st.session_state["cam_scan_pages"] = []
                st.session_state["cam_scan_seen_hashes"] = set()
                st.session_state["cam_pdf_bytes"] = None
                st.session_state["cam_preview_pairs"] = []
                st.session_state["cam_scan_widget_key"] += 1
                st.rerun()

            c_bar3.markdown(f"**📑 Đã có {len(pages)} trang sẵn sàng xuất PDF:**")

            cols_grid = 4
            page_to_delete = None
            for row_start in range(0, len(pages), cols_grid):
                row_items = pages[row_start:row_start + cols_grid]
                g_cols = st.columns(cols_grid)
                for offset, item in enumerate(row_items):
                    p_idx = row_start + offset
                    with g_cols[offset]:
                        with st.container(border=True):
                            st.caption(f"Trang {p_idx + 1} • Góc xoay: {item['rot']}°")
                            thumb = ImageOps.exif_transpose(Image.open(io.BytesIO(item["bytes"]))).convert("RGB")
                            if item["rot"] != 0:
                                thumb = thumb.rotate(-item["rot"], expand=True)
                            thumb.thumbnail((420, 560))
                            st.image(thumb, use_container_width=True)

                            b_l, b_r, b_del = st.columns(3)
                            if b_l.button("↺", help="Xoay trái 90°", key=f"cam_rl_{p_idx}", use_container_width=True):
                                item["rot"] = (item["rot"] - 90) % 360
                                st.rerun()
                            if b_r.button("↻", help="Xoay phải 90°", key=f"cam_rr_{p_idx}", use_container_width=True):
                                item["rot"] = (item["rot"] + 90) % 360
                                st.rerun()
                            if b_del.button("🗑️", help="Xóa trang này", key=f"cam_del_{p_idx}", use_container_width=True):
                                page_to_delete = p_idx

            if page_to_delete is not None:
                removed = st.session_state["cam_scan_pages"].pop(page_to_delete)
                rem_hash = hashlib.md5(removed["bytes"]).hexdigest()
                st.session_state["cam_scan_seen_hashes"].discard(rem_hash)
                st.rerun()

            if st.button("✨ XỬ LÝ CHỐNG NGHIÊNG, KHỬ BÓNG MỜ & XUẤT FILE PDF", type="primary", use_container_width=True):
                with st.spinner("⏳ Đang khử bóng hình thái học, cân thẳng dòng chữ, tăng nét & tạo PDF..."):
                    try:
                        pdf = FPDF(unit="mm")
                        pdf.set_auto_page_break(auto=False)
                        temp_dir = tempfile.gettempdir()
                        preview_pairs = []

                        for idx, item in enumerate(pages):
                            pil_src = ImageOps.exif_transpose(Image.open(io.BytesIO(item["bytes"]))).convert("RGB")
                            clean_page, skew_fixed = _xu_ly_camera_scan_chat_luong_cao(
                                pil_src,
                                rotation_deg=item["rot"],
                                fine_angle_deg=cam_fine_angle,
                                auto_deskew=cam_auto_deskew,
                                crop_mode=cam_crop_mode,
                                sharpness_level=cam_sharp_level,
                                max_side=max_side_cam
                            )
                            preview_pairs.append({
                                "orig": pil_src,
                                "clean": clean_page,
                                "skew": skew_fixed
                            })

                            w_px, h_px = clean_page.size
                            if cam_page_orient == "A4 Dọc":
                                orient = "P"
                            elif cam_page_orient == "A4 Ngang":
                                orient = "L"
                            else:
                                orient = "L" if w_px > h_px else "P"

                            pdf.add_page(orientation=orient, format="A4")
                            page_w = 297.0 if orient == "L" else 210.0
                            page_h = 210.0 if orient == "L" else 297.0
                            avail_w = max(10.0, page_w - float(cam_margin_mm) * 2.0)
                            avail_h = max(10.0, page_h - float(cam_margin_mm) * 2.0)

                            scale = min(avail_w / float(w_px), avail_h / float(h_px))
                            draw_w = float(w_px) * scale
                            draw_h = float(h_px) * scale
                            off_x = float(cam_margin_mm) + (avail_w - draw_w) / 2.0
                            off_y = float(cam_margin_mm) + (avail_h - draw_h) / 2.0

                            tmp_path = os.path.join(temp_dir, f"cam_scan_out_{idx}_{int(time.time())}.jpg")
                            clean_page.save(tmp_path, format="JPEG", quality=jpeg_q_cam, optimize=True)
                            pdf.image(tmp_path, x=off_x, y=off_y, w=draw_w, h=draw_h)
                            try:
                                if os.path.exists(tmp_path):
                                    os.remove(tmp_path)
                            except Exception:
                                pass

                        out_name = (cam_pdf_name or default_cam_pdf).strip()
                        if not out_name.lower().endswith(".pdf"):
                            out_name = f"{out_name}.pdf"

                        st.session_state["cam_pdf_bytes"] = bytes(pdf.output())
                        st.session_state["cam_pdf_out_name"] = out_name
                        st.session_state["cam_preview_pairs"] = preview_pairs
                        st.rerun()
                    except Exception as err_cam:
                        st.error(f"❌ Lỗi khi xử lý Camera Scan: {err_cam}")

        if st.session_state.get("cam_pdf_bytes"):
            final_pdf_name = st.session_state.get("cam_pdf_out_name", "Camera_Scan.pdf")
            st.success(f"✅ Đã tạo xong file PDF sắc nét & giữ nguyên màu: **{final_pdf_name}**")

            st.download_button(
                label="📥 TẢI FILE PDF VỀ MÁY / ĐIỆN THOẠI (.PDF)",
                data=st.session_state["cam_pdf_bytes"],
                file_name=final_pdf_name,
                mime="application/octet-stream",
                type="primary",
                use_container_width=True,
                key="btn_download_cam_pdf_octet"
            )

            if st.session_state.get("cam_preview_pairs"):
                with st.expander("👁️ So sánh kết quả: Ảnh Gốc vs Sau Khi Khử Bóng Mờ & Chống Nghiêng", expanded=True):
                    pairs = st.session_state["cam_preview_pairs"]
                    for i_p, pair in enumerate(pairs, start=1):
                        skew_note = f" • Tự động cân thẳng góc nghiêng: {pair['skew']}°" if abs(pair["skew"]) > 0 else ""
                        st.markdown(f"**Trang {i_p}/{len(pairs)}{skew_note}**")
                        c_before, c_after = st.columns(2)
                        with c_before:
                            st.caption("Ảnh gốc ban đầu")
                            st.image(pair["orig"], use_container_width=True)
                        with c_after:
                            st.caption("Sau xử lý (Sạch bóng, thẳng hàng, nét chữ rõ)")
                            st.image(pair["clean"], use_container_width=True)

    vung_camera_scan_tai_lieu()