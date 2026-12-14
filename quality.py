"""Image-quality measurements that explain why a barcode does or does not decode.

Works on the ROI the user drew. For linear (1D) barcodes it follows test_barcode.py
(Brownie L2 / Job 13): deskew, bar band, column profile, bar span, pixels per module,
blur sigma, narrow-space contrast and the Job 13 PASS/FAIL targets. For 2D codes
(QR, Data Matrix, Aztec, ...) it measures the same things on rows and columns.

Main entry point: analyze_quality(roi, format_key) -> dict (JSON-serialisable).
build_verdict(quality, decode_summary) turns the numbers into a plain-language verdict.
"""
import math

import cv2
import numpy as np

try:
    import zxingcpp
except ImportError:  # decode checks are optional
    zxingcpp = None


EDGE_PER_SIGMA = 2.563  # 10-90% width of a Gaussian-blurred step = 2.563 * sigma

LINEAR_KEYS = {"Code128", "Code39", "Code93", "Codabar", "ITF", "ITF14", "EAN13", "EAN8",
               "UPCA", "UPCE", "DataBar"}
LINEAR_NAMES = {"Code 128", "Code 39", "Code 93", "Codabar", "ITF", "ITF-14", "EAN-13", "EAN-8",
                "UPC-A", "UPC-E", "DataBar", "DataBar Expanded", "DataBar Limited"}
FIXED_MODULES = {"EAN-13": 95, "UPC-A": 95, "EAN-8": 67, "UPC-E": 51}
KEY_TO_NAME = {"EAN13": "EAN-13", "UPCA": "UPC-A", "EAN8": "EAN-8", "UPCE": "UPC-E"}
QUIET_MODULES = {"EAN-13": 7, "UPC-A": 7, "EAN-8": 7, "UPC-E": 7}  # others: 10

# Job 13 targets (EAN-13 simulation, 20/20 decodes with zxing-cpp 2.3.0), from test_barcode.py
TARGETS_1D = [
    {"name": "A", "label": "Current sharpness, more resolution", "min_ppm": 3.0, "max_sigma": 1.2},
    {"name": "B", "label": "Better sharpness, some resolution", "min_ppm": 2.0, "max_sigma": 0.9},
    {"name": "C", "label": "Current resolution, high sharpness (low margin)", "min_ppm": 1.6, "max_sigma": 0.6},
]
# 2D targets from the same kind of simulation, run for QRMetrics (zxing-cpp 3.1.1): random
# symbols (10-40 chars) rendered at a given pixels-per-module, area-sampled, Gaussian blur sigma,
# 0-30 deg rotation, contrast 0.75, noise 2 grey levels; 20 symbols per point.
# Decodes out of 20 (sigma 0.3 .. 1.6 in 0.1 steps):
#   QR 2.0 ppm: 20 20 20 20 19 17  8  0 ...      DM 2.0 ppm: 15 12 12  9  7  1  0 ...
#   QR 2.5 ppm: 20 x8 (to 1.0) 17  8  0 ...      DM 2.5 ppm: 20 19 19 19 19 19 14  8  0 ...
#   QR 3.0 ppm: 20 x11 (to 1.3) 15  7  0         DM 3.0 ppm: 20 x10 (to 1.2)  8  3  1  0
#   QR 1.5 ppm: 18 19 14 5 0 ...                 DM 1.5 ppm: 1 1 1 0 ...
# Targets keep one 0.1 step of margin below the last 20/20 point.
TARGETS_QR = [
    {"name": "A", "label": "Current sharpness, more resolution", "min_ppm": 3.0, "max_sigma": 1.2},
    {"name": "B", "label": "Better sharpness, some resolution", "min_ppm": 2.5, "max_sigma": 0.9},
    {"name": "C", "label": "Small modules, high sharpness (low margin)", "min_ppm": 2.0, "max_sigma": 0.5},
]
TARGETS_DM = [
    {"name": "A", "label": "Current sharpness, more resolution", "min_ppm": 3.0, "max_sigma": 1.0},
    {"name": "B", "label": "Small modules, high sharpness (low margin)", "min_ppm": 2.5, "max_sigma": 0.6},
]
QR_FAMILY = {"QR Code", "Micro QR Code", "rMQR Code", "QRCode", "MicroQRCode", "RMQRCode"}


def targets_for(q):
    """(target list, description) for the measured symbology."""
    if q.get("kind") == "1d":
        return TARGETS_1D, "1D targets (Job 13 simulation, EAN-13)"
    if q.get("format") in QR_FAMILY:
        return TARGETS_QR, "QR Code targets (QRMetrics simulation, zxing-cpp 3.1)"
    name = q.get("format") or "unknown 2D code"
    return TARGETS_DM, f"Data Matrix targets (QRMetrics simulation, zxing-cpp 3.1), used for {name}"


# ---------------------------------------------------------------- small helpers
def to_gray(image):
    if image.ndim == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return image.copy()


