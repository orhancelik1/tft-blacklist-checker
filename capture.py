"""DPI-aware multi-monitor Windows screen capture and OCR image preprocessing."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import mss
import numpy as np
from PIL import Image, ImageEnhance, ImageOps


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


@dataclass(frozen=True)
class CaptureResult:
    """Result of a passive screen region capture."""

    image: Image.Image
    region: dict[str, int]
    cursor_pos: tuple[int, int] | None
    cursor_rel: tuple[float, float] | None
    monitor_index: int


def enable_dpi_awareness() -> str:
    """Enable Per-Monitor V2 DPI awareness on Windows so cursor, Tkinter, and mss align."""
    if sys.platform != "win32":
        return "non-windows"

    user32 = ctypes.windll.user32
    try:
        set_ctx = user32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = ctypes.c_bool
        if set_ctx(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        hr = shcore.SetProcessDpiAwareness(2)
        if hr in (0, -2147024891):
            return "per-monitor-v1"
    except (AttributeError, OSError):
        pass

    try:
        user32.SetProcessDPIAware.restype = ctypes.c_bool
        if user32.SetProcessDPIAware():
            return "system-aware"
    except (AttributeError, OSError):
        pass

    return "unaware"


def get_cursor_pos() -> tuple[int, int]:
    """Return physical desktop coordinates (x, y) of the mouse cursor on Windows."""
    if sys.platform != "win32":
        raise RuntimeError("get_cursor_pos is only supported on Windows")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    user32.GetCursorPos.restype = ctypes.c_bool
    pt = _POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    err = ctypes.get_last_error()
    raise ctypes.WinError(err, "Win32 GetCursorPos failed (desktop locked or inaccessible)")


def _open_mss() -> Any:
    """Open an mss screen-capture context without triggering mss>=10 deprecation warnings."""
    mss_factory = getattr(mss, "MSS", mss.mss)
    return mss_factory()


def get_monitors() -> list[dict[str, int]]:
    """Return mss monitor descriptors: index 0 is virtual desktop, 1..N are physical monitors."""
    with _open_mss() as sct:
        return [dict(m) for m in sct.monitors]


def find_monitor_for_point(
    monitors: list[dict[str, int]], x: int, y: int
) -> tuple[int, dict[str, int]]:
    """Return (monitor_index, monitor_dict) containing (x, y), falling back to virtual desktop."""
    for idx in range(1, len(monitors)):
        m = monitors[idx]
        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
            return idx, m
    return 0, monitors[0]


def clamp_region_to_bounds(
    left: int, top: int, width: int, height: int, bounds: dict[str, int]
) -> dict[str, int]:
    """Clamp a capture rectangle inside the given monitor/desktop bounds safely."""
    b_left = bounds["left"]
    b_top = bounds["top"]
    b_right = b_left + bounds["width"]
    b_bottom = b_top + bounds["height"]

    x1 = max(b_left, min(left, b_right - 1))
    y1 = max(b_top, min(top, b_bottom - 1))
    x2 = max(x1 + 1, min(left + width, b_right))
    y2 = max(y1 + 1, min(top + height, b_bottom))

    return {
        "left": int(x1),
        "top": int(y1),
        "width": int(x2 - x1),
        "height": int(y2 - y1),
    }


def compute_capture_region(
    capture_cfg: dict[str, Any],
    monitors: list[dict[str, int]],
    cursor_pos: tuple[int, int] | None = None,
) -> tuple[dict[str, int], int, tuple[float, float] | None]:
    """Compute clamped mss capture rectangle, monitor index, and cursor position relative to crop."""
    mode = str(capture_cfg.get("mode", "cursor")).lower()

    if mode == "fixed":
        fixed = capture_cfg["fixed_region"]
        mon_idx = int(fixed.get("monitor", 0))
        if mon_idx < 0 or mon_idx >= len(monitors):
            mon_idx = 0
        base_mon = monitors[mon_idx]
        raw_left = int(fixed["left"]) + (base_mon["left"] if mon_idx > 0 else 0)
        raw_top = int(fixed["top"]) + (base_mon["top"] if mon_idx > 0 else 0)
        bounds = monitors[mon_idx] if mon_idx > 0 else monitors[0]
        region = clamp_region_to_bounds(
            raw_left,
            raw_top,
            int(fixed["width"]),
            int(fixed["height"]),
            bounds,
        )
        return region, mon_idx, None

    if cursor_pos is None:
        cursor_pos = get_cursor_pos()
    cx, cy = cursor_pos
    c_cfg = capture_cfg["cursor_region"]
    width = int(c_cfg["width"])
    height = int(c_cfg["height"])
    offset_x = int(c_cfg.get("offset_x", 0))
    offset_y = int(c_cfg.get("offset_y", 0))

    mon_idx, monitor = find_monitor_for_point(monitors, cx, cy)
    center_x = cx + offset_x
    center_y = cy + offset_y
    raw_left = center_x - width // 2
    raw_top = center_y - height // 2

    region = clamp_region_to_bounds(raw_left, raw_top, width, height, monitor)
    cursor_rel = (float(cx - region["left"]), float(cy - region["top"]))
    return region, mon_idx, cursor_rel


def capture_screen(
    capture_cfg: dict[str, Any],
    cursor_pos_override: tuple[int, int] | None = None,
) -> CaptureResult:
    """Passively capture the configured screen region using mss (thread-safe per call)."""
    cursor_pos: tuple[int, int] | None = cursor_pos_override
    if str(capture_cfg.get("mode", "cursor")).lower() == "cursor" and cursor_pos is None:
        cursor_pos = get_cursor_pos()

    with _open_mss() as sct:
        monitors = [dict(m) for m in sct.monitors]
        region, mon_idx, cursor_rel = compute_capture_region(
            capture_cfg, monitors, cursor_pos=cursor_pos
        )
        shot = sct.grab(region)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    return CaptureResult(
        image=img,
        region=region,
        cursor_pos=cursor_pos,
        cursor_rel=cursor_rel,
        monitor_index=mon_idx,
    )


def capture_region_direct(region: dict[str, int]) -> CaptureResult:
    """Passively capture an explicit virtual-desktop rectangle (used for region test preview)."""
    with _open_mss() as sct:
        monitors = [dict(m) for m in sct.monitors]
        clamped = clamp_region_to_bounds(
            int(region["left"]),
            int(region["top"]),
            int(region["width"]),
            int(region["height"]),
            monitors[0],
        )
        shot = sct.grab(clamped)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        mon_idx, _ = find_monitor_for_point(
            monitors,
            clamped["left"] + clamped["width"] // 2,
            clamped["top"] + clamped["height"] // 2,
        )

    return CaptureResult(
        image=img,
        region=clamped,
        cursor_pos=None,
        cursor_rel=None,
        monitor_index=mon_idx,
    )


def _otsu_threshold(gray_arr: np.ndarray) -> int:
    """Compute Otsu's binarization threshold on a uint8 grayscale NumPy array."""
    hist, _ = np.histogram(gray_arr.ravel(), bins=256, range=(0, 256))
    total = int(gray_arr.size)
    if total == 0:
        return 128

    bins = np.arange(256, dtype=np.float64)
    sum_total = float(np.dot(hist, bins))

    weight_bg = 0.0
    sum_bg = 0.0
    max_var = -1.0
    best_thresh = 128

    for t in range(256):
        weight_bg += float(hist[t])
        if weight_bg == 0.0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0.0:
            break
        sum_bg += t * float(hist[t])
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_total - sum_bg) / weight_fg
        var_between = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if var_between > max_var:
            max_var = var_between
            best_thresh = t

    return best_thresh


