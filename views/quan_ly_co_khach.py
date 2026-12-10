import streamlit as st
import pandas as pd
import datetime, time, re, math, base64, hashlib
import tempfile, os, io,json
import urllib.request
import unicodedata

from db_config import Database
from utils_core import parse_money_input, tao_tieu_de_kem_nut_refresh
from co_manager import save_co_transaction, delete_co_transaction, get_don_gia_co_theo_khach_hang
from dotenv import load_dotenv

# Vẫn load file .env cho môi trường Local
load_dotenv(override=False)


# --- COMPONENT NÚT CHỤP CAMERA GỐC ĐIỆN THOẠI (MỞ THẲNG CAMERA SAU & TRẢ ẢNH VỀ PYTHON) ---
_NATIVE_CAM_COMPONENT = None


def _get_native_camera_component():
    global _NATIVE_CAM_COMPONENT
    if _NATIVE_CAM_COMPONENT is not None:
        return _NATIVE_CAM_COMPONENT

    import streamlit.components.v1 as components

    comp_dir = os.path.join(tempfile.gettempdir(), "baotin_native_cam_btn_v2")
    os.makedirs(comp_dir, exist_ok=True)
    index_path = os.path.join(comp_dir, "index.html")

    html_code = """<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: transparent;
    padding: 2px 0;
  }
  .cam-btn {
    width: 100%;
    height: 52px;
    border: none;
    border-radius: 10px;
    background: linear-gradient(135deg, #0b5394 0%, #1976d2 100%);
    color: #ffffff;
    font-size: 16px;
    font-weight: 700;
    letter-spacing: 0.2px;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    box-shadow: 0 3px 10px rgba(11, 83, 148, 0.28);
    transition: transform 0.08s ease, opacity 0.15s ease;
    -webkit-tap-highlight-color: transparent;
  }
  .cam-btn:active {
    transform: scale(0.985);
    opacity: 0.92;
  }
  .cam-btn:disabled {
    background: #5c7fa3;
    cursor: wait;
  }
  /* Không dùng display:none để iOS Safari luôn cho phép kích hoạt camera từ nút bấm */
  #nativeCamInput {
    position: fixed;
    left: -9999px;
    top: -9999px;
    width: 1px;
    height: 1px;
    opacity: 0;
  }
</style>
</head>
<body>
  <button id="btnTriggerCam" type="button" class="cam-btn">
    📸 CHỤP BẰNG CAMERA ĐIỆN THOẠI (HD)
  </button>
  <input id="nativeCamInput" type="file" accept="image/*" capture="environment" />

<script>
  const btn = document.getElementById("btnTriggerCam");
  const input = document.getElementById("nativeCamInput");
  const DEFAULT_LABEL = "📸 CHỤP BẰNG CAMERA ĐIỆN THOẠI (HD)";

  function sendToStreamlit(type, payload) {
    window.parent.postMessage(
      Object.assign({ isStreamlitMessage: true, type: type }, payload || {}),
      "*"
    );
  }

  function updateHeight() {
    sendToStreamlit("streamlit:setFrameHeight", { height: 58 });
  }

  window.addEventListener("load", function () {
    sendToStreamlit("streamlit:componentReady", { apiVersion: 1 });
    updateHeight();
  });

  window.addEventListener("message", function (event) {
    if (event.data && event.data.type === "streamlit:render") {
      updateHeight();
    }
  });

  btn.addEventListener("click", function () {
    input.value = "";
    input.click();
  });

  input.addEventListener("change", function (e) {
    const file = e.target.files && e.target.files[0];
    if (!file) return;

    btn.disabled = true;
    btn.textContent = "⏳ Đang nạp ảnh vừa chụp...";

    const objUrl = URL.createObjectURL(file);
    const img = new Image();
    img.onload = function () {
      try {
        const maxSide = 2500;
        let w = img.naturalWidth || img.width;
        let h = img.naturalHeight || img.height;
        const longest = Math.max(w, h);
        if (longest > maxSide) {
          const scale = maxSide / longest;
          w = Math.round(w * scale);
          h = Math.round(h * scale);
        }

        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);

        const dataUrl = canvas.toDataURL("image/jpeg", 0.94);
        const captureId = Date.now() + "_" + Math.random().toString(36).slice(2, 8);

        sendToStreamlit("streamlit:setComponentValue", {
          value: {
            capture_id: captureId,
            name: file.name || ("Camera_" + Date.now() + ".jpg"),
            data_url: dataUrl
          }
        });
      } catch (err) {
        alert("Lỗi đọc ảnh từ camera: " + err);
      } finally {
        URL.revokeObjectURL(objUrl);
        setTimeout(function () {
          btn.disabled = false;
          btn.textContent = DEFAULT_LABEL;
        }, 500);
      }
    };
    img.onerror = function () {
      URL.revokeObjectURL(objUrl);
      btn.disabled = false;
      btn.textContent = DEFAULT_LABEL;
    };
    img.src = objUrl;
  });
</script>
</body>
</html>
"""
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(html_code)

    _NATIVE_CAM_COMPONENT = components.declare_component("baotin_native_cam_btn_v2", path=comp_dir)
    return _NATIVE_CAM_COMPONENT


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
# --- GIẢI THUẬT SCAN ẢNH CHỨNG TỪ C/O SANG PDF A4 (TAB 2) ---
def _fit_line_ransac_py(points, is_horizontal=True):
    """Ước lượng đường biên giấy bằng RANSAC + bình phương tối thiểu."""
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
    """Nhận diện 4 góc tờ giấy A4 hoặc vùng chữ cho Tab 2."""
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

    w_top = math.hypot(tr[0] - tl[0], tr[1] - tl[1])
    w_bot = math.hypot(br[0] - bl[0], br[1] - bl[1])
    h_left = math.hypot(bl[0] - tl[0], bl[1] - tl[1])
    h_right = math.hypot(br[0] - tr[0], br[1] - tr[1])
    if min(w_top, w_bot, h_left, h_right) < 0.35:
        return full_quad

    return (tuple(tl), tuple(tr), tuple(br), tuple(bl))


def xu_ly_anh_scan_a4(pil_img, rotation_deg=0, filter_mode="magic", crop_mode="auto", max_side=2400):
    """Nắn phẳng 4 góc A4 và khử bóng đổ nền giấy cho Tab 2."""
    import numpy as np
    from PIL import Image, ImageOps, ImageFilter

    img = ImageOps.exif_transpose(pil_img).convert("RGB")
    orig_w, orig_h = img.size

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
# --- GIẢI THUẬT CAMERA SCAN -> PDF (BẢO TOÀN NÉT CHỮ MẢNH + MỘC ĐỎ + CHỮ KÝ) ---
def _is_valid_document_quad_index(tl, tr, br, bl):
    """Kiểm tra tính hợp lệ của 4 đỉnh giấy."""
    if not (tl and tr and br and bl):
        return False
    top_w = math.hypot(tr[0] - tl[0], tr[1] - tl[1])
    bot_w = math.hypot(br[0] - bl[0], br[1] - bl[1])
    left_h = math.hypot(bl[0] - tl[0], bl[1] - tl[1])
    right_h = math.hypot(br[0] - tr[0], br[1] - tr[1])

    if min(top_w, bot_w, left_h, right_h) < 35.0:
        return False

    w_ratio = min(top_w, bot_w) / max(top_w, bot_w)
    h_ratio = min(left_h, right_h) / max(left_h, right_h)
    if w_ratio < 0.75 or h_ratio < 0.75:
        return False

    pts = [tl, tr, br, bl]
    sign = 0
    for i in range(4):
        prev_pt = pts[(i + 3) % 4]
        curr_pt = pts[i]
        next_pt = pts[(i + 1) % 4]
        v1x, v1y = prev_pt[0] - curr_pt[0], prev_pt[1] - curr_pt[1]
        v2x, v2y = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]
        cross = v1x * v2y - v1y * v2x
        if abs(cross) < 1e-3:
            return False
        cur_sign = 1 if cross > 0 else -1
        if sign == 0:
            sign = cur_sign
        elif sign != cur_sign:
            return False

        mag = math.hypot(v1x, v1y) * math.hypot(v2x, v2y)
        cos_ang = (v1x * v2x + v1y * v2y) / max(1e-5, mag)
        deg = math.degrees(math.acos(max(-1.0, min(1.0, cos_ang))))
        if deg < 65.0 or deg > 115.0:
            return False
    return True