def _rotate(gray, angle):
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(gray.astype(np.float32), m, (w, h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_REPLICATE)


def straighten(roi):
    """Rotate the region so bars (1D) or the module grid (2D) line up with the image axes.
    Returns (image, angle in degrees). The canvas grows so no corner is cut off."""
    gray = to_gray(roi)
    if min(gray.shape) < 12:
        return roi, 0.0
    ang = angle_1d(gray) if coherence(gray) > 0.55 else angle_2d(gray)
    if abs(ang) < 0.3:
        return roi, round(ang, 1)
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos + 0.5), int(h * cos + w * sin + 0.5)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    out = cv2.warpAffine(roi, m, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return out, round(ang, 1)


def _round(value, digits=2):
    if value is None:
        return None
    value = float(value)
    return None if math.isnan(value) else round(value, digits)


def crossings(profile, threshold):
    """Sub-pixel positions where the profile crosses the threshold, and their direction."""
    s = profile.astype(np.float64) - threshold
    s[s == 0] = 1e-6
    idx = np.flatnonzero(np.sign(s[:-1]) != np.sign(s[1:]))
    if len(idx) == 0:
        return np.array([]), np.array([])
    x = idx + s[idx] / (s[idx] - s[idx + 1])
    rising = s[idx + 1] > 0
    return x, rising


def zigzag(profile, delta):
    """Alternating peaks and valleys whose prominence is at least delta: [(index, value, is_peak)]."""
    p = profile
    out = []
    if len(p) < 3:
        return out
    hi_i = lo_i = 0
    direction = 0
    for i in range(1, len(p)):
        if direction >= 0:
            if p[i] > p[hi_i]:
                hi_i = i
            elif p[hi_i] - p[i] >= delta:
                if direction == 1 or not out:
                    out.append((hi_i, p[hi_i], True))
                direction = -1
                lo_i = i
                continue
        if direction <= 0:
            if p[i] < p[lo_i]:
                lo_i = i
            elif p[i] - p[lo_i] >= delta:
                out.append((lo_i, p[lo_i], False))
                direction = 1
                hi_i = i
    return out


# ---------------------------------------------------------------- orientation
def angle_1d(gray):
    """Rotation (deg) that makes bars vertical. Coarse structure tensor, then +-3 deg fine search."""
    f = gray.astype(np.float32)
    gx = cv2.Sobel(f, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(f, cv2.CV_32F, 0, 1)
    ang = 0.5 * np.degrees(np.arctan2(2 * (gx * gy).sum(), (gx * gx - gy * gy).sum()))
    best = (-1.0, ang)
    for d in np.arange(-3, 3.01, 0.25):
        r = _rotate(gray, ang + d)
        r0, r1 = bar_band(r)
        if r1 - r0 < 4:
            continue
        sharp = np.abs(np.diff(r[r0:r1].mean(0))).sum()
        if sharp > best[0]:
            best = (sharp, ang + d)
    return float(best[1])


def angle_2d(gray):
    """Rotation (deg, -45..45) that aligns a square module grid with the image axes."""
    f = gray.astype(np.float32)
    gx = cv2.Sobel(f, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(f, cv2.CV_32F, 0, 1)
    w = gx * gx + gy * gy
    th = np.arctan2(gy, gx)
    ang = 0.25 * np.degrees(np.arctan2((w * np.sin(4 * th)).sum(), (w * np.cos(4 * th)).sum()))
    return float(ang)


def code_levels(gray):
    """Dark and light levels measured where the code is (textured area), not on the background."""
    f = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 0.8)
    gx = cv2.Sobel(f, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(f, cv2.CV_32F, 0, 1)
    mag = np.sqrt(gx * gx + gy * gy)
    mask = (mag > 0.25 * np.percentile(mag, 99.5)).astype(np.uint8)
    k = max(3, int(round(min(gray.shape) / 40)) | 1)
    mask = cv2.dilate(mask, np.ones((k, k), np.uint8))
    vals = gray[mask > 0] if mask.sum() > 50 else gray.ravel()
    return float(np.percentile(vals, 3)), float(np.percentile(vals, 97)), mask


def coherence(gray):
    """0..1. High for parallel bars (1D), lower for a grid of square modules (2D)."""
    f = gray.astype(np.float32)
    gx = cv2.Sobel(f, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(f, cv2.CV_32F, 0, 1)
    jxx, jyy, jxy = (gx * gx).sum(), (gy * gy).sum(), (gx * gy).sum()
    return float(np.sqrt((jxx - jyy) ** 2 + 4 * jxy ** 2) / (jxx + jyy + 1e-6))


# ---------------------------------------------------------------- 1D helpers (from test_barcode.py)
def bar_band(rot):
    """Rows that contain bars: strong horizontal gradient, weak vertical gradient. Central 60%."""
    gx = np.abs(cv2.Sobel(rot, cv2.CV_32F, 1, 0))
    gy = np.abs(cv2.Sobel(rot, cv2.CV_32F, 0, 1))
    row_e = np.convolve(gx.mean(1) - 1.5 * gy.mean(1), np.ones(5) / 5, mode="same")
    peak = int(np.argmax(row_e))
    thr = 0.5 * row_e[peak]
    top = peak
    while top > 0 and row_e[top - 1] > thr:
        top -= 1
    bot = peak
    while bot < len(row_e) - 1 and row_e[bot + 1] > thr:
        bot += 1
    hgt = bot - top + 1
    return top + int(0.2 * hgt), bot - int(0.2 * hgt) + 1


def _runs(mask):
    idx = np.flatnonzero(np.diff(np.r_[0, mask.astype(np.int8), 0]))
    return list(zip(idx[0::2], idx[1::2] - 1))


def bar_span(prof, modules=95):
    """First and last bar: densest cluster of dark runs, grown while gaps stay < 5.5 modules."""
    lo, hi = np.percentile(prof, 5), np.percentile(prof, 95)
    runs = _runs(prof < (lo + hi) / 2)
    if not runs:
        return None
    widths = np.array([e - s + 1 for s, e in runs])
    med = np.median(widths)

    def is_wide(r):
        return (r[1] - r[0] + 1) > 5 * med and (r[1] - r[0] + 1) > 0.07 * len(prof)

    seed_gap = max(3, int(round(3 * med)))
    clusters = [[runs[0]]]
    for r in runs[1:]:
        if r[0] - clusters[-1][-1][1] - 1 <= seed_gap:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    clusters = [[r for r in c if not (len(c) == 1 and is_wide(r))] for c in clusters]
    clusters = [c for c in clusters if c]
    if not clusters:
        return None
    c0 = c1 = max(range(len(clusters)), key=lambda i: len(clusters[i]))
    grown = True
    while grown:
        grown = False
        for side in (-1, 1):
            k = c0 - 1 if side < 0 else c1 + 1
            if k < 0 or k >= len(clusters):
                continue
            a_, b_ = (k, c1) if side < 0 else (c0, k)
            span = clusters[b_][-1][1] - clusters[a_][0][0] + 1
            gap = (clusters[c0][0][0] - clusters[k][-1][1] - 1) if side < 0 \
                else (clusters[k][0][0] - clusters[c1][-1][1] - 1)
            if gap <= 5.5 * span / modules:
                c0, c1 = a_, b_
                grown = True
    seq = [r for c in clusters[c0:c1 + 1] for r in c]
    while len(seq) > 1 and is_wide(seq[0]):
        seq = seq[1:]
    while len(seq) > 1 and is_wide(seq[-1]):
        seq = seq[:-1]
    return int(seq[0][0]), int(seq[-1][1])


def ideal_row(code, format_name):
    """One row of an ideal 1 px/module render (0 = bar, 255 = space), no quiet zone."""
    if zxingcpp is None:
        return None
    fmt = {"EAN-13": "EAN13", "UPC-A": "UPCA", "EAN-8": "EAN8", "UPC-E": "UPCE"}.get(format_name)
    if fmt is None:
        return None
    try:
        barcode = zxingcpp.create_barcode(code, getattr(zxingcpp.BarcodeFormat, fmt))
        img = np.array(zxingcpp.write_barcode_to_image(barcode, scale=1, add_quiet_zones=False))
    except Exception:
        return None
    return img[img.shape[0] // 2].astype(np.float32)


def fit_sigma(prof, ideal, span):
    """Fit blur sigma and barcode width/position by matching an ideal render (EAN/UPC only).
    Returns (sigma, width_px, correlation, start_index)."""
    from numpy.lib.stride_tricks import sliding_window_view
    prof = prof.astype(np.float32)
    best = (-1.0, None, None, None)
    for flip in (False, True):
        d = prof[::-1] if flip else prof
        for sp in range(max(40, int(span * 0.85)), int(span * 1.15) + 1):
            if sp > len(d):
                continue
            win = sliding_window_view(d, sp)
            wz = (win - win.mean(1, keepdims=True)) / (win.std(1, keepdims=True) + 1e-6)
            base = cv2.resize(ideal[None], (sp, 1), interpolation=cv2.INTER_AREA)[0]
            for sig in np.arange(0.3, 2.51, 0.1):
                t = cv2.GaussianBlur(np.tile(base, (3, 1)), (0, 0), float(sig))[1]
                t = (t - t.mean()) / (t.std() + 1e-6)
                c = wz @ t / sp
                k = int(np.argmax(c))
                if c[k] > best[0]:
                    start = (len(d) - k - sp) if flip else k
                    best = (float(c[k]), float(round(sig, 1)), sp, start)
    return best[1], best[2], best[0], best[3]


# ---------------------------------------------------------------- module size and blur
def fit_unit(pairs):
    """Module size from same-direction edge-to-edge distances (each is >= 2 modules).
    Returns (module_px, confidence 0..1)."""
    p = np.asarray(pairs, dtype=np.float64)
    p = p[(p > 1.5) & (p < np.percentile(p, 95) + 1e-6)] if len(p) else p
    if len(p) < 8:
        return None, 0.0
    best = (1.0, None)
    hi = max(1.0, np.percentile(p, 50) / 1.6)
    for u in np.arange(0.75, hi + 0.01, 0.01):
        k = np.round(p / u)
        if np.mean(k < 2) > 0.05 or np.mean(k == 2) < 0.08:
            continue
        err = float(np.median(np.abs(p / u - k)))
        if err < best[0]:
            best = (err, u)
    if best[1] is None:
        return None, 0.0
    k = np.round(p / best[1])
    keep = np.abs(p / best[1] - k) < 0.3
    u = float((p[keep] * k[keep]).sum() / (k[keep] ** 2).sum()) if keep.sum() >= 4 else best[1]
    return u, max(0.0, 1.0 - 4.0 * best[0])


def _calibration():
    """Map measured 10-90% edge width/2.563 -> true Gaussian sigma for camera-like sampling
    (area-sampled step + Gaussian blur on the pixel grid), as in the Job 13 simulation."""
    rng = np.random.default_rng(0)
    true = np.arange(0.2, 3.01, 0.1)
    meas = []
    for s in true:
        vals = []
        for _ in range(24):
            phase = rng.uniform(0, 1)
            n, up = 40, 20
            hr = np.zeros(n * up, np.float32)
            hr[int((20 + phase) * up):] = 1.0
            px = hr.reshape(n, up).mean(1)
            px = cv2.GaussianBlur(np.tile(px, (3, 1)), (0, 0), float(s))[1]
            w = _edge_width(px, 0.0, 1.0)
            if w:
                vals.append(w / EDGE_PER_SIGMA)
        meas.append(np.mean(vals))
    meas = np.maximum.accumulate(np.array(meas))
    return meas, true


def _edge_width(seg, lo, hi):
    """10-90% rise width of a monotone-ish edge segment (dark -> bright)."""
    p = (seg - lo) / max(hi - lo, 1e-6)
    p = np.maximum.accumulate(p)
    x = np.arange(len(p), dtype=np.float64)
    if p[0] > 0.1 or p[-1] < 0.9:
        return None
    t10 = np.interp(0.1, p, x)
    t90 = np.interp(0.9, p, x)
    return float(t90 - t10) if t90 > t10 else None


_CAL = None


def calibrated_sigma(raw):
    global _CAL
    if _CAL is None:
        _CAL = _calibration()
    meas, true = _CAL
    return float(np.interp(raw, meas, true, left=true[0], right=true[-1]))


def edge_sigmas(profiles, lo, hi, ppm):
    """Blur sigma from edges between two wide elements (>= 2 modules each side), measured
    with the local dark and white levels, so neighbouring edges do not widen the result."""
    rng = hi - lo
    mid = (lo + hi) / 2
    unit = ppm or 2.0
    min_w = max(2.5, 1.8 * unit)
    out = []
    for prof in profiles:
        xs, rising = crossings(prof, mid)
        for i in range(1, len(xs) - 1):
            left, right = xs[i] - xs[i - 1], xs[i + 1] - xs[i]
            if left < min_w or right < min_w:
                continue
            a = int(math.floor(xs[i] - left / 2))
            b = int(math.ceil(xs[i] + right / 2)) + 1
            seg = prof[max(0, a):min(len(prof), b)]
            if len(seg) < 4:
                continue
            if not rising[i]:
                seg = seg[::-1]
            dark, white = seg.min(), seg.max()
            if white - dark < 0.6 * rng:
                continue
            w = _edge_width(seg, dark, white)
            if w:
                out.append(w / EDGE_PER_SIGMA)
    return out


def element_contrast(profile, lo, hi, x0, x1):
    """Peaks (spaces) and valleys (bars) between x0..x1 relative to full contrast."""
    rng = max(hi - lo, 1e-6)
    spaces, bars = [], []
    for i, v, is_peak in zigzag(profile, 0.1 * rng):
        if i <= x0 or i >= x1:
            continue
        if is_peak:
            spaces.append(min(1.2, max(0.0, (v - lo) / rng)))
        else:
            bars.append(min(1.2, max(0.0, (hi - v) / rng)))
    return spaces, bars


# ---------------------------------------------------------------- decode
def decode(gray, format_key=None):
    """ZXing read of the raw ROI (all formats unless one is chosen)."""
    if zxingcpp is None:
        return []
    kwargs = dict(try_rotate=True, try_downscale=True, try_invert=True)
    try:
        if format_key and format_key != "auto":
            res = zxingcpp.read_barcodes(gray, formats=getattr(zxingcpp.BarcodeFormat, format_key), **kwargs)
        else:
            res = zxingcpp.read_barcodes(gray, **kwargs)
    except Exception:
        return []
    return [r for r in res if getattr(r, "valid", True) and str(r.format) not in ("None", "", "BarcodeFormat.None")]


def _result_dict(r):
    extra = r.extra if isinstance(getattr(r, "extra", None), dict) else {}
    return {"text": r.text, "format": str(r.format), "version": extra.get("Version"),
            "ec_level": extra.get("ECLevel")}


def modules_from_result(r):
    """(cols, rows) of a decoded 2D symbol, when the version tells us."""
    extra = r.extra if isinstance(getattr(r, "extra", None), dict) else {}
    version = str(extra.get("Version") or "")
    name = str(r.format)
    try:
        if name == "QR Code" and version.isdigit():
            n = 17 + 4 * int(version)
            return n, n
        if name == "Micro QR Code" and version.upper().startswith("M"):
            n = 9 + 2 * int(version[1:])
            return n, n
        if name == "Data Matrix" and "x" in version:
            rows, cols = (int(v) for v in version.lower().split("x"))
            return cols, rows
        if name == "rMQR Code" and "x" in version:
            rows, cols = (int(v) for v in version.upper().lstrip("R").split("X"))
            return cols, rows
    except ValueError:
        return None
    return None


def ppm_from_position(r, cols, rows):
    pos = r.position
    pts = np.array([[pos.top_left.x, pos.top_left.y], [pos.top_right.x, pos.top_right.y],
                    [pos.bottom_right.x, pos.bottom_right.y], [pos.bottom_left.x, pos.bottom_left.y]],
                   dtype=np.float64)
    width = (np.linalg.norm(pts[1] - pts[0]) + np.linalg.norm(pts[2] - pts[3])) / 2
    height = (np.linalg.norm(pts[3] - pts[0]) + np.linalg.norm(pts[2] - pts[1])) / 2
    # corner points sit on the outer module pixels: add one pixel to get the extent
    return ((width + 1) / cols + (height + 1) / rows) / 2


# ---------------------------------------------------------------- main analysis
def analyze_quality(roi, format_key="auto"):
    gray = to_gray(roi)
    h, w = gray.shape
    if min(h, w) < 12:
        return {"ok": False, "error": "The region is too small to measure."}

    results = decode(gray, format_key)
    result = results[0] if results else None
    fmt_name = str(result.format) if result else KEY_TO_NAME.get(format_key, format_key)

    if result is not None:
        kind = "1d" if fmt_name in LINEAR_NAMES else "2d"
        kind_source = "decoded"
    elif format_key and format_key != "auto":
        kind = "1d" if format_key in LINEAR_KEYS else "2d"
        kind_source = "selected"
    else:
        kind = "1d" if coherence(gray) > 0.55 else "2d"
        kind_source = "guessed"

    sat = float(np.mean(gray >= 250))
    lo_all, hi_all, _ = code_levels(gray)
    base = {
        "ok": True, "kind": kind, "kind_source": kind_source,
        "format": fmt_name if (result is not None or kind_source == "selected") else None,
        "decoded": [_result_dict(r) for r in results],
        "roi_size": [int(w), int(h)],
        "glare_fraction": round(sat, 4),
        "dark_level": round(lo_all), "white_level": round(hi_all),
        "contrast": round((hi_all - lo_all) / 255.0, 3),
    }
    if kind == "1d":
        base.update(_analyze_1d(gray, result, fmt_name))
    else:
        base.update(_analyze_2d(gray, result))
    return base


def _analyze_1d(gray, result, fmt_name):
    ang = angle_1d(gray)
    rot = _rotate(gray, ang)
    r0, r1 = bar_band(rot)
    if r1 - r0 < 3:
        r0, r1 = int(rot.shape[0] * 0.3), int(rot.shape[0] * 0.7) + 1
    prof = rot[r0:r1].mean(0)
    modules = FIXED_MODULES.get(fmt_name)
    sp = bar_span(prof, modules or 95)
    out = {"rotation_deg": _round(ang, 1), "modules": modules, "method": {}}
    if sp is None:
        out["measure_error"] = "No bars found in the region."
        return out
    s, e = sp
    lo = float(np.percentile(prof[s:e + 1], 2))
    qz = np.r_[prof[max(0, s - 15):max(0, s - 2)], prof[e + 3:e + 16]]
    hi = float(np.percentile(qz, 50)) if len(qz) >= 5 else float(np.percentile(prof, 98))

    # module size: fixed module count when known, else edge-pair unit fit
    xs, rising = crossings(prof[max(0, s - 2):e + 3], (lo + hi) / 2)
    pairs = []
    for flag in (True, False):
        x = xs[rising == flag]
        pairs += list(np.diff(x))
    unit, unit_conf = fit_unit(pairs)
    if modules:
        ppm = (e - s + 1) / modules
        out["method"]["ppm"] = f"barcode width / {modules} modules"
        if unit and unit_conf >= 0.5 and abs(unit - ppm) > 0.2 * unit:
            # merged bars can cut the threshold span short; edge spacing is the better estimate then
            ppm = unit
            out["method"]["ppm"] = "edge-spacing fit (the bar span looked cut short)"
    else:
        ppm = unit
        out["method"]["ppm"] = "edge-spacing fit (module count unknown for this symbology)"

    fit = None
    if result is not None and fmt_name in FIXED_MODULES:
        ideal = ideal_row(result.text, fmt_name)
        if ideal is not None:
            span_hint = e - s + 1
            try:  # the decoder knows where the symbol starts and ends; trust it over the threshold span
                pos = result.position
                left = np.array([(pos.top_left.x + pos.bottom_left.x) / 2, (pos.top_left.y + pos.bottom_left.y) / 2])
                right = np.array([(pos.top_right.x + pos.bottom_right.x) / 2, (pos.top_right.y + pos.bottom_right.y) / 2])
                decoded_w = float(np.linalg.norm(right - left)) + 1
                if 0.5 * span_hint < decoded_w < 3 * span_hint + 40:
                    span_hint = decoded_w
            except Exception:
                pass
            sig, fw, corr, fs = fit_sigma(prof, ideal, span_hint)
            if corr is not None and corr >= 0.7 and fw:
                s, e = fs, fs + fw - 1
                ppm = fw / modules
                fit = {"sigma": sig, "correlation": round(corr, 2)}
                out["method"]["ppm"] = f"model fit of the decoded code ({modules} modules)"

    width = e - s + 1
    edges = edge_sigmas([prof], lo, hi, ppm)
    # outer edges (quiet zone -> first/last bar) are the most reliable in 1D
    edges += _outer_edges(prof, s, e, ppm)
    sig_edge = calibrated_sigma(float(np.median(edges))) if edges else None
    sigma = fit["sigma"] if fit else sig_edge
    out["method"]["sigma"] = ("model fit (correlation %.2f)" % fit["correlation"]) if fit else \
        (f"edge width, {len(edges)} edges" if edges else "not measurable")

    spaces, bars = element_contrast(prof, lo, hi, s, e)
    qmin = QUIET_MODULES.get(fmt_name, 10)
    left_px = _white_run(prof, s - 1, -1, (lo + hi) / 2)
    right_px = _white_run(prof, e + 1, 1, (lo + hi) / 2)
    out.update({
        "width_px": int(width),
        "ppm": _round(ppm),
        "ppm_confidence": round(unit_conf, 2) if not modules else 1.0,
        "sigma": _round(sigma),
        "sigma_edge": _round(sig_edge),
        "sigma_fit": fit["sigma"] if fit else None,
        "fit_correlation": fit["correlation"] if fit else None,
        "edge_width_px": _round(sigma * EDGE_PER_SIGMA) if sigma else None,
        "bar_level": round(lo), "space_level": round(hi),
        "narrow_min": _round(min(spaces)) if spaces else None,
        "narrow_median": _round(float(np.median(spaces))) if spaces else None,
        "bar_min": _round(min(bars)) if bars else None,
        "quiet_zone": {
            "left_modules": _round(left_px[0] / ppm, 1) if ppm else None,
            "right_modules": _round(right_px[0] / ppm, 1) if ppm else None,
            "left_hits_box": left_px[1], "right_hits_box": right_px[1], "needed_modules": qmin,
        },
        "touches_box": bool(s < 6 or e > len(prof) - 7),
        # production OBB path: decode the upright (deskewed) crop
        "decoded_upright": [_result_dict(r) for r in decode(np.clip(rot, 0, 255).astype(np.uint8))],
    })
    return out


def _outer_edges(prof, s, e, ppm):
    """Blur from the two outer edges (quiet zone -> first/last bar), as in test_barcode.py."""
    out = []
    look = max(3, int(round(3 * (ppm or 2))))
    for side in ("L", "R"):
        if side == "L":
            white = np.median(prof[max(0, s - look - 4):max(1, s - 2)]) if s > 4 else None
            seg = prof[max(0, s - look):s + look]
        else:
            white = np.median(prof[e + 3:e + look + 5]) if e + 5 < len(prof) else None
            seg = prof[e - look + 1:e + look + 1][::-1]
        if white is None or len(seg) < 4:
            continue
        dark = seg.min()
        if white - dark < 20:
            continue
        p = (white - seg) / (white - dark)
        k = int(np.argmax(p))
        q = np.maximum.accumulate(p[:k + 1])
        if q[0] > 0.1:
            continue
        x = np.arange(k + 1, dtype=np.float64)
        t10, t90 = np.interp(0.1, q, x), np.interp(0.9, q, x)
        if t90 > t10:
            out.append((t90 - t10) / EDGE_PER_SIGMA)
    return out


def _white_run(prof, start, step, thr):
    """Length of white before hitting a dark pixel or the ROI edge -> (px, hit_edge)."""
    i, n = start, 0
    while 0 <= i < len(prof) and prof[i] < thr:  # skip the blurred edge of the outer bar
        i += step
    while 0 <= i < len(prof):
        if prof[i] < thr:
            return n, False
        n += 1
        i += step
    return n, True


def _analyze_2d(gray, result):
    ang = angle_2d(gray)
    rot = _rotate(gray, ang)
    h, w = rot.shape
    lo, hi, _ = code_levels(np.clip(rot, 0, 255).astype(np.uint8))
    mid = (lo + hi) / 2
    step = max(1, min(h, w) // 120)
    rows = [rot[y] for y in range(0, h, step)]
    cols = [rot[:, x] for x in range(0, w, step)]
    pairs = []
    spaces, bars = [], []
    for prof in rows + cols:
        xs, rising = crossings(prof, mid)
        if len(xs) < 6:
            continue
        for flag in (True, False):
            pairs += list(np.diff(xs[rising == flag]))
        sp_, br_ = element_contrast(prof, lo, hi, xs[0], xs[-1])
        spaces += sp_
        bars += br_
    unit, unit_conf = fit_unit(pairs)
    method = {}
    ppm = unit
    method["ppm"] = "edge-spacing fit"
    dims = modules_from_result(result) if result is not None else None
    if dims:
        ppm = ppm_from_position(result, *dims)
        unit_conf = 1.0
        method["ppm"] = f"decoded symbol size ({dims[0]}x{dims[1]} modules)"
    edges = edge_sigmas(rows + cols, lo, hi, ppm)
    # rows that run along a module boundary mix two rows and only widen edges: use a low quantile
    sigma = calibrated_sigma(float(np.percentile(edges, 25))) if len(edges) >= 3 else None
    method["sigma"] = f"edge width, {len(edges)} edges" if sigma is not None else "not measurable"
    return {
        "rotation_deg": _round(ang, 1),
        "modules": f"{dims[0]}x{dims[1]}" if dims else None,
        "ppm": _round(ppm),
        "ppm_confidence": round(unit_conf, 2),
        "sigma": _round(sigma),
        "edge_width_px": _round(sigma * EDGE_PER_SIGMA) if sigma else None,
        "bar_level": round(lo), "space_level": round(hi),
        "narrow_min": _round(float(np.percentile(spaces, 5))) if spaces else None,
        "narrow_median": _round(float(np.median(spaces))) if spaces else None,
        "bar_min": _round(float(np.percentile(bars, 5))) if bars else None,
        "method": method,
    }


# ---------------------------------------------------------------- verdict
def allowed_sigma(ppm, targets):
    """Largest blur that still decoded reliably for this module size (interpolated)."""
    pts = sorted((t["min_ppm"], t["max_sigma"]) for t in targets)
    if ppm < pts[0][0]:
        return None
    xs, ys = zip(*pts)
    return float(np.interp(ppm, xs, ys))


DEFAULT_STANDARD = {"mode": "auto"}


def check_rule(c, std, ppm, targets):
    """Plain-language rule for how one check's PASS / MARGINAL / FAIL was decided."""
    k = c["key"]
    if k == "ppm":
        lo, ok = std["min_ppm"], std["ok_ppm"]
        return (f"FAIL below {lo:g} px per module" + (f", MARGINAL below {ok:g}" if ok > lo else "") + ", else PASS.")
    if k == "sigma":
        t = c.get("threshold")
        if t is None:
            return "FAIL when the modules are too small for any blur target (sigma above 0.6), else MARGINAL."
        src = "" if std["max_sigma"] is not None else " (limit read from the targets for this module size)"
        return f"FAIL above {t:.2f} px, MARGINAL above {0.8 * t:.2f} px (80% of the limit), else PASS{src}."
    if k == "contrast":
        m = std["min_contrast"] * 100
        return f"FAIL below {m / 2:.0f}%, MARGINAL below {m:.0f}%, else PASS."
    if k == "light":
        m = std["min_white"]
        return f"FAIL below {m - 50:.0f} of 255, MARGINAL below {m:.0f}, else PASS."
    if k == "narrow":
        if c["status"] == "info":
            return "Reference only for 2D codes; never counts."
        m = std["min_narrow"] * 100
        return f"FAIL below {m:.0f}% of full contrast, MARGINAL below {m + 15:.0f}%, else PASS."
    if k == "glare":
        return "MARGINAL above 2% saturated pixels, FAIL above 8%."
    if k == "quiet":
        t = c.get("threshold")
        if t is None:
            return "Not judged: your box ends close to the bars."
        return f"FAIL below {t * 0.5:g} modules, MARGINAL below {t:g}, else PASS (smallest side counts)."
    if k == "type":
        return "PASS when the decoded type is the one the standard asks for."
    if k == "content":
        exp = std.get("expected_text")
        return (f"PASS only when a test reads exactly “{exp}”." if exp else
                "PASS when any test decodes a code (no expected content set).")
    return ""


def resolve_standard(q, standard=None):
    """Thresholds every check is judged against. mode "auto" uses the simulation targets for the
    measured symbology; mode "custom" uses the user's own numbers."""
    targets, target_set = targets_for(q)
    steps = sorted({t["min_ppm"] for t in targets})
    std = {
        "mode": "auto", "name": target_set, "targets": targets,
        "min_ppm": steps[0], "ok_ppm": steps[1] if len(steps) > 2 else steps[-1], "rec_ppm": steps[-1],
        "max_sigma": None,  # None: interpolate the blur limit from the targets for this module size
        "min_contrast": 0.40, "min_white": 170, "min_narrow": 0.50, "min_quiet": None, "max_glare": 0.02,
    }
    standard = standard or {}
    if standard.get("mode") == "custom":
        def num(key, default):
            try:
                value = float(standard.get(key))
                return value if math.isfinite(value) else default
            except (TypeError, ValueError):
                return default
        std.update({
            "mode": "custom", "name": str(standard.get("name") or "Custom standard")[:60],
            "min_ppm": num("min_ppm", std["min_ppm"]), "max_sigma": num("max_sigma", 1.0),
            "min_contrast": num("min_contrast", 40) / 100.0, "min_white": num("min_white", 170),
            "min_narrow": num("min_narrow", 50) / 100.0, "min_quiet": num("min_quiet", 0) or None,
            "code_type": str(standard.get("code_type") or "any"),
            "expected_text": str(standard.get("expected_text") or "").strip(),
            "notes": str(standard.get("notes") or "")[:400],
        })
        std["ok_ppm"] = std["rec_ppm"] = std["min_ppm"]
        std["targets"] = [{"name": "Standard", "label": std["name"], "min_ppm": std["min_ppm"],
                           "max_sigma": std["max_sigma"]}] + targets
    return std


def build_verdict(q, summary, standard=None):
    """Turn measurements + decode results into a short verdict with reasons and fixes.
    summary: {raw_success, any_success}. Each check carries measured/threshold numbers for the report."""
    checks, fixes = [], []
    std = resolve_standard(q, standard)
    targets = std["targets"]
    min_ppm, ok_ppm, rec_ppm = std["min_ppm"], std["ok_ppm"], std["rec_ppm"]
    ppm, sigma = q.get("ppm"), q.get("sigma")

    def add(key, label, status, value, need, explain, measured=None, threshold=None, op=None, unit=""):
        checks.append({"key": key, "label": label, "status": status, "value": value, "need": need,
                       "explain": explain, "measured": measured, "threshold": threshold, "op": op, "unit": unit})

    if not q.get("ok"):
        add("measure", "Measurement", "info", "-", "", q.get("error", "Could not measure."))
    else:
        # module size
        if ppm is None:
            add("ppm", "Module size", "bad", "not measurable", f">= {min_ppm:g} px",
                "No regular module pattern found. The modules are probably too small or too blurred to separate.",
                None, min_ppm, ">=", "px")
            fixes.append("Get more pixels on the code: move the camera closer, zoom in, or use a higher resolution.")
        else:
            st = "bad" if ppm < min_ppm else ("warn" if ppm < ok_ppm else "good")
            explain = {
                "bad": "Modules are smaller than the decoder can reliably resolve.",
                "warn": "Modules are small, so it only decodes when the image is very sharp.",
                "good": "Enough pixels per module.",
            }[st]
            need = f">= {min_ppm:g} px" + (f" (comfortable >= {rec_ppm:g})" if rec_ppm > min_ppm else "")
            add("ppm", "Module size", st, f"{ppm:.2f} px per module", need, explain, ppm, min_ppm, ">=", "px")
            if st != "good":
                fixes.append(f"Increase resolution on the code to at least {rec_ppm:g} px per module "
                             f"(about {rec_ppm / ppm:.1f}x more): camera closer, zoom, or higher resolution.")
        # sharpness
        if sigma is None:
            add("sigma", "Sharpness (blur)", "info", "not measurable", "", "No clean edges to measure the blur on.")
        else:
            limit = std["max_sigma"] if std["max_sigma"] is not None else (allowed_sigma(ppm, targets) if ppm else None)
            if limit is None:
                st = "bad" if sigma > 0.6 else "warn"
                need = "modules too small for any blur target"
            else:
                st = "bad" if sigma > limit else ("warn" if sigma > 0.8 * limit else "good")
                need = f"<= {limit:.2f} px" + (" at this module size" if std["max_sigma"] is None else "")
            explain = {
                "bad": "Too blurred for this module size: neighbouring modules smear together.",
                "warn": "Close to the blur limit; small changes (motion, focus drift) will break decoding.",
                "good": "Sharp enough for this module size.",
            }[st]
            add("sigma", "Sharpness (blur)", st, f"sigma {sigma:.2f} px, edge {sigma * EDGE_PER_SIGMA:.1f} px",
                need, explain, sigma, limit, "<=", "px")
            if st != "good":
                fixes.append("Make the image sharper: check focus, shorten the exposure to cut motion blur, "
                             "and avoid heavy compression.")
        # contrast
        c = q.get("contrast", 0)
        mc = std["min_contrast"]
        st = "bad" if c < mc / 2 else ("warn" if c < mc else "good")
        add("contrast", "Contrast", st, f"{c * 100:.0f}% (dark {q.get('dark_level')}, white {q.get('white_level')})",
            f">= {mc * 100:.0f}%", {"bad": "Dark and light modules are too similar.",
                                    "warn": "Low contrast; the decoder has little margin.",
                                    "good": "Clear difference between dark and light."}[st],
            c * 100, mc * 100, ">=", "%")
        if st != "good":
            fixes.append("Improve contrast: more even lighting, less glare, or a better print.")
        # exposure: in Job 13 the white label sat at ~125-130 of 255
        wl = q.get("white_level") or 0
        mw = std["min_white"]
        st = "bad" if wl < mw - 50 else ("warn" if wl < mw else "good")
        add("light", "Lighting", st, f"white at {wl:.0f} of 255", f">= {mw:.0f} of 255",
            {"bad": "The white areas are dark grey: the image is badly underexposed.",
             "warn": "The white areas are grey: the image is underexposed, which costs contrast and hides thin gaps.",
             "good": "The white areas are bright enough."}[st], wl, mw, ">=", "")
        if st != "good":
            fixes.append("Add light so the white label sits around 180-230 of 255 (without saturating).")
        # narrow elements
        nm = q.get("narrow_min")
        if nm is not None:
            mn = std["min_narrow"]
            st = "bad" if nm < mn else ("warn" if nm < mn + 0.15 else "good")
            if q.get("kind") != "1d":
                st = "info"  # rows through module boundaries make this noisy for 2D codes
            label = "Narrow spaces" if q.get("kind") == "1d" else "Single modules"
            add("narrow", label, st, f"weakest {nm * 100:.0f}%, median {(q.get('narrow_median') or 0) * 100:.0f}%",
                f">= {mn * 100:.0f}% of full contrast",
                {"bad": "Thin light gaps fall below the black/white threshold, so bars merge.",
                 "warn": "Thin gaps are only just above the threshold.",
                 "good": "Thin gaps stay clearly light.",
                 "info": "Shown for reference; for 2D codes the module size and blur checks are the reliable ones."}[st],
                nm * 100, mn * 100, ">=", "%")
        # glare
        g = q.get("glare_fraction", 0)
        if g > std["max_glare"]:
            st = "bad" if g > 0.08 else "warn"
            add("glare", "Glare", st, f"{g * 100:.1f}% saturated", "< 2%",
                "Bright reflections wipe out modules." if st == "bad" else "Some saturated pixels.",
                g * 100, 2.0, "<=", "%")
            fixes.append("Reduce glare: angle the light or camera, or use a polarising filter.")
        # quiet zone (1D)
        qz = q.get("quiet_zone")
        if qz and q.get("ppm"):
            need = std["min_quiet"] or qz["needed_modules"]
            sides = [(qz["left_modules"], qz["left_hits_box"]), (qz["right_modules"], qz["right_hits_box"])]
            smallest = min(v for v, _ in sides)
            hit = any(hb and v < need for v, hb in sides)
            if hit:
                add("quiet", "Quiet zone", "info", f"{smallest:.0f} modules (cut by your box)",
                    f">= {need:g} modules", "Your box ends close to the bars. Draw it wider to measure the margin.")
            else:
                st = "bad" if smallest < need * 0.5 else ("warn" if smallest < need else "good")
                add("quiet", "Quiet zone", st, f"{smallest:.0f} modules", f">= {need:g} modules",
                    {"bad": "Something dark sits right next to the bars.",
                     "warn": "The white margin is narrower than the spec.",
                     "good": "Enough white margin."}[st], smallest, need, ">=", "modules")
        # what the code should be: type and content
        want = std.get("code_type") or "any"
        if want != "any":
            got_fmt = q.get("format") or (summary.get("decoded_formats") or [None])[0]
            got_kind = q.get("kind")
            names = {"1d": "a 1D barcode", "2d": "a 2D code"}
            want_label = names.get(want, KEY_TO_NAME.get(want, want))
            if want in ("1d", "2d"):
                ok = got_kind == want
                have = names.get(got_kind, "unknown")
            else:
                wanted_name = KEY_TO_NAME.get(want, want)
                norm = lambda s: (s or "").replace(" ", "").replace("-", "").lower()
                ok = got_fmt is not None and norm(got_fmt) == norm(wanted_name)
                have = got_fmt or ("unknown" if got_kind is None else names[got_kind] + ", type unknown")
            st = "good" if ok else ("info" if not got_fmt and want not in ("1d", "2d") else "bad")
            add("type", "Code type", st, have, want_label,
                {"good": "The code is the type this standard expects.",
                 "bad": "This is not the code type the standard expects.",
                 "info": "The type could not be confirmed because the code did not decode."}[st])
        exp = std.get("expected_text")
        texts = summary.get("decoded_texts")
        if texts is None:
            texts = [d.get("text") for d in q.get("decoded", [])]
        if exp:
            if exp in texts:
                add("content", "Content", "good", exp, f"reads exactly {exp}", "The code reads exactly the expected value.")
            else:
                add("content", "Content", "bad", ", ".join(texts[:2])[:60] if texts else "nothing decoded",
                    f"reads exactly {exp}",
                    "The code holds a different value from the one the standard expects." if texts
                    else "Nothing was read, so the expected value was not found.")
                if texts:
                    fixes.append("Check the label: the code does not hold the expected value.")
        else:
            if texts:
                add("content", "Read", "good", ", ".join(texts[:2])[:60], "any code decoded",
                    "A code was found and decoded.")
            else:
                add("content", "Read", "bad", "nothing decoded", "any code decoded",
                    "No code was decoded by any test.")
        if q.get("touches_box"):
            fixes.append("The bars touch the edge of your box: draw the box a little larger.")

    raw, anyok = summary.get("raw_success"), summary.get("any_success")
    if raw:
        status, title = "good", "Decodes"
    elif anyok:
        status, title = "warn", "Decodes only after image processing"
    else:
        status, title = "bad", "Does not decode"
    all_bad = [c for c in checks if c["status"] == "bad"]
    warn = [c for c in checks if c["status"] == "warn"]
    bad = [c for c in all_bad if c["key"] not in ("content", "type")]  # image causes only
    if status == "good":
        reason = "The original image decodes." + (
            " Quality is marginal: " + ", ".join(c["label"].lower() for c in bad + warn) + "." if bad or warn else
            " Image quality meets the standard.") + (
            " But it does not read the expected value." if any(c["key"] == "content" for c in all_bad) else "")
    elif bad:
        reason = "Likely cause: " + "; ".join(f"{c['label'].lower()} ({c['value']})" for c in bad) + "."
        if any(c["key"] in ("ppm", "sigma") for c in bad):
            reason += (" The detail is lost in the camera image, so more preprocessing cannot bring it back;"
                       " this needs a camera, focus or lighting change.")
    elif warn:
        reason = "No single hard failure, but several measurements are marginal: " + \
                 ", ".join(c["label"].lower() for c in warn) + "."
    else:
        reason = ("Image quality meets the standard, so the image itself is probably not the problem. "
                  "Check the selected barcode type, that the box holds the whole code, and the print itself.")
        if not raw and not anyok:
            fixes.append("Try Auto detect as the barcode type and draw the box around the whole code with a margin.")

    target_rows = []
    if ppm is not None and sigma is not None:
        for t in targets:
            ok_p, ok_s = ppm >= t["min_ppm"], sigma <= t["max_sigma"]
            target_rows.append({**t, "pass": ok_p and ok_s, "ppm_ok": ok_p, "sigma_ok": ok_s})
    seen = set()
    fixes = [f for f in fixes if not (f in seen or seen.add(f))]
    for c in checks:
        c["rule"] = check_rule(c, std, ppm, targets)
    exp = std.get("expected_text")
    rules = {
        "title": ("Decodes = the untouched region was read (raw image, no treatment). "
                  "Decodes only after image processing = only a treated copy was read. "
                  "Does not decode = no test read anything."),
        "pass": (f"Passes when it reads exactly “{exp}”." if exp else
                 "No expected content is set, so it passes when any code is found and decoded."),
        "meets": ("Meets the standard only when every check is PASS. One FAIL or MARGINAL means below the "
                  "standard. INFO rows are shown for reference and never count."),
        "tests": (f"{summary.get('success_count', '?')} of {summary.get('total', '?')} decode tests read a code."
                  if summary.get("total") else ""),
    }
    meets = not all_bad and not warn
    return {"status": status, "title": title, "reason": reason, "checks": checks, "fixes": fixes,
            "targets": target_rows, "target_set": std["name"], "meets_standard": meets, "rules": rules,
            "standard": {k: v for k, v in std.items() if k != "targets"}}