def preprocess_image(image: Image.Image, pre_cfg: dict[str, Any]) -> Image.Image:
    """Preprocess small light-on-dark game UI crops for optimal CPU OCR accuracy."""
    img = image.copy()
    img = img.convert("L") if pre_cfg.get("grayscale", True) else img.convert("RGB")

    scale = float(pre_cfg.get("scale_factor", 2.0))
    if scale != 1.0:
        new_w = max(1, int(round(img.width * scale)))
        new_h = max(1, int(round(img.height * scale)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    if pre_cfg.get("autocontrast", True):
        cutoff = float(pre_cfg.get("autocontrast_cutoff", 1))
        img = ImageOps.autocontrast(img, cutoff=cutoff)

    contrast = float(pre_cfg.get("contrast_factor", 1.6))
    if contrast != 1.0:
        img = ImageEnhance.Contrast(img).enhance(contrast)

    sharpness = float(pre_cfg.get("sharpness_factor", 1.2))
    if sharpness != 1.0:
        img = ImageEnhance.Sharpness(img).enhance(sharpness)

    if bool(pre_cfg.get("invert", False)):
        img = ImageOps.invert(img)

    if pre_cfg.get("binarize", False):
        gray = img.convert("L")
        arr = np.asarray(gray, dtype=np.uint8)
        thresh_setting = pre_cfg.get("threshold", "otsu")
        if isinstance(thresh_setting, str) and thresh_setting.lower() == "otsu":
            thresh = _otsu_threshold(arr)
        else:
            thresh = max(0, min(255, int(thresh_setting)))
        binary = np.where(arr >= thresh, 255, 0).astype(np.uint8)
        img = Image.fromarray(binary, mode="L")

    padding = int(pre_cfg.get("padding", 20))
    if padding > 0:
        arr = np.asarray(img)
        if arr.ndim == 2:
            edge_pixels = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]])
            fill: Any = int(np.median(edge_pixels))
        else:
            edge_pixels = np.concatenate(
                [arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0
            )
            fill = tuple(int(v) for v in np.median(edge_pixels, axis=0))
        img = ImageOps.expand(img, border=padding, fill=fill)

    return img.convert("RGB")


def save_debug_images(
    raw_image: Image.Image,
    preprocessed_image: Image.Image,
    debug_dir: str | Path,
    keep_history: bool = False,
) -> tuple[Path, Path]:
    """Save the latest raw and preprocessed OCR crops into the debug folder."""
    out_dir = Path(debug_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    last_raw = out_dir / "last_raw.png"
    last_pre = out_dir / "last_preprocessed.png"
    raw_image.save(last_raw)
    preprocessed_image.save(last_pre)

    if keep_history:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        raw_image.save(out_dir / f"{stamp}_raw.png")
        preprocessed_image.save(out_dir / f"{stamp}_preprocessed.png")

    return last_raw, last_pre