def _phat_hien_khung_tai_lieu_camscan(pil_img, crop_mode="auto"):
    """Nhận diện 4 góc tài liệu an toàn: chỉ cắt khi có nền tối xung quanh tờ giấy."""
    import numpy as np
    from collections import deque
    from PIL import Image

    full_quad = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    if crop_mode == "full":
        return full_quad

    nat_w, nat_h = pil_img.size
    max_side = 320
    scale = min(1.0, max_side / max(1, max(nat_w, nat_h)))
    w = max(32, int(round(nat_w * scale)))
    h = max(32, int(round(nat_h * scale)))

    small = pil_img.resize((w, h), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b

    if crop_mode == "content":
        sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
        inner_mask = (lum[4:h - 4, 4:w - 4] < 170.0) | (sat[4:h - 4, 4:w - 4] > 36.0)
        ys, xs = np.where(inner_mask)
        if len(xs) > 40:
            min_x = int(xs.min()) + 4
            max_x = int(xs.max()) + 4
            min_y = int(ys.min()) + 4
            max_y = int(ys.max()) + 4
            if (max_x - min_x) > w * 0.25 and (max_y - min_y) > h * 0.25:
                pad_x = max(6, int(round(w * 0.03)))
                pad_y = max(6, int(round(h * 0.03)))
                x0 = max(0.0, (min_x - pad_x) / float(w))
                y0 = max(0.0, (min_y - pad_y) / float(h))
                x1 = min(1.0, (max_x + pad_x) / float(w))
                y1 = min(1.0, (max_y + pad_y) / float(h))
                return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        return full_quad

    top_bot = np.concatenate([lum[0, :], lum[1, :], lum[h - 2, :], lum[h - 1, :]])
    left_right = np.concatenate([lum[2:h - 2, 0], lum[2:h - 2, 1], lum[2:h - 2, w - 2], lum[2:h - 2, w - 1]])
    border_vals = np.concatenate([top_bot, left_right])
    border_avg = float(np.mean(border_vals)) if border_vals.size > 0 else 255.0

    if border_avg > 150.0:
        return full_quad

    paper_thresh = max(115.0, min(182.0, border_avg + 30.0))
    mask = (lum >= paper_thresh).astype(np.uint8)
    visited = np.zeros((h, w), dtype=np.uint8)
    best_comp = None

    for y in range(1, h - 1):
        for x in range(1, w - 1):
            if mask[y, x] != 1 or visited[y, x]:
                continue
            q = deque([(x, y)])
            visited[y, x] = 1
            count = 0
            min_x, max_x, min_y, max_y = w, 0, h, 0
            tl = tr = br = bl = None
            min_sum, max_sum = float("inf"), float("-inf")
            max_diff, min_diff = float("-inf"), float("inf")

            while q:
                cx, cy = q.popleft()
                count += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy

                s = cx + cy
                diff = cx - cy
                if s < min_sum:
                    min_sum = s
                    tl = (float(cx), float(cy))
                if s > max_sum:
                    max_sum = s
                    br = (float(cx), float(cy))
                if diff > max_diff:
                    max_diff = diff
                    tr = (float(cx), float(cy))
                if diff < min_diff:
                    min_diff = diff
                    bl = (float(cx), float(cy))

                if cx > 0 and mask[cy, cx - 1] == 1 and not visited[cy, cx - 1]:
                    visited[cy, cx - 1] = 1
                    q.append((cx - 1, cy))
                if cx + 1 < w and mask[cy, cx + 1] == 1 and not visited[cy, cx + 1]:
                    visited[cy, cx + 1] = 1
                    q.append((cx + 1, cy))
                if cy > 0 and mask[cy - 1, cx] == 1 and not visited[cy - 1, cx]:
                    visited[cy - 1, cx] = 1
                    q.append((cx, cy - 1))
                if cy + 1 < h and mask[cy + 1, cx] == 1 and not visited[cy + 1, cx]:
                    visited[cy + 1, cx] = 1
                    q.append((cx, cy + 1))

            if best_comp is None or count > best_comp["count"]:
                best_comp = {
                    "count": count,
                    "min_x": min_x, "max_x": max_x,
                    "min_y": min_y, "max_y": max_y,
                    "tl": tl, "tr": tr, "br": br, "bl": bl
                }

    if best_comp is not None:
        area_ratio = best_comp["count"] / float(w * h)
        span_w = (best_comp["max_x"] - best_comp["min_x"]) / float(w)
        span_h = (best_comp["max_y"] - best_comp["min_y"]) / float(h)
        if 0.42 <= area_ratio <= 0.96 and span_w >= 0.55 and span_h >= 0.55:
            if _is_valid_document_quad_index(best_comp["tl"], best_comp["tr"], best_comp["br"], best_comp["bl"]):
                return (
                    (best_comp["tl"][0] / w, best_comp["tl"][1] / h),
                    (best_comp["tr"][0] / w, best_comp["tr"][1] / h),
                    (best_comp["br"][0] / w, best_comp["br"][1] / h),
                    (best_comp["bl"][0] / w, best_comp["bl"][1] / h),
                )
            pad_x = max(3, int(round(w * 0.015)))
            pad_y = max(3, int(round(h * 0.015)))
            x0 = max(0.0, (best_comp["min_x"] - pad_x) / float(w))
            y0 = max(0.0, (best_comp["min_y"] - pad_y) / float(h))
            x1 = min(1.0, (best_comp["max_x"] + pad_x) / float(w))
            y1 = min(1.0, (best_comp["max_y"] + pad_y) / float(h))
            return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))

    return full_quad


def _bien_doi_tu_giac_song_tuyen(src_arr, quad, max_side=2500):
    """Nắn phẳng tứ giác 4 góc sang hình chữ nhật ở độ phân giải gốc."""
    import numpy as np

    nat_h, nat_w, _ = src_arr.shape
    p_tl = (quad[0][0] * nat_w, quad[0][1] * nat_h)
    p_tr = (quad[1][0] * nat_w, quad[1][1] * nat_h)
    p_br = (quad[2][0] * nat_w, quad[2][1] * nat_h)
    p_bl = (quad[3][0] * nat_w, quad[3][1] * nat_h)

    top_w = math.hypot(p_tr[0] - p_tl[0], p_tr[1] - p_tl[1])
    bot_w = math.hypot(p_br[0] - p_bl[0], p_br[1] - p_bl[1])
    left_h = math.hypot(p_bl[0] - p_tl[0], p_bl[1] - p_tl[1])
    right_h = math.hypot(p_br[0] - p_tr[0], p_br[1] - p_tr[1])

    out_w = max(24, int(round((top_w + bot_w) * 0.5)))
    out_h = max(24, int(round((left_h + right_h) * 0.5)))
    longest = max(1, max(out_w, out_h))
    scale = min(1.0, float(max_side) / float(longest))

    target_w = max(24, int(round(out_w * scale)))
    target_h = max(24, int(round(out_h * scale)))

    u = np.linspace(0.0, 1.0, target_w, dtype=np.float32)[None, :]
    v = np.linspace(0.0, 1.0, target_h, dtype=np.float32)[:, None]

    lx = p_tl[0] + (p_bl[0] - p_tl[0]) * v
    ly = p_tl[1] + (p_bl[1] - p_tl[1]) * v
    rx = p_tr[0] + (p_br[0] - p_tr[0]) * v
    ry = p_tr[1] + (p_br[1] - p_tr[1]) * v

    sx = lx + (rx - lx) * u
    sy = ly + (ry - ly) * u

    x0 = np.clip(np.floor(sx).astype(np.int32), 0, max(0, nat_w - 2))
    y0 = np.clip(np.floor(sy).astype(np.int32), 0, max(0, nat_h - 2))
    x1 = np.minimum(nat_w - 1, x0 + 1)
    y1 = np.minimum(nat_h - 1, y0 + 1)

    fx = (sx - x0)[:, :, None]
    fy = (sy - y0)[:, :, None]

    w00 = (1.0 - fx) * (1.0 - fy)
    w10 = fx * (1.0 - fy)
    w01 = (1.0 - fx) * fy
    w11 = fx * fy

    out = (
        src_arr[y0, x0] * w00
        + src_arr[y0, x1] * w10
        + src_arr[y1, x0] * w01
        + src_arr[y1, x1] * w11
    )
    return np.clip(np.rint(out), 0.0, 255.0).astype(np.float32)


