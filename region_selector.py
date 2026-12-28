"""Visual Snipping-Tool style multi-monitor region selector and click-through highlight preview."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from typing import Callable

from capture import get_monitors

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000


def normalize_selection_rect(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    virtual_left: int = 0,
    virtual_top: int = 0,
    min_width: int = 24,
    min_height: int = 16,
) -> dict[str, int] | None:
    """Convert canvas drag endpoints into a physical virtual-desktop capture region dict."""
    left = virtual_left + min(x1, x2)
    top = virtual_top + min(y1, y2)
    width = abs(x2 - x1)
    height = abs(y2 - y1)
    if width < min_width or height < min_height:
        return None
    return {
        "monitor": 0,
        "left": int(left),
        "top": int(top),
        "width": int(width),
        "height": int(height),
    }


def _apply_click_through_styles(win: tk.Toplevel) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long

        hwnd = user32.GetParent(win.winfo_id())
        if not hwnd:
            hwnd = win.winfo_id()
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    except Exception:
        pass


class RegionSelectorDialog:
    """Full virtual-desktop drag-to-select overlay so users can visually pick an OCR box."""

    def __init__(
        self,
        master: tk.Misc,
        on_selected: Callable[[dict[str, int]], None],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self._master = master
        self._on_selected = on_selected
        self._on_cancel = on_cancel

        monitors = get_monitors()
        virtual = monitors[0]
        primary = monitors[1] if len(monitors) > 1 else virtual

        self._v_left = int(virtual["left"])
        self._v_top = int(virtual["top"])
        self._v_width = int(virtual["width"])
        self._v_height = int(virtual["height"])

        self._start_xy: tuple[int, int] | None = None
        self._rect_id: int | None = None
        self._size_bg_id: int | None = None
        self._size_txt_id: int | None = None

        win = tk.Toplevel(master)
        self._win = win
        win.title("Select OCR Region")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.34)
        win.geometry(f"{self._v_width}x{self._v_height}{self._v_left:+d}{self._v_top:+d}")
        win.configure(bg="#090A0D", cursor="crosshair")

        canvas = tk.Canvas(
            win,
            width=self._v_width,
            height=self._v_height,
            bg="#090A0D",
            highlightthickness=0,
            bd=0,
            cursor="crosshair",
        )
        canvas.pack(fill=tk.BOTH, expand=True)
        self._canvas = canvas

        # Place banner centered near top of primary monitor so it's always visible
        banner_x = (primary["left"] - self._v_left) + primary["width"] // 2
        banner_y = (primary["top"] - self._v_top) + 42
        canvas.create_rectangle(
            banner_x - 310,
            banner_y - 22,
            banner_x + 310,
            banner_y + 22,
            fill="#141210",
            outline="#C8A86B",
            width=2,
        )
        canvas.create_text(
            banner_x,
            banner_y,
            text="Drag to select the OCR capture region  •  ESC or Right-Click: Cancel",
            fill="#F3E9D2",
            font=("Segoe UI", 11, "bold"),
        )

        canvas.bind("<ButtonPress-1>", self._on_press)
        canvas.bind("<B1-Motion>", self._on_drag)
        canvas.bind("<ButtonRelease-1>", self._on_release)
        canvas.bind("<ButtonPress-3>", self._cancel)
        win.bind("<Escape>", self._cancel)

        win.focus_force()
        win.grab_set()

    def _on_press(self, event: tk.Event) -> None:
        self._start_xy = (int(event.x), int(event.y))
        if self._rect_id is not None:
            self._canvas.delete(self._rect_id)
        if self._size_bg_id is not None:
            self._canvas.delete(self._size_bg_id)
        if self._size_txt_id is not None:
            self._canvas.delete(self._size_txt_id)

        x, y = self._start_xy
        self._rect_id = self._canvas.create_rectangle(
            x,
            y,
            x,
            y,
            outline="#F59E0B",
            width=3,
            fill="#F59E0B",
            stipple="gray12",
        )
        self._size_bg_id = self._canvas.create_rectangle(
            x, y - 24, x + 115, y - 2, fill="#141210", outline="#F59E0B", width=1
        )
        self._size_txt_id = self._canvas.create_text(
            x + 57,
            y - 13,
            text="0 x 0 px",
            fill="#FDE68A",
            font=("Segoe UI", 9, "bold"),
        )

    def _on_drag(self, event: tk.Event) -> None:
        if self._start_xy is None or self._rect_id is None:
            return
        x0, y0 = self._start_xy
        x1, y1 = int(event.x), int(event.y)
        self._canvas.coords(self._rect_id, x0, y0, x1, y1)

        w = abs(x1 - x0)
        h = abs(y1 - y0)
        lx = min(x0, x1)
        ly = max(26, min(y0, y1))
        if self._size_bg_id is not None and self._size_txt_id is not None:
            self._canvas.coords(self._size_bg_id, lx, ly - 24, lx + 118, ly - 2)
            self._canvas.coords(self._size_txt_id, lx + 59, ly - 13)
            self._canvas.itemconfig(self._size_txt_id, text=f"{w} x {h} px")

    def _on_release(self, event: tk.Event) -> None:
        if self._start_xy is None:
            self._cancel()
            return
        x0, y0 = self._start_xy
        x1, y1 = int(event.x), int(event.y)
        region = normalize_selection_rect(
            x0, y0, x1, y1, virtual_left=self._v_left, virtual_top=self._v_top
        )
        self._close()
        if region is None:
            if self._on_cancel:
                self._on_cancel()
            return
        self._on_selected(region)

    def _cancel(self, _event: tk.Event | None = None) -> None:
        self._close()
        if self._on_cancel:
            self._on_cancel()

    def _close(self) -> None:
        try:
            self._win.grab_release()
        except Exception:
            pass
        try:
            self._win.destroy()
        except Exception:
            pass


def show_region_highlight(
    master: tk.Misc,
    region: dict[str, int],
    duration_ms: int = 2200,
) -> None:
    """Flash a click-through gold border around the configured capture region for preview."""
    left = int(region["left"])
    top = int(region["top"])
    width = max(20, int(region["width"]))
    height = max(20, int(region["height"]))

    win = tk.Toplevel(master)
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    chroma = "#010101"
    win.configure(bg=chroma)
    if sys.platform == "win32":
        try:
            win.attributes("-transparentcolor", chroma)
        except tk.TclError:
            win.attributes("-alpha", 0.75)

    pad_top = 24
    total_h = height + pad_top
    win.geometry(f"{width}x{total_h}{left:+d}{max(0, top - pad_top):+d}")

    canvas = tk.Canvas(
        win,
        width=width,
        height=total_h,
        bg=chroma,
        highlightthickness=0,
        bd=0,
    )
    canvas.pack(fill=tk.BOTH, expand=True)

    # Label tab above box
    label_w = min(width, 210)
    canvas.create_rectangle(0, 0, label_w, pad_top - 2, fill="#141210", outline="#F59E0B", width=1)
    canvas.create_text(
        label_w // 2,
        (pad_top - 2) // 2,
        text=f"OCR Region ({width}x{height})",
        fill="#FDE68A",
        font=("Segoe UI", 8, "bold"),
    )
    # Hollow box outline
    canvas.create_rectangle(1, pad_top + 1, width - 2, total_h - 2, outline="#F59E0B", width=3)

    win.update_idletasks()
    _apply_click_through_styles(win)
    win.after(max(400, int(duration_ms)), win.destroy)