def _khu_nen_mat_ban_ngoai_giay(arr):
    """Chỉ khử màu mặt bàn thực sự (bàn đỏ, bàn gỗ, nền tối) ở viền ngoài tờ giấy; tuyệt đối không loang vào bóng đổ trên giấy."""
    import numpy as np
    from collections import deque
    from PIL import Image

    h, w, _ = arr.shape
    if h < 20 or w < 20:
        return arr

    step = max(1, max(h, w) // 240)
    small = arr[::step, ::step]
    sh, sw, _ = small.shape
    if sh < 12 or sw < 12:
        return arr

    r, g, b = small[:, :, 0], small[:, :, 1], small[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)

    # Chỉ coi là mặt bàn khi có màu đậm rõ rệt (sat > 44, vd bàn đỏ/gỗ) hoặc tối hẳn (lum < 110)
    # Bóng đổ trên giấy trắng có sat thấp (< 35) và lum > 115 nên không bao giờ bị nhầm
    is_colored_or_dark = (sat > 44.0) | (lum < 110.0)

    pad_sat = np.pad(sat, 1, mode="edge")
    pad_lum = np.pad(lum, 1, mode="edge")
    min_sat_nb = pad_sat[1:1 + sh, 1:1 + sw].copy()
    max_lum_nb = pad_lum[1:1 + sh, 1:1 + sw].copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            min_sat_nb = np.minimum(min_sat_nb, pad_sat[1 + dy:1 + dy + sh, 1 + dx:1 + dx + sw])
            max_lum_nb = np.maximum(max_lum_nb, pad_lum[1 + dy:1 + dy + sh, 1 + dx:1 + dx + sw])

    is_solid_table = is_colored_or_dark & ((min_sat_nb > 34.0) | (max_lum_nb < 118.0))

    # Chỉ cho phép loang từ 4 cạnh vào tối đa 25% chiều rộng/cao để bảo vệ tuyệt đối phần nội dung bên trong tờ giấy
    max_dy = int(sh * 0.25)
    max_dx = int(sw * 0.25)
    visited = np.zeros((sh, sw), dtype=np.uint8)
    q = deque()

    for x in range(sw):
        if is_solid_table[0, x]:
            visited[0, x] = 1
            q.append((0, x))
        if is_solid_table[sh - 1, x] and not visited[sh - 1, x]:
            visited[sh - 1, x] = 1
            q.append((sh - 1, x))
    for y in range(sh):
        if is_solid_table[y, 0] and not visited[y, 0]:
            visited[y, 0] = 1
            q.append((y, 0))
        if is_solid_table[y, sw - 1] and not visited[y, sw - 1]:
            visited[y, sw - 1] = 1
            q.append((y, sw - 1))

    if not q:
        return arr

    while q:
        y, x = q.popleft()
        y_min = max(0, y - 1)
        y_max = min(sh - 1, y + 1)
        x_min = max(0, x - 1)
        x_max = min(sw - 1, x + 1)
        for ny in range(y_min, y_max + 1):
            for nx in range(x_min, x_max + 1):
                if visited[ny, nx]:
                    continue
                if ny > max_dy and ny < (sh - 1 - max_dy) and nx > max_dx and nx < (sw - 1 - max_dx):
                    continue
                if is_solid_table[ny, nx]:
                    visited[ny, nx] = 1
                    q.append((ny, nx))

    dilated = visited.copy()
    p = np.pad(dilated, 1, mode="edge")
    dilated = np.maximum.reduce([
        p[1:1 + sh, 1:1 + sw],
        p[0:sh, 1:1 + sw],
        p[2:2 + sh, 1:1 + sw],
        p[1:1 + sh, 0:sw],
        p[1:1 + sh, 2:2 + sw],
    ])

    mask_pil = Image.fromarray((dilated * 255).astype(np.uint8), mode="L").resize(
        (w, h), Image.Resampling.BILINEAR
    )
    alpha = (np.asarray(mask_pil, dtype=np.float32) / 255.0)[:, :, None]
    return arr * (1.0 - alpha) + 255.0 * alpha


def _loc_nhieu_giu_bien(arr, strength=0.14):
    """Làm mịn hạt nhiễu nhẹ trên nền giấy sáng, giữ nguyên toàn bộ nét chữ mảnh và con dấu."""
    import numpy as np

    h, w, _ = arr.shape
    if strength <= 0.0 or w < 4 or h < 4:
        return arr

    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    is_paper_zone = (lum > 175.0) & (sat < 26.0)

    padded = np.pad(arr, ((1, 1), (1, 1), (0, 0)), mode="edge")
    sum_rgb = arr * 4.0
    w_total = np.full((h, w, 1), 4.0, dtype=np.float32)

    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            nb = padded[1 + dy: 1 + dy + h, 1 + dx: 1 + dx + w]
            diff = (
                np.abs(nb[:, :, 0] - arr[:, :, 0])
                + np.abs(nb[:, :, 1] - arr[:, :, 1])
                + np.abs(nb[:, :, 2] - arr[:, :, 2])
            )
            max_diff = np.where(is_paper_zone, 22.0, 12.0)
            eff_str = np.where(is_paper_zone, float(strength) * 1.4, float(strength))
            wt = np.where(diff < max_diff, (1.0 - diff / max_diff) * eff_str, 0.0)[:, :, None]
            sum_rgb += nb * wt
            w_total += wt

    out = np.clip(np.rint(sum_rgb / w_total), 0.0, 255.0)
    out[0, :] = arr[0, :]
    out[-1, :] = arr[-1, :]
    out[:, 0] = arr[:, 0]
    out[:, -1] = arr[:, -1]
    return out


def _khu_mo_unsharp(arr, amount=0.85):
    """Tăng độ sắc cạnh từng nét chữ mảnh và đường viền."""
    import numpy as np

    h, w, _ = arr.shape
    if amount <= 0.0 or w < 6 or h < 6:
        return arr

    pad_x = np.pad(arr, ((0, 0), (2, 2), (0, 0)), mode="edge")
    temp = (
        pad_x[:, 0:w]
        + 2.0 * pad_x[:, 1:w + 1]
        + 4.0 * pad_x[:, 2:w + 2]
        + 2.0 * pad_x[:, 3:w + 3]
        + pad_x[:, 4:w + 4]
    ) * 0.1

    pad_y = np.pad(temp, ((2, 2), (0, 0), (0, 0)), mode="edge")
    blur2 = (
        pad_y[0:h, :]
        + 2.0 * pad_y[1:h + 1, :]
        + 4.0 * pad_y[2:h + 2, :]
        + 2.0 * pad_y[3:h + 3, :]
        + pad_y[4:h + 4, :]
    ) * 0.1

    orig_in = arr[1:h - 1, 1:w - 1]
    fine_blur = (
        arr[0:h - 2, 1:w - 1]
        + arr[2:h, 1:w - 1]
        + arr[1:h - 1, 0:w - 2]
        + arr[1:h - 1, 2:w]
    ) * 0.25
    blur2_in = blur2[1:h - 1, 1:w - 1]

    detail_fine = orig_in - fine_blur
    detail_med = orig_in - blur2_in
    lum_in = 0.299 * orig_in[:, :, 0] + 0.587 * orig_in[:, :, 1] + 0.114 * orig_in[:, :, 2]
    not_pure_bg = (lum_in < 242.0)[:, :, None]

    boost = detail_fine * (float(amount) * 0.85) + detail_med * (float(amount) * 0.65)
    has_edge = (np.abs(detail_fine) > 2.0) | (np.abs(detail_med) > 2.5)

    out = arr.copy()
    out[1:h - 1, 1:w - 1] = np.where(
        has_edge & not_pure_bg,
        np.clip(np.rint(orig_in + boost), 0.0, 255.0),
        orig_in,
    )
    return out


def _tinh_luoi_nen_giay_2_ty_le(arr, gx, gy):
    """Tính bản đồ chiếu sáng mặt giấy bằng bách phân vị thứ 95 trên lưới (gy x gx)."""
    import numpy as np

    h, w, _ = arr.shape
    raw_grid = np.empty((gy, gx, 3), dtype=np.float32)

    for cy in range(gy):
        y0 = int((cy * h) // gy)
        y1 = max(y0 + 1, int(((cy + 1) * h) // gy))
        step_y = max(1, (y1 - y0) // 8)
        for cx in range(gx):
            x0 = int((cx * w) // gx)
            x1 = max(x0 + 1, int(((cx + 1) * w) // gx))
            step_x = max(1, (x1 - x0) // 8)

            patch = arr[y0:y1:step_y, x0:x1:step_x].reshape(-1, 3)
            if patch.shape[0] == 0:
                raw_grid[cy, cx] = 248.0
            else:
                p_idx = min(patch.shape[0] - 1, int(patch.shape[0] * 0.95))
                sorted_patch = np.partition(patch, p_idx, axis=0)
                raw_grid[cy, cx] = np.maximum(95.0, sorted_patch[p_idx])

    smooth_grid = np.zeros_like(raw_grid)
    w_sum = np.zeros((gy, gx, 1), dtype=np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            wt = 4.0 if (dx == 0 and dy == 0) else (2.0 if (dx == 0 or dy == 0) else 1.0)
            src_y0 = max(0, -dy)
            src_y1 = min(gy, gy - dy)
            dst_y0 = max(0, dy)
            dst_y1 = min(gy, gy + dy)

            src_x0 = max(0, -dx)
            src_x1 = min(gx, gx - dx)
            dst_x0 = max(0, dx)
            dst_x1 = min(gx, gx + dx)

            smooth_grid[dst_y0:dst_y1, dst_x0:dst_x1] += raw_grid[src_y0:src_y1, src_x0:src_x1] * wt
            w_sum[dst_y0:dst_y1, dst_x0:dst_x1] += wt

    smooth_grid /= np.maximum(1.0, w_sum)

    u = (np.arange(w, dtype=np.float32) + 0.5) / float(w)
    v = (np.arange(h, dtype=np.float32) + 0.5) / float(h)
    fx = np.clip(u * gx - 0.5, 0.0, gx - 1.001)
    fy = np.clip(v * gy - 0.5, 0.0, gy - 1.001)

    x0 = np.floor(fx).astype(np.int32)
    y0 = np.floor(fy).astype(np.int32)
    x1 = np.minimum(gx - 1, x0 + 1)
    y1 = np.minimum(gy - 1, y0 + 1)

    tx = (fx - x0)[None, :, None]
    ty = (fy - y0)[:, None, None]

    v00 = smooth_grid[y0[:, None], x0[None, :]]
    v10 = smooth_grid[y0[:, None], x1[None, :]]
    v01 = smooth_grid[y1[:, None], x0[None, :]]
    v11 = smooth_grid[y1[:, None], x1[None, :]]

    return (v00 * (1.0 - tx) + v10 * tx) * (1.0 - ty) + (v01 * (1.0 - tx) + v11 * tx) * ty


def _lam_sach_nen_va_bong_do(arr, fine_bg, coarse_bg, filter_mode="magic", denoise_level="balanced"):
    """Khử bóng đổ & vết nhèm nhưng bảo toàn 100% nét chữ mảnh, dấu chấm và mộc đỏ bằng tương phản cục bộ."""
    import numpy as np

    bg = fine_bg * 0.72 + coarse_bg * 0.28
    norm = np.minimum(255.0, (arr * 255.0) / np.maximum(95.0, bg))

    nr, ng, nb = norm[:, :, 0], norm[:, :, 1], norm[:, :, 2]
    lum = 0.299 * nr + 0.587 * ng + 0.114 * nb
    redness = nr - np.maximum(ng, nb)
    blueness = nb - np.maximum(nr, ng)
    sat = np.maximum(np.maximum(nr, ng), nb) - np.minimum(np.minimum(nr, ng), nb)

    # Tính độ sáng trung bình cục bộ 7x7 (Integral Image) để phát hiện chính xác nét chữ mảnh / dấu chấm
    pad_l = np.pad(lum, 3, mode="edge")
    ii = np.pad(pad_l, ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)
    local_mean = (ii[7:, 7:] - ii[:-7, 7:] - ii[7:, :-7] + ii[:-7, :-7]) / 49.0
    local_drop = local_mean - lum
    is_fine_stroke = local_drop > 10.5

    # Giữ ngưỡng trắng an toàn (214 - 232) để không bao giờ xóa mất chữ in nhạt
    white_cut = 214.0 if denoise_level == "strong" else (232.0 if denoise_level == "soft" else 224.0)

    if filter_mode == "bw":
        gamma_bw = 1.65 if denoise_level == "strong" else (1.35 if denoise_level == "soft" else 1.50)
        is_bg_bw = (~is_fine_stroke) & (lum >= white_cut)
        bw_norm = np.clip((lum - 36.0) / max(1.0, (white_cut - 36.0)), 0.0, 1.0)
        bw_val = np.where(is_bg_bw, 255.0, np.power(bw_norm, gamma_bw) * 255.0)
        bw_val = np.where(is_fine_stroke, np.minimum(bw_val, np.maximum(0.0, lum - local_drop * 1.45)), bw_val)
        out = np.stack([bw_val, bw_val, bw_val], axis=-1)
        return np.clip(np.rint(out), 0.0, 255.0)

    if filter_mode == "color-doc":
        is_bg = (~is_fine_stroke) & (lum >= white_cut) & (sat < 30.0)
        nr = np.where(is_bg, 255.0, np.clip((nr - 8.0) * 1.04, 0.0, 255.0))
        ng = np.where(is_bg, 255.0, np.clip((ng - 8.0) * 1.04, 0.0, 255.0))
        nb = np.where(is_bg, 255.0, np.clip((nb - 8.0) * 1.04, 0.0, 255.0))
        out = np.stack([nr, ng, nb], axis=-1)
        return np.clip(np.rint(out), 0.0, 255.0)

    # Mở rộng nhận diện mộc đỏ & chữ ký xanh (bắt được cả nét mộc mảnh và mực ký nhạt)
    is_red_stamp = (redness > 12.5) & (nr > 75.0) & (lum < 242.0)
    is_blue_ink = (~is_red_stamp) & (blueness > 12.0) & (nb > 65.0) & (lum < 242.0)

    nr_red = np.minimum(255.0, nr * 1.06 + 6.0)
    ng_red = np.maximum(0.0, ng * 0.62)
    nb_red = np.maximum(0.0, nb * 0.62)

    nr_blue = np.maximum(0.0, nr * 0.66)
    ng_blue = np.maximum(0.0, ng * 0.78)
    nb_blue = np.minimum(255.0, nb * 1.09 + 6.0)

    gamma_val = 1.65 if denoise_level == "strong" else (1.35 if denoise_level == "soft" else 1.50)
    is_clean_paper = (~is_fine_stroke) & (~is_red_stamp) & (~is_blue_ink) & (lum >= white_cut) & (sat < 32.0)

    t = np.clip((lum - 36.0) / max(1.0, (white_cut - 36.0)), 0.0, 1.0)
    clean_lum = np.where(is_clean_paper, 255.0, np.power(t, gamma_val) * 255.0)
    # Kéo đậm thêm các nét chữ mảnh / dấu chấm để chữ luôn sắc nét, không bị đứt nét
    clean_lum = np.where(
        is_fine_stroke,
        np.minimum(clean_lum, np.maximum(0.0, lum - local_drop * 1.45)),
        clean_lum,
    )
    ratio = np.where(lum > 1.0, clean_lum / lum, 0.0)

    nr_neu = np.where(is_clean_paper, 255.0, np.minimum(255.0, nr * ratio))
    ng_neu = np.where(is_clean_paper, 255.0, np.minimum(255.0, ng * ratio))
    nb_neu = np.where(is_clean_paper, 255.0, np.minimum(255.0, nb * ratio))

    out_r = np.where(is_red_stamp, nr_red, np.where(is_blue_ink, nr_blue, nr_neu))
    out_g = np.where(is_red_stamp, ng_red, np.where(is_blue_ink, ng_blue, ng_neu))
    out_b = np.where(is_red_stamp, nb_red, np.where(is_blue_ink, nb_blue, nb_neu))

    out = np.stack([out_r, out_g, out_b], axis=-1)
    return np.clip(np.rint(out), 0.0, 255.0)


def _can_thang_trang_scan(pil_img):
    """Tự động đo góc nghiêng dòng chữ và xoay thẳng trang tài liệu với nền trắng."""
    import numpy as np
    from PIL import Image

    w, h = pil_img.size
    if w < 40 or h < 40:
        return pil_img, 0.0

    scale = min(1.0, 560.0 / float(max(w, h)))
    sw = max(32, int(round(w * scale)))
    sh = max(32, int(round(h * scale)))
    gray = np.asarray(pil_img.convert("L").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)

    y0, y1 = int(sh * 0.10), int(sh * 0.90)
    x0, x1 = int(sw * 0.10), int(sw * 0.90)
    roi = gray[y0:y1, x0:x1]
    if roi.size < 200:
        return pil_img, 0.0

    p15 = float(np.percentile(roi, 15))
    p75 = float(np.percentile(roi, 75))
    if (p75 - p15) < 18.0:
        return pil_img, 0.0

    thresh = min(p75 - 12.0, max(p15 + 15.0, (p15 + p75) * 0.48))
    ink_mask = Image.fromarray(((roi < thresh) * 255).astype(np.uint8), mode="L")

    def _score_angle(deg):
        rot_m = ink_mask.rotate(deg, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0)
        arr_m = np.asarray(rot_m, dtype=np.float32)
        row_proj = arr_m.sum(axis=1)
        if row_proj.size < 4:
            return 0.0
        return float(np.var(np.diff(row_proj)))

    zero_score = _score_angle(0.0)
    best_angle = 0.0
    best_score = zero_score

    for step_idx in range(-14, 15):
        ang = step_idx * 0.5
        if ang == 0.0:
            continue
        sc = _score_angle(ang)
        if sc > best_score:
            best_score = sc
            best_angle = ang

    for fine_idx in range(-4, 5):
        ang = round(best_angle + fine_idx * 0.1, 2)
        if abs(ang) > 7.5 or ang == 0.0:
            continue
        sc = _score_angle(ang)
        if sc > best_score:
            best_score = sc
            best_angle = ang

    if abs(best_angle) < 0.25 or best_score <= zero_score * 1.03:
        return pil_img, 0.0

    straightened = pil_img.rotate(
        best_angle,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=(255, 255, 255),
    )
    return straightened, round(float(best_angle), 2)


def _xu_ly_camera_scan_theo_index(
    pil_img,
    rotation_deg=0,
    filter_mode="magic",
    denoise_level="balanced",
    crop_mode="auto",
    auto_deskew=True,
    fine_angle_deg=0.0,
    max_side=2500
):
    """Quy trình xử lý Camera Scan -> PDF: nền trắng sạch, khử nền bàn màu, bảo toàn 100% chữ mảnh, mộc đỏ & chữ ký xanh."""
    import numpy as np
    from PIL import Image, ImageOps, ImageFilter

    img = ImageOps.exif_transpose(pil_img).convert("RGB")
    nat_w, nat_h = img.size

    quad = _phat_hien_khung_tai_lieu_camscan(img, crop_mode=crop_mode)
    is_full_quad = (
        abs(quad[0][0]) < 1e-5 and abs(quad[0][1]) < 1e-5
        and abs(quad[1][0] - 1.0) < 1e-5 and abs(quad[1][1]) < 1e-5
        and abs(quad[2][0] - 1.0) < 1e-5 and abs(quad[2][1] - 1.0) < 1e-5
        and abs(quad[3][0]) < 1e-5 and abs(quad[3][1]) < 1e-5
    )

    if is_full_quad:
        longest = max(1, max(nat_w, nat_h))
        if longest > max_side:
            scale = float(max_side) / float(longest)
            warped_pil = img.resize(
                (max(24, int(round(nat_w * scale))), max(24, int(round(nat_h * scale)))),
                Image.Resampling.LANCZOS
            )
        else:
            warped_pil = img
    else:
        src_arr = np.asarray(img, dtype=np.float32)
        warped_arr = _bien_doi_tu_giac_song_tuyen(src_arr, quad, max_side=max_side)
        warped_pil = Image.fromarray(warped_arr.astype(np.uint8), mode="RGB")

    detected_skew = 0.0
    if filter_mode != "original" and auto_deskew:
        warped_pil, detected_skew = _can_thang_trang_scan(warped_pil)

    if abs(float(fine_angle_deg)) >= 0.1:
        warped_pil = warped_pil.rotate(
            -float(fine_angle_deg),
            resample=Image.Resampling.BICUBIC,
            expand=True,
            fillcolor=(255, 255, 255),
        )

    work_arr = np.asarray(warped_pil, dtype=np.float32).copy()
    cur_longest = max(work_arr.shape[0], work_arr.shape[1])
    is_low_res_cam = cur_longest < 1200

    if filter_mode != "original":
        work_arr = _khu_nen_mat_ban_ngoai_giay(work_arr)

        denoise_strength = 0.18 if denoise_level == "strong" else (0.10 if denoise_level == "soft" else 0.14)
        deblur_amount = 1.05 if is_low_res_cam else (0.95 if denoise_level == "strong" else (0.65 if denoise_level == "soft" else 0.82))

        work_arr = _loc_nhieu_giu_bien(work_arr, strength=denoise_strength)
        work_arr = _khu_mo_unsharp(work_arr, amount=deblur_amount)

        fine_bg = _tinh_luoi_nen_giay_2_ty_le(work_arr, gx=56, gy=76)
        coarse_bg = _tinh_luoi_nen_giay_2_ty_le(work_arr, gx=14, gy=18)

        work_arr = _lam_sach_nen_va_bong_do(
            work_arr,
            fine_bg=fine_bg,
            coarse_bg=coarse_bg,
            filter_mode=filter_mode,
            denoise_level=denoise_level,
        )
        work_arr = _loc_nhieu_giu_bien(work_arr, strength=0.10)
        work_arr = _khu_mo_unsharp(work_arr, amount=deblur_amount * 0.35)

    res_img = Image.fromarray(np.clip(np.rint(work_arr), 0, 255).astype(np.uint8), mode="RGB")

    min_export_side = min(max_side, 1800)
    w_now, h_now = res_img.size
    long_now = max(1, max(w_now, h_now))
    if long_now < min_export_side:
        up_scale = min(2.8, float(min_export_side) / float(long_now))
        res_img = res_img.resize(
            (int(round(w_now * up_scale)), int(round(h_now * up_scale))),
            Image.Resampling.LANCZOS
        )

    if filter_mode != "original":
        sharp_pct = 115 if (is_low_res_cam or denoise_level == "strong") else (80 if denoise_level == "soft" else 95)
        res_img = res_img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=sharp_pct, threshold=5))

    norm_rot = int(rotation_deg) % 360
    if norm_rot != 0:
        res_img = res_img.rotate(-norm_rot, expand=True, fillcolor=(255, 255, 255))

    return res_img, detected_skew

################################
def _can_thang_trang_scan(pil_img):
    """Tự động đo góc nghiêng dòng chữ và xoay thẳng trang tài liệu với nền trắng."""
    import numpy as np
    from PIL import Image

    w, h = pil_img.size
    if w < 40 or h < 40:
        return pil_img, 0.0

    # Thu nhỏ ảnh xám để đo góc nghiêng siêu nhanh (~15ms)
    scale = min(1.0, 560.0 / float(max(w, h)))
    sw = max(32, int(round(w * scale)))
    sh = max(32, int(round(h * scale)))
    gray = np.asarray(pil_img.convert("L").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)

    # Cắt bỏ 10% viền ngoài để tránh mép bàn/khung ảnh làm nhiễu góc chữ
    y0, y1 = int(sh * 0.10), int(sh * 0.90)
    x0, x1 = int(sw * 0.10), int(sw * 0.90)
    roi = gray[y0:y1, x0:x1]
    if roi.size < 200:
        return pil_img, 0.0

    p15 = float(np.percentile(roi, 15))
    p75 = float(np.percentile(roi, 75))
    if (p75 - p15) < 18.0:
        return pil_img, 0.0

    thresh = min(p75 - 12.0, max(p15 + 15.0, (p15 + p75) * 0.48))
    ink_mask = Image.fromarray(((roi < thresh) * 255).astype(np.uint8), mode="L")

    def _score_angle(deg):
        rot_m = ink_mask.rotate(deg, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0)
        arr_m = np.asarray(rot_m, dtype=np.float32)
        row_proj = arr_m.sum(axis=1)
        if row_proj.size < 4:
            return 0.0
        return float(np.var(np.diff(row_proj)))

    zero_score = _score_angle(0.0)
    best_angle = 0.0
    best_score = zero_score

    # Quét thô từ -7.0 đến +7.0 độ (bước 0.5 độ)
    for step_idx in range(-14, 15):
        ang = step_idx * 0.5
        if ang == 0.0:
            continue
        sc = _score_angle(ang)
        if sc > best_score:
            best_score = sc
            best_angle = ang

    # Quét tinh quanh góc tốt nhất (bước 0.1 độ)
    for fine_idx in range(-4, 5):
        ang = round(best_angle + fine_idx * 0.1, 2)
        if abs(ang) > 7.5 or ang == 0.0:
            continue
        sc = _score_angle(ang)
        if sc > best_score:
            best_score = sc
            best_angle = ang

    if abs(best_angle) < 0.25 or best_score <= zero_score * 1.03:
        return pil_img, 0.0

    straightened = pil_img.rotate(
        best_angle,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=(255, 255, 255),
    )
    return straightened, round(float(best_angle), 2)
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
                            scanned_img.save(tmp_jpg, format="JPEG", quality=jpeg_quality, subsampling=0, optimize=True)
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
# TAB 3: CAMERA SCAN TÀI LIỆU / ẢNH -> PDF (CHỤP LIÊN TỤC NHIỀU TRANG, CHỈ QUAY LẠI KHI TẮT CAMERA)
# ==========================================
with tab_cam_scan:
    st.markdown("#### 📷 Camera Scan Tài Liệu Hoặc Ảnh Sang PDF")
    st.caption(
        "Bấm nút xanh 'MỞ CAMERA CHỤP LIÊN TỤC (NHIỀU TRANG)' để chụp liên tiếp nhiều tờ chứng từ; "
        "chỉ khi bấm 'XONG & TẮT CAMERA' hệ thống mới quay lại và nạp toàn bộ ảnh vào danh sách."
    )

    @st.fragment
    def vung_camera_scan_tai_lieu():
        import streamlit.components.v1 as components
        from PIL import Image, ImageOps
        from fpdf import FPDF

        if "cam_scan_pages" not in st.session_state:
            st.session_state["cam_scan_pages"] = []
        if "cam_scan_seen_hashes" not in st.session_state:
            st.session_state["cam_scan_seen_hashes"] = set()
        if "cam_scan_widget_key" not in st.session_state:
            st.session_state["cam_scan_widget_key"] = 0
        if "cam_shot_key" not in st.session_state:
            st.session_state["cam_shot_key"] = 0
        if "cam_scan_show_live_cam" not in st.session_state:
            st.session_state["cam_scan_show_live_cam"] = False

        # 1. CAMERA CHỤP LIÊN TỤC NHIỀU TRANG (CHIA GÓI NHỎ 120KB + ACK -> TƯƠNG THÍCH IPHONE SAFARI & KHÔNG RỚT SESSION)
        import json
        import base64

        if "cam_chunk_key" not in st.session_state:
            st.session_state["cam_chunk_key"] = 0
        if "cam_rx_buffer" not in st.session_state:
            st.session_state["cam_rx_buffer"] = {"sid": None, "chunks": {}}
        if "cam_rx_done_sid" not in st.session_state:
            st.session_state["cam_rx_done_sid"] = ""

        cam_chunk_rx = st.text_area(
            "__HIDDEN_CAM_CHUNK_RX__",
            value="",
            label_visibility="collapsed",
            key=f"cam_chunk_rx_{st.session_state['cam_chunk_key']}"
        )

        if cam_chunk_rx and cam_chunk_rx.strip().startswith("{"):
            try:
                pkt = json.loads(cam_chunk_rx)
                sid = str(pkt.get("sid", ""))
                idx_c = int(pkt.get("idx", -1))
                total_c = int(pkt.get("total", 0))
                chunk_str = pkt.get("chunk", "")
                meta_list = pkt.get("meta", [])

                if sid and total_c > 0 and 0 <= idx_c < total_c:
                    buf = st.session_state["cam_rx_buffer"]
                    if buf.get("sid") != sid:
                        buf = {"sid": sid, "chunks": {}}
                        st.session_state["cam_rx_buffer"] = buf

                    buf["chunks"][idx_c] = chunk_str

                    if len(buf["chunks"]) >= total_c:
                        full_b64 = "".join(buf["chunks"][i] for i in range(total_c))
                        pos = 0
                        added_batch = 0
                        for m_item in meta_list:
                            m_len = int(m_item.get("len", 0))
                            if m_len <= 0:
                                continue
                            b64_slice = full_b64[pos:pos + m_len]
                            pos += m_len
                            img_bytes = base64.b64decode(b64_slice)
                            bh = hashlib.md5(img_bytes).hexdigest()
                            if bh not in st.session_state["cam_scan_seen_hashes"]:
                                st.session_state["cam_scan_seen_hashes"].add(bh)
                                st.session_state["cam_scan_pages"].append({
                                    "name": m_item.get("name") or f"Camera_Trang_{len(st.session_state['cam_scan_pages']) + 1}.jpg",
                                    "bytes": img_bytes,
                                    "rot": 0,
                                    "fine_angle": 0.0,
                                    "crop_mode_override": None
                                })
                                added_batch += 1

                        st.session_state["cam_rx_buffer"] = {"sid": None, "chunks": {}}
                        st.session_state["cam_rx_done_sid"] = sid
                        st.session_state["cam_chunk_key"] += 1
                        if added_batch > 0:
                            st.toast(f"✅ Đã nạp {added_batch} trang vừa chụp từ camera!")
                        st.rerun()
            except Exception as err_pkt:
                st.session_state["cam_rx_buffer"] = {"sid": None, "chunks": {}}
                st.session_state["cam_chunk_key"] += 1
                st.error(f"❌ Lỗi nhận dữ liệu ảnh từ camera: {err_pkt}")

        cur_buf = st.session_state["cam_rx_buffer"]
        ack_sid = cur_buf.get("sid") or ""
        ack_cnt = len(cur_buf.get("chunks", {}))
        done_sid = st.session_state.get("cam_rx_done_sid", "")

        st.markdown(
            f'<div id="btCamAck" data-sid="{ack_sid}" data-count="{ack_cnt}" data-done-sid="{done_sid}" style="display:none;"></div>',
            unsafe_allow_html=True
        )

        components.html(
            f"""
            <!-- cam_launcher_{st.session_state['cam_shot_key']} -->
            <style>
              * {{ box-sizing: border-box; margin: 0; padding: 0; }}
              body {{
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
                background: transparent;
                padding: 2px 0;
              }}
              .multi-cam-launch-btn {{
                width: 100%;
                height: 52px;
                border: none;
                border-radius: 10px;
                background: linear-gradient(135deg, #0b5394 0%, #1976d2 100%);
                color: #ffffff;
                font-size: 16px;
                font-weight: 700;
                cursor: pointer;
                display: flex;
                align-items: center;
                justify-content: center;
                gap: 8px;
                box-shadow: 0 3px 10px rgba(11, 83, 148, 0.28);
                -webkit-tap-highlight-color: transparent;
              }}
              .multi-cam-launch-btn:active {{
                transform: scale(0.985);
                opacity: 0.92;
              }}
            </style>

            <button type="button" id="btnLaunchMultiCam" class="multi-cam-launch-btn">
              📷 MỞ CAMERA CHỤP LIÊN TỤC (NHIỀU TRANG)
            </button>

            <script>
            (function() {{
              const pWin = window.parent;
              const pDoc = pWin.document;

              function hideReceiverBox() {{
                const ta = pDoc.querySelector('textarea[aria-label="__HIDDEN_CAM_CHUNK_RX__"]');
                if (!ta) return null;
                const container = ta.closest('div[data-testid="stTextArea"]') || ta.parentElement;
                if (container) {{
                  container.style.position = "fixed";
                  container.style.right = "2px";
                  container.style.bottom = "2px";
                  container.style.width = "2px";
                  container.style.height = "2px";
                  container.style.opacity = "0.01";
                  container.style.overflow = "hidden";
                  container.style.zIndex = "-1";
                }}
                return ta;
              }}

              hideReceiverBox();
              if (!pWin.__baotinHideCamChunkObs) {{
                pWin.__baotinHideCamChunkObs = new MutationObserver(hideReceiverBox);
                pWin.__baotinHideCamChunkObs.observe(pDoc.body, {{ childList: true, subtree: true }});
              }}

              function commitPacketToTextarea(packetJsonStr) {{
                const ta = hideReceiverBox();
                if (!ta) return false;

                try {{
                  ta.focus({{ preventScroll: true }});
                }} catch (e) {{}}

                const proto = pWin.HTMLTextAreaElement.prototype;
                const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
                setter.call(ta, packetJsonStr);

                ta.dispatchEvent(new pWin.Event("input", {{ bubbles: true }}));
                ta.dispatchEvent(new pWin.Event("change", {{ bubbles: true }}));

                setTimeout(function() {{
                  ta.dispatchEvent(new pWin.KeyboardEvent("keydown", {{
                    key: "Enter",
                    code: "Enter",
                    keyCode: 13,
                    which: 13,
                    ctrlKey: true,
                    metaKey: true,
                    bubbles: true
                  }}));
                  try {{ ta.blur(); }} catch (e2) {{}}
                  ta.dispatchEvent(new pWin.FocusEvent("blur", {{ bubbles: true }}));
                }}, 10);

                return true;
              }}

              function sendImagesInSmallChunks(dataUrlList, onProgress, onFinished, onError) {{
                const CHUNK_SIZE = 550000; // 550KB/gói -> gộp 2-3 trang/gói, nhanh gấp ~5 lần & vẫn an toàn dưới 1MB WebSocket
                const sid = String(Date.now()) + "_" + Math.floor(Math.random() * 10000);
                const meta = [];
                const rawB64Parts = [];

                for (let i = 0; i < dataUrlList.length; i++) {{
                  const dUrl = dataUrlList[i];
                  const commaPos = dUrl.indexOf(",");
                  const pureB64 = commaPos >= 0 ? dUrl.slice(commaPos + 1) : dUrl;
                  rawB64Parts.push(pureB64);
                  meta.push({{
                    name: "Camera_Trang_" + (i + 1) + "_" + Date.now() + ".jpg",
                    len: pureB64.length
                  }});
                }}

                const fullB64 = rawB64Parts.join("");
                const totalChunks = Math.max(1, Math.ceil(fullB64.length / CHUNK_SIZE));
                let curIdx = 0;
                let retries = 0;
                let sentTime = 0;
                let finished = false;

                function cleanup(obs, timer) {{
                  if (obs) obs.disconnect();
                  if (timer) clearInterval(timer);
                }}

                function dispatchCurrentChunk() {{
                  const slice = fullB64.slice(curIdx * CHUNK_SIZE, (curIdx + 1) * CHUNK_SIZE);
                  const pkt = JSON.stringify({{
                    sid: sid,
                    idx: curIdx,
                    total: totalChunks,
                    chunk: slice,
                    meta: curIdx === totalChunks - 1 ? meta : []
                  }});
                  const ok = commitPacketToTextarea(pkt);
                  if (!ok) {{
                    finished = true;
                    cleanup(ackObs, pollTimer);
                    onError("Không kết nối được ô nhận dữ liệu.");
                    return;
                  }}
                  sentTime = Date.now();
                  const pct = Math.min(99, Math.round(((curIdx + 1) / totalChunks) * 100));
                  onProgress(pct);
                }}

                function checkAckNow() {{
                  if (finished) return;
                  const ackEl = pDoc.getElementById("btCamAck");
                  if (!ackEl) return;

                  const doneSidAttr = ackEl.getAttribute("data-done-sid") || "";
                  if (doneSidAttr === sid) {{
                    finished = true;
                    cleanup(ackObs, pollTimer);
                    onProgress(100);
                    onFinished();
                    return;
                  }}

                  const ackSidAttr = ackEl.getAttribute("data-sid") || "";
                  const ackCntAttr = parseInt(ackEl.getAttribute("data-count") || "0", 10);
                  if (ackSidAttr === sid && ackCntAttr >= curIdx + 1) {{
                    curIdx += 1;
                    retries = 0;
                    if (curIdx >= totalChunks) {{
                      sentTime = Date.now();
                    }} else {{
                      dispatchCurrentChunk();
                    }}
                  }}
                }}

                const ackObs = new MutationObserver(checkAckNow);
                ackObs.observe(pDoc.body, {{
                  childList: true,
                  subtree: true,
                  attributes: true,
                  attributeFilter: ["data-sid", "data-count", "data-done-sid"]
                }});

                dispatchCurrentChunk();

                const pollTimer = setInterval(function() {{
                  if (finished) return;
                  checkAckNow();
                  if (finished) return;

                  if (Date.now() - sentTime > 3200) {{
                    if (curIdx >= totalChunks) {{
                      finished = true;
                      cleanup(ackObs, pollTimer);
                      onFinished();
                      return;
                    }}
                    if (retries < 3) {{
                      retries += 1;
                      dispatchCurrentChunk();
                    }} else {{
                      finished = true;
                      cleanup(ackObs, pollTimer);
                      onError("Mạng chậm khi gửi ảnh, vui lòng thử chụp ít trang hơn mỗi lượt.");
                    }}
                  }}
                }}, 50);
              }}

              async function openContinuousCamera() {{
                const oldOverlay = pDoc.getElementById("baotinMultiCamOverlay");
                if (oldOverlay) oldOverlay.remove();

                hideReceiverBox();

                let stream = null;
                let torchOn = false;
                let useFront = false;
                const capturedList = [];

                const overlay = pDoc.createElement("div");
                overlay.id = "baotinMultiCamOverlay";
                overlay.style.cssText = [
                  "position: fixed",
                  "inset: 0",
                  "z-index: 999999",
                  "background: #000000",
                  "display: flex",
                  "flex-direction: column",
                  "justify-content: space-between",
                  "font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
                  "user-select: none",
                  "-webkit-user-select: none"
                ].join(";");

                overlay.innerHTML =
                  '<div style="display:flex; align-items:center; justify-content:space-between; padding:12px 14px; background:rgba(0,0,0,0.78); color:#fff; z-index:2;">' +
                    '<button id="btCamCancelBtn" type="button" style="background:rgba(255,255,255,0.16); color:#fff; border:none; border-radius:8px; padding:8px 12px; font-size:14px; font-weight:600; cursor:pointer;">✖️ Hủy</button>' +
                    '<div id="btCamCounter" style="font-size:15px; font-weight:700; color:#4fc3f7;">📄 Đã chụp: 0 trang</div>' +
                    '<div style="display:flex; gap:8px;">' +
                      '<button id="btCamTorchBtn" type="button" style="display:none; background:rgba(255,255,255,0.16); color:#fff; border:none; border-radius:8px; padding:8px 10px; font-size:14px; cursor:pointer;">🔦</button>' +
                      '<button id="btCamFlipBtn" type="button" style="background:rgba(255,255,255,0.16); color:#fff; border:none; border-radius:8px; padding:8px 10px; font-size:14px; cursor:pointer;">🔄</button>' +
                    '</div>' +
                  '</div>' +
                  '<div style="position:relative; flex:1; display:flex; align-items:center; justify-content:center; overflow:hidden; background:#000;">' +
                    '<video id="btCamVideo" autoplay playsinline muted style="width:100%; height:100%; object-fit:contain;"></video>' +
                    '<div id="btCamFlashFx" style="position:absolute; inset:0; background:#fff; opacity:0; pointer-events:none; transition:opacity 0.14s ease;"></div>' +
                    '<div style="position:absolute; inset:6% 5%; border:2px dashed rgba(255,255,255,0.45); border-radius:10px; pointer-events:none;"></div>' +
                    '<div id="btCamFallbackBox" style="display:none; position:absolute; inset:0; background:#111; color:#fff; flex-direction:column; align-items:center; justify-content:center; padding:24px; text-align:center; gap:14px;">' +
                      '<div style="font-size:16px; font-weight:600;">Trình duyệt chưa cấp quyền mở camera trực tiếp.</div>' +
                      '<label style="background:#1976d2; color:#fff; padding:12px 20px; border-radius:10px; font-weight:700; cursor:pointer;">' +
                        '📸 Chụp / Chọn ảnh từ máy' +
                        '<input id="btCamFallbackInput" type="file" accept="image/*" multiple style="display:none;" />' +
                      '</label>' +
                    '</div>' +
                  '</div>' +
                  '<div style="background:rgba(0,0,0,0.88); padding:10px 12px 18px 12px; display:flex; flex-direction:column; gap:10px; z-index:2;">' +
                    '<div id="btCamThumbStrip" style="display:flex; gap:8px; overflow-x:auto; min-height:58px; align-items:center; padding-bottom:2px;">' +
                      '<span style="color:#aaa; font-size:13px;">Canh thẳng trang tài liệu vào khung và bấm chụp từng tờ...</span>' +
                    '</div>' +
                    '<div style="display:flex; align-items:center; justify-content:space-between; gap:12px;">' +
                      '<button id="btCamSnapBtn" type="button" style="flex:1.25; height:54px; border:none; border-radius:12px; background:linear-gradient(135deg, #0288d1, #26c6da); color:#fff; font-size:16px; font-weight:800; cursor:pointer; box-shadow:0 3px 12px rgba(2,136,209,0.45);">📸 CHỤP TRANG</button>' +
                      '<button id="btCamDoneBtn" type="button" style="flex:1; height:54px; border:none; border-radius:12px; background:#2e7d32; color:#fff; font-size:15px; font-weight:800; cursor:pointer;">✅ XONG & TẮT CAMERA</button>' +
                    '</div>' +
                  '</div>';

                pDoc.body.appendChild(overlay);

                const videoEl = overlay.querySelector("#btCamVideo");
                const flashFx = overlay.querySelector("#btCamFlashFx");
                const counterEl = overlay.querySelector("#btCamCounter");
                const thumbStrip = overlay.querySelector("#btCamThumbStrip");
                const snapBtn = overlay.querySelector("#btCamSnapBtn");
                const doneBtn = overlay.querySelector("#btCamDoneBtn");
                const cancelBtn = overlay.querySelector("#btCamCancelBtn");
                const torchBtn = overlay.querySelector("#btCamTorchBtn");
                const flipBtn = overlay.querySelector("#btCamFlipBtn");
                const fallbackBox = overlay.querySelector("#btCamFallbackBox");
                const fallbackInput = overlay.querySelector("#btCamFallbackInput");

                function stopStream() {{
                  if (stream) {{
                    stream.getTracks().forEach(function(t) {{ t.stop(); }});
                    stream = null;
                  }}
                }}

                function closeCamera(shouldSend) {{
                  stopStream();
                  if (shouldSend && capturedList.length > 0) {{
                    snapBtn.disabled = true;
                    doneBtn.disabled = true;
                    cancelBtn.disabled = true;
                    doneBtn.textContent = "⏳ Đang lưu (0%)...";
                    sendImagesInSmallChunks(
                      capturedList.slice(),
                      function(pct) {{
                        doneBtn.textContent = "⏳ Đang lưu (" + pct + "%)...";
                      }},
                      function() {{
                        overlay.remove();
                      }},
                      function(errMsg) {{
                        overlay.remove();
                        alert(errMsg);
                      }}
                    );
                  }} else {{
                    overlay.remove();
                  }}
                }}

                function renderThumbs() {{
                  counterEl.textContent = "📄 Đã chụp: " + capturedList.length + " trang";
                  doneBtn.textContent = capturedList.length > 0
                    ? "✅ XONG (" + capturedList.length + " trang)"
                    : "✅ TẮT CAMERA";

                  if (capturedList.length === 0) {{
                    thumbStrip.innerHTML = '<span style="color:#aaa; font-size:13px;">Canh thẳng trang tài liệu vào khung và bấm chụp từng tờ...</span>';
                    return;
                  }}

                  thumbStrip.innerHTML = "";
                  capturedList.forEach(function(dataUrl, idx) {{
                    const wrap = pDoc.createElement("div");
                    wrap.style.cssText = "position:relative; flex:0 0 auto; width:46px; height:58px; border-radius:6px; overflow:hidden; border:1.5px solid #4fc3f7;";
                    wrap.innerHTML =
                      '<img src="' + dataUrl + '" style="width:100%; height:100%; object-fit:cover;" />' +
                      '<span style="position:absolute; bottom:1px; left:2px; background:rgba(0,0,0,0.72); color:#fff; font-size:10px; padding:0 4px; border-radius:4px;">' + (idx + 1) + '</span>' +
                      '<button type="button" style="position:absolute; top:1px; right:1px; background:#d32f2f; color:#fff; border:none; border-radius:50%; width:16px; height:16px; font-size:11px; line-height:14px; cursor:pointer; padding:0;">×</button>';
                    wrap.querySelector("button").addEventListener("click", function() {{
                      capturedList.splice(idx, 1);
                      renderThumbs();
                    }});
                    thumbStrip.appendChild(wrap);
                  }});
                  thumbStrip.scrollLeft = thumbStrip.scrollWidth;
                }}

                async function startCamera() {{
                  stopStream();
                  torchOn = false;
                  try {{
                    stream = await navigator.mediaDevices.getUserMedia({{
                      audio: false,
                      video: {{
                        facingMode: useFront ? "user" : {{ ideal: "environment" }},
                        width: {{ ideal: 2560 }},
                        height: {{ ideal: 1920 }}
                      }}
                    }});
                    videoEl.srcObject = stream;
                    await videoEl.play();

                    const track = stream.getVideoTracks()[0];
                    if (track && track.getCapabilities) {{
                      const caps = track.getCapabilities();
                      torchBtn.style.display = (caps && caps.torch) ? "inline-block" : "none";
                    }}
                  }} catch (err) {{
                    fallbackBox.style.display = "flex";
                  }}
                }}

                torchBtn.addEventListener("click", async function() {{
                  if (!stream) return;
                  const track = stream.getVideoTracks()[0];
                  if (!track) return;
                  try {{
                    torchOn = !torchOn;
                    await track.applyConstraints({{ advanced: [{{ torch: torchOn }}] }});
                    torchBtn.style.background = torchOn ? "#fbc02d" : "rgba(255,255,255,0.16)";
                    torchBtn.style.color = torchOn ? "#000" : "#fff";
                  }} catch (e) {{}}
                }});

                flipBtn.addEventListener("click", function() {{
                  useFront = !useFront;
                  startCamera();
                }});

                snapBtn.addEventListener("click", function() {{
                  if (!videoEl.videoWidth || !videoEl.videoHeight) return;
                  flashFx.style.opacity = "0.75";
                  setTimeout(function() {{ flashFx.style.opacity = "0"; }}, 130);
                  if (navigator.vibrate) navigator.vibrate(35);

                  const maxDim = 1600;
                  let cw = videoEl.videoWidth;
                  let ch = videoEl.videoHeight;
                  if (Math.max(cw, ch) > maxDim) {{
                    const ratio = maxDim / Math.max(cw, ch);
                    cw = Math.round(cw * ratio);
                    ch = Math.round(ch * ratio);
                  }}

                  const canvas = pDoc.createElement("canvas");
                  canvas.width = cw;
                  canvas.height = ch;
                  const ctx = canvas.getContext("2d");
                  ctx.drawImage(videoEl, 0, 0, cw, ch);

                  const dataUrl = canvas.toDataURL("image/jpeg", 0.82);
                  capturedList.push(dataUrl);
                  renderThumbs();
                }});

                fallbackInput.addEventListener("change", function(e) {{
                  const fls = Array.from(e.target.files || []);
                  fls.forEach(function(f) {{
                    const reader = new FileReader();
                    reader.onload = function(ev) {{
                      if (ev.target && ev.target.result) {{
                        capturedList.push(ev.target.result);
                        renderThumbs();
                      }}
                    }};
                    reader.readAsDataURL(f);
                  }});
                }});

                doneBtn.addEventListener("click", function() {{ closeCamera(true); }});
                cancelBtn.addEventListener("click", function() {{ closeCamera(false); }});

                await startCamera();
              }}

              document.getElementById("btnLaunchMultiCam").addEventListener("click", openContinuousCamera);
            }})();
            </script>
            """,
            height=60,
        )

        # 2. CHỌN NHIỀU ẢNH TỪ THƯ VIỆN HOẶC MỞ WEBCAM LAPTOP
        col_src1, col_src2 = st.columns([1.45, 1.0])
        with col_src1:
            uploaded_cam_files = st.file_uploader(
                "🖼️ Hoặc Chọn Nhiều Ảnh Có Sẵn Từ Thư Viện / Máy Tính",
                type=["jpg", "jpeg", "png", "webp"],
                accept_multiple_files=True,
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
                            "rot": 0,
                            "fine_angle": 0.0,
                            "crop_mode_override": None
                        })
                        added_cnt += 1
                if added_cnt > 0:
                    st.toast(f"✅ Đã nạp thêm {added_cnt} trang tài liệu!")

        with col_src2:
            st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            toggle_lbl = "❌ Tắt Webcam Trình Duyệt" if st.session_state["cam_scan_show_live_cam"] else "🎥 Mở Webcam Trình Duyệt (Laptop)"
            if st.button(toggle_lbl, use_container_width=True, key="btn_toggle_cam_live_widget"):
                st.session_state["cam_scan_show_live_cam"] = not st.session_state["cam_scan_show_live_cam"]
                st.rerun()

            if st.session_state["cam_scan_show_live_cam"]:
                cam_photo = st.camera_input(
                    "Canh tài liệu thẳng trong khung & bấm chụp:",
                    key=f"cam_input_live_{st.session_state['cam_scan_widget_key']}"
                )
                if cam_photo is not None:
                    raw_bytes = cam_photo.getvalue()
                    img_hash = hashlib.md5(raw_bytes).hexdigest()
                    if img_hash not in st.session_state["cam_scan_seen_hashes"]:
                        st.session_state["cam_scan_seen_hashes"].add(img_hash)
                        st.session_state["cam_scan_pages"].append({
                            "name": f"Webcam_Trang_{len(st.session_state['cam_scan_pages']) + 1}.jpg",
                            "bytes": raw_bytes,
                            "rot": 0,
                            "fine_angle": 0.0,
                            "crop_mode_override": None
                        })
                        st.toast(f"✅ Đã chụp & thêm Trang {len(st.session_state['cam_scan_pages'])}!")

        # 3. CẤU HÌNH XỬ LÝ & XUẤT PDF
        with st.container(border=True):
            st.markdown("**🪄 Cấu Hình Xử Lý Ảnh Scan & Xuất PDF**")
            c_cfg1, c_cfg2, c_cfg3 = st.columns([1.4, 1.3, 1.3])
            cam_filter_label = c_cfg1.selectbox(
                "Chế độ xử lý tài liệu:",
                [
                    "Scan Chuẩn (Xóa bóng, giữ mộc đỏ & mực màu)",
                    "Tài Liệu Màu Tự Nhiên (Khử bóng nhẹ)",
                    "Trắng Đen Siêu Nét (Văn bản in)",
                    "Ảnh Gốc (Chỉ xoay & cắt khung)"
                ],
                index=0,
                key="cam_scan_filter_mode"
            )
            cam_filter_map = {
                "Scan Chuẩn (Xóa bóng, giữ mộc đỏ & mực màu)": "magic",
                "Tài Liệu Màu Tự Nhiên (Khử bóng nhẹ)": "color-doc",
                "Trắng Đen Siêu Nét (Văn bản in)": "bw",
                "Ảnh Gốc (Chỉ xoay & cắt khung)": "original"
            }
            cam_filter_mode = cam_filter_map[cam_filter_label]

            cam_denoise_label = c_cfg2.selectbox(
                "Độ đậm nét chữ & khử mờ:",
                [
                    "Cân bằng (Giữ rõ nét chữ mảnh)",
                    "Đậm nét (Ảnh chụp thiếu sáng / chữ mờ)",
                    "Nhẹ (Ảnh chụp sẵn độ nét cao)"
                ],
                index=0,
                key="cam_scan_denoise_level"
            )
            cam_denoise_map = {
                "Cân bằng (Giữ rõ nét chữ mảnh)": "balanced",
                "Đậm nét (Ảnh chụp thiếu sáng / chữ mờ)": "strong",
                "Nhẹ (Ảnh chụp sẵn độ nét cao)": "soft"
            }
            cam_denoise_level = cam_denoise_map[cam_denoise_label]

            cam_crop_label = c_cfg3.selectbox(
                "Tự động nhận diện khung giấy:",
                [
                    "Tự động cắt viền giấy A4",
                    "Cắt sát vùng chữ & con dấu",
                    "Giữ nguyên toàn khung ảnh"
                ],
                index=0,
                key="cam_scan_crop_mode"
            )
            cam_crop_map = {
                "Tự động cắt viền giấy A4": "auto",
                "Cắt sát vùng chữ & con dấu": "content",
                "Giữ nguyên toàn khung ảnh": "full"
            }
            cam_crop_mode = cam_crop_map[cam_crop_label]

            c_cfg4, c_cfg5, c_cfg6 = st.columns([1.3, 1.3, 1.4])
            cam_page_size_label = c_cfg4.selectbox(
                "Khổ giấy trang PDF:",
                [
                    "A4 Tự động (Dọc / Ngang theo trang)",
                    "A4 Dọc (Portrait)",
                    "A4 Ngang (Landscape)",
                    "Khớp đúng tỷ lệ trang ảnh"
                ],
                index=0,
                key="cam_scan_page_size"
            )
            cam_page_size_map = {
                "A4 Tự động (Dọc / Ngang theo trang)": "a4-auto",
                "A4 Dọc (Portrait)": "a4-portrait",
                "A4 Ngang (Landscape)": "a4-landscape",
                "Khớp đúng tỷ lệ trang ảnh": "fit-image"
            }
            cam_page_size = cam_page_size_map[cam_page_size_label]

            cam_quality_label = c_cfg5.selectbox(
                "Độ phân giải xuất PDF:",
                [
                    "Siêu nét 300 DPI (In ấn & lưu trữ)",
                    "Tiêu chuẩn 200 DPI (Cân bằng)",
                    "Nén nhẹ (Gửi Zalo / Email nhanh)"
                ],
                index=0,
                key="cam_scan_quality"
            )
            if "300 DPI" in cam_quality_label:
                max_side_cam, jpeg_q_cam = 2500, 95
            elif "200 DPI" in cam_quality_label:
                max_side_cam, jpeg_q_cam = 1900, 88
            else:
                max_side_cam, jpeg_q_cam = 1450, 78

            default_cam_pdf = f"Camera_Scan_{datetime.date.today().strftime('%Y-%m-%d')}"
            cam_pdf_name = c_cfg6.text_input("Tên file PDF xuất ra:", value=default_cam_pdf, key="cam_scan_filename")

            c_sub1, c_sub2, c_sub3 = st.columns([1.4, 1.3, 1.3])
            cam_auto_deskew = c_sub1.checkbox("Tự động cân thẳng góc nghiêng trang", value=True, key="cam_scan_deskew")
            cam_fine_angle = c_sub2.number_input(
                "Tinh chỉnh góc xoay (°):",
                min_value=-15.0,
                max_value=15.0,
                value=0.0,
                step=0.5,
                help="Xoay thêm góc nhỏ (âm = ngược chiều kim đồng hồ, dương = cùng chiều kim đồng hồ)",
                key="cam_scan_fine_angle"
            )
            cam_margin_mm = c_sub3.selectbox(
                "Canh lề trang PDF:",
                [0, 5, 10],
                format_func=lambda x: "Tràn lề (0 mm - Như máy scan)" if x == 0 else f"Lề {x} mm",
                index=0,
                key="cam_scan_margin"
            )

        # 4. QUẢN LÝ DANH SÁCH TRANG TRONG FILE PDF
        pages = st.session_state["cam_scan_pages"]
        if pages:
            st.divider()
            c_bar1, c_bar2, c_bar3, c_bar4 = st.columns([1.15, 1.15, 1.15, 2.55])
            if c_bar1.button("↺ Xoay tất cả -90°", use_container_width=True, key="cam_rot_all_l"):
                for p in pages:
                    p["rot"] = (p["rot"] - 90) % 360
                st.rerun()

            if c_bar2.button("↻ Xoay tất cả +90°", use_container_width=True, key="cam_rot_all_r"):
                for p in pages:
                    p["rot"] = (p["rot"] + 90) % 360
                st.rerun()

            if c_bar3.button("🗑️ Xóa tất cả", use_container_width=True, key="cam_clear_all"):
                st.session_state["cam_scan_pages"] = []
                st.session_state["cam_scan_seen_hashes"] = set()
                st.session_state["cam_pdf_bytes"] = None
                st.session_state["cam_preview_pairs"] = []
                st.session_state["cam_scan_widget_key"] += 1
                st.session_state["cam_shot_key"] += 1
                st.rerun()

            c_bar4.markdown(f"**📑 Danh sách Trang Trong File PDF ({len(pages)} trang):**")

            cols_grid = 4
            page_action = None
            for row_start in range(0, len(pages), cols_grid):
                row_items = pages[row_start:row_start + cols_grid]
                g_cols = st.columns(cols_grid)
                for offset, item in enumerate(row_items):
                    p_idx = row_start + offset
                    with g_cols[offset]:
                        with st.container(border=True):
                            pil_raw_item = ImageOps.exif_transpose(Image.open(io.BytesIO(item["bytes"]))).convert("RGB")
                            orig_w_i, orig_h_i = pil_raw_item.size
                            st.caption(f"Trang {p_idx + 1} • {orig_w_i}×{orig_h_i} • Xoay: {item['rot']}°")

                            eff_crop = item.get("crop_mode_override") or cam_crop_mode
                            prev_clean, _ = _xu_ly_camera_scan_theo_index(
                                pil_raw_item,
                                rotation_deg=item["rot"],
                                filter_mode=cam_filter_mode,
                                denoise_level=cam_denoise_level,
                                crop_mode=eff_crop,
                                auto_deskew=cam_auto_deskew,
                                fine_angle_deg=cam_fine_angle,
                                max_side=1200
                            )
                            st.image(prev_clean, use_container_width=True)

                            b_l, b_r, b_crop, b_up, b_dn, b_del = st.columns(6)
                            if b_l.button("↺", help="Xoay trái 90°", key=f"cam_rl_{p_idx}", use_container_width=True):
                                item["rot"] = (item["rot"] - 90) % 360
                                st.rerun()
                            if b_r.button("↻", help="Xoay phải 90°", key=f"cam_rr_{p_idx}", use_container_width=True):
                                item["rot"] = (item["rot"] + 90) % 360
                                st.rerun()
                            if b_crop.button("✂️", help="Đổi chế độ cắt khung riêng cho trang này (A4 / Sát chữ / Toàn ảnh)", key=f"cam_cr_{p_idx}", use_container_width=True):
                                order_modes = ["auto", "content", "full"]
                                cur_m = item.get("crop_mode_override") or cam_crop_mode
                                next_m = order_modes[(order_modes.index(cur_m) + 1) % len(order_modes)]
                                item["crop_mode_override"] = next_m
                                st.rerun()
                            if b_up.button("⬆️", help="Đưa trang lên trước", disabled=(p_idx == 0), key=f"cam_up_{p_idx}", use_container_width=True):
                                page_action = ("up", p_idx)
                            if b_dn.button("⬇️", help="Đưa trang xuống sau", disabled=(p_idx == len(pages) - 1), key=f"cam_dn_{p_idx}", use_container_width=True):
                                page_action = ("dn", p_idx)
                            if b_del.button("🗑️", help="Xóa trang này", key=f"cam_del_{p_idx}", use_container_width=True):
                                page_action = ("del", p_idx)

            if page_action is not None:
                act, idx_act = page_action
                if act == "up" and idx_act > 0:
                    pages[idx_act - 1], pages[idx_act] = pages[idx_act], pages[idx_act - 1]
                elif act == "dn" and idx_act < len(pages) - 1:
                    pages[idx_act + 1], pages[idx_act] = pages[idx_act], pages[idx_act + 1]
                elif act == "del":
                    removed = st.session_state["cam_scan_pages"].pop(idx_act)
                    rem_hash = hashlib.md5(removed["bytes"]).hexdigest()
                    st.session_state["cam_scan_seen_hashes"].discard(rem_hash)
                st.rerun()

            if st.button("📄 XUẤT FILE PDF TỪ CAMERA SCAN", type="primary", use_container_width=True):
                with st.spinner("⏳ Đang xử lý tăng nét chữ, khử bóng đổ, giữ mộc đỏ & đóng gói PDF..."):
                    try:
                        pdf = FPDF(unit="mm")
                        pdf.set_auto_page_break(auto=False)
                        temp_dir = tempfile.gettempdir()
                        preview_pairs = []

                        for idx, item in enumerate(pages):
                            pil_src = ImageOps.exif_transpose(Image.open(io.BytesIO(item["bytes"]))).convert("RGB")
                            eff_crop = item.get("crop_mode_override") or cam_crop_mode
                            clean_page, skew_fixed = _xu_ly_camera_scan_theo_index(
                                pil_src,
                                rotation_deg=item["rot"],
                                filter_mode=cam_filter_mode,
                                denoise_level=cam_denoise_level,
                                crop_mode=eff_crop,
                                auto_deskew=cam_auto_deskew,
                                fine_angle_deg=cam_fine_angle,
                                max_side=max_side_cam
                            )
                            preview_pairs.append({
                                "orig": pil_src,
                                "clean": clean_page,
                                "skew": skew_fixed
                            })

                            w_px, h_px = clean_page.size
                            if cam_page_size == "a4-portrait":
                                pdf.add_page(orientation="P", format="A4")
                            elif cam_page_size == "a4-landscape":
                                pdf.add_page(orientation="L", format="A4")
                            elif cam_page_size == "fit-image":
                                w_mm = max(50.0, float(round((w_px / 300.0) * 25.4)))
                                h_mm = max(50.0, float(round((h_px / 300.0) * 25.4)))
                                orient_fit = "L" if w_mm > h_mm else "P"
                                pdf.add_page(orientation=orient_fit, format=(min(w_mm, h_mm), max(w_mm, h_mm)))
                            else:
                                orient = "L" if w_px > h_px else "P"
                                pdf.add_page(orientation=orient, format="A4")

                            page_w = float(pdf.w)
                            page_h = float(pdf.h)
                            avail_w = max(10.0, page_w - float(cam_margin_mm) * 2.0)
                            avail_h = max(10.0, page_h - float(cam_margin_mm) * 2.0)

                            scale = min(avail_w / float(w_px), avail_h / float(h_px))
                            draw_w = float(w_px) * scale
                            draw_h = float(h_px) * scale
                            off_x = float(cam_margin_mm) + (avail_w - draw_w) / 2.0
                            off_y = float(cam_margin_mm) + (avail_h - draw_h) / 2.0

                            tmp_path = os.path.join(temp_dir, f"cam_scan_out_{idx}_{int(time.time())}.jpg")
                            clean_page.save(tmp_path, format="JPEG", quality=jpeg_q_cam, subsampling=0, optimize=True)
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
            st.success(f"✅ File PDF từ Camera Scan đã sẵn sàng tải về: **{final_pdf_name}**")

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
                with st.expander("👁️ So sánh kết quả 300 DPI: Ảnh Gốc vs Bản Scan Sắc Nét", expanded=True):
                    pairs = st.session_state["cam_preview_pairs"]
                    for i_p, pair in enumerate(pairs, start=1):
                        skew_note = f" • Đã cân thẳng góc nghiêng: {pair['skew']}°" if abs(pair["skew"]) > 0 else ""
                        st.markdown(f"**Trang {i_p}/{len(pairs)}{skew_note}**")
                        c_before, c_after = st.columns(2)
                        with c_before:
                            st.caption("Ảnh gốc ban đầu")
                            st.image(pair["orig"], use_container_width=True)
                        with c_after:
                            st.caption("Bản Scan 300 DPI (Xóa bóng, mộc đỏ tươi, nét sắc)")
                            st.image(pair["clean"], use_container_width=True)

    vung_camera_scan_tai_lieu()