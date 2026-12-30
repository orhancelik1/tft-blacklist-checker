"""Stackable, always-on-top, non-activating, click-through fade-out toast overlay."""

from __future__ import annotations

import ctypes
import queue
import sys
import time
import tkinter as tk
from dataclasses import dataclass
from typing import Any

from capture import find_monitor_for_point, get_monitors

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000


@dataclass(frozen=True)
class ToastMessage:
    """Thread-safe payload pushed from background OCR/API workers to the UI thread."""

    toast_id: str
    kind: str  # "checking", "clean", "blacklisted", "rate_limited", "error", "info"
    title: str
    subtitle: str
    detail: str = ""
    meta: str = ""
    footer: str = ""
    duration_ms: int = 3800
    anchor_pos: tuple[int, int] | None = None
    anchor_rect: tuple[int, int, int, int] | None = None  # (left, top, width, height)


_THEMES: dict[str, dict[str, str]] = {
    "checking": {
        "bg": "#151311",
        "border": "#8C6D3F",
        "accent": "#F59E0B",
        "badge_fg": "#FCD34D",
        "badge_text": "CHECKING",
        "title_fg": "#F5EFE0",
        "sub_fg": "#C4B9A6",
    },
    "clean": {
        "bg": "#121613",
        "border": "#26593A",
        "accent": "#22C55E",
        "badge_fg": "#4ADE80",
        "badge_text": "CLEAN",
        "title_fg": "#F3F4F6",
        "sub_fg": "#A7F3D0",
    },
    "clean_linked": {
        "bg": "#101913",
        "border": "#227042",
        "accent": "#22C55E",
        "badge_fg": "#4ADE80",
        "badge_text": "CLEAN  •  LINKED",
        "title_fg": "#F3F4F6",
        "sub_fg": "#A7F3D0",
    },
    "clean_unlinked": {
        "bg": "#191610",
        "border": "#85641A",
        "accent": "#EAB308",
        "badge_fg": "#FDE047",
        "badge_text": "CLEAN  •  NOT LINKED",
        "title_fg": "#FAF5E8",
        "sub_fg": "#FDE68A",
    },
    "blacklisted": {
        "bg": "#241011",
        "border": "#B91C1C",
        "accent": "#EF4444",
        "badge_fg": "#FCA5A5",
        "badge_text": "BLACKLISTED",
        "title_fg": "#FFFFFF",
        "sub_fg": "#FECACA",
    },
    "rate_limited": {
        "bg": "#21160F",
        "border": "#C2410C",
        "accent": "#F97316",
        "badge_fg": "#FDBA74",
        "badge_text": "RATE LIMITED",
        "title_fg": "#FFF7ED",
        "sub_fg": "#FED7AA",
    },
    "error": {
        "bg": "#211510",
        "border": "#B45309",
        "accent": "#F97316",
        "badge_fg": "#FDBA74",
        "badge_text": "API ERROR",
        "title_fg": "#FEF3C7",
        "sub_fg": "#FDE68A",
    },
    "info": {
        "bg": "#141418",
        "border": "#6B5B3E",
        "accent": "#C8A86B",
        "badge_fg": "#E5C88B",
        "badge_text": "INFO",
        "title_fg": "#F3E9D2",
        "sub_fg": "#B5AA97",
    },
}


def _apply_click_through_styles(win: tk.Toplevel) -> None:
    """Apply click-through, non-focus-stealing, hidden-from-Alt-Tab Win32 extended styles."""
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


@dataclass
class _ActiveToast:
    toast_id: str
    window: tk.Toplevel
    outer: tk.Frame
    accent: tk.Frame
    body: tk.Frame
    top_row: tk.Frame
    badge_lbl: tk.Label
    meta_lbl: tk.Label
    title_lbl: tk.Label
    sub_lbl: tk.Label
    detail_lbl: tk.Label
    footer_lbl: tk.Label
    fade_start_at: float
    expire_at: float
    anchor_pos: tuple[int, int] | None
    anchor_rect: tuple[int, int, int, int] | None


def compute_toast_origin(
    position: str,
    toast_w: int,
    toast_h: int,
    monitor: dict[str, int],
    offset_y: int = 0,
    margin_x: int = 20,
    margin_y: int = 20,
    anchor_pos: tuple[int, int] | None = None,
    anchor_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """Compute clamped screen (x, y) for a toast relative to scanned region, cursor, or corner."""
    m_left = int(monitor["left"])
    m_top = int(monitor["top"])
    m_right = m_left + int(monitor["width"])
    m_bottom = m_top + int(monitor["height"])
    pad = 12

    if position == "near_scan" and anchor_rect is not None:
        r_left, r_top, r_w, r_h = anchor_rect
        gap = 14
        # Prefer right side of scanned region; flip to left side if overflowing monitor right edge
        if r_left + r_w + gap + toast_w <= m_right - pad:
            x = r_left + r_w + gap
        elif r_left - gap - toast_w >= m_left + pad:
            x = r_left - gap - toast_w
        else:
            # Fallback: align horizontally with region and place directly below/above it
            x = min(m_right - toast_w - pad, max(m_left + pad, r_left))
            if r_top + r_h + gap + toast_h + offset_y <= m_bottom - pad:
                y = r_top + r_h + gap + offset_y
            else:
                y = max(m_top + pad, r_top - gap - toast_h - offset_y)
            return int(x), int(y)

        y = min(m_bottom - toast_h - pad, max(m_top + pad, r_top + offset_y))
        return int(x), int(y)

    if position in ("cursor", "near_scan") and anchor_pos is not None:
        cx, cy = anchor_pos
        if cx + 22 + toast_w <= m_right - pad:
            x = cx + 22
        else:
            x = max(m_left + pad, cx - 22 - toast_w)
        y = min(m_bottom - toast_h - pad, max(m_top + pad, cy + 18 + offset_y))
        return int(x), int(y)

    if position == "top-left":
        return m_left + margin_x, m_top + margin_y + offset_y
    if position == "bottom-left":
        return m_left + margin_x, m_bottom - margin_y - toast_h - offset_y
    if position == "bottom-right":
        return m_right - margin_x - toast_w, m_bottom - margin_y - toast_h - offset_y
    return m_right - margin_x - toast_w, m_top + margin_y + offset_y


class ToastOverlayManager:
    """Manages stackable, fade-out click-through toast notifications on an existing tk.Tk root."""

    def __init__(self, master: tk.Misc, overlay_cfg: dict[str, Any]) -> None:
        self._master = master
        self._cfg = overlay_cfg
        self._inbox: queue.SimpleQueue[ToastMessage | str] = queue.SimpleQueue()
        self._toasts: list[_ActiveToast] = []
        self._closed = False
        self._tick()

    def push(self, msg: ToastMessage) -> None:
        """Thread-safe method to show or update a toast notification."""
        if not bool(self._cfg.get("enabled", True)):
            return
        self._inbox.put(msg)

    def clear_all(self) -> None:
        self._inbox.put("__CLEAR__")

    def close(self) -> None:
        self._closed = True
        self._destroy_all()

    def _destroy_all(self) -> None:
        for toast in self._toasts:
            try:
                toast.window.destroy()
            except Exception:
                pass
        self._toasts.clear()

    def _tick(self) -> None:
        if self._closed:
            return

        changed = False
        while True:
            try:
                item = self._inbox.get_nowait()
            except queue.Empty:
                break
            if item == "__CLEAR__":
                self._destroy_all()
                changed = True
            elif isinstance(item, ToastMessage):
                self._upsert_toast(item)
                changed = True

        now = time.monotonic()
        max_alpha = max(0.35, min(1.0, float(self._cfg.get("alpha", 0.92))))
        fade_s = max(0.05, float(self._cfg.get("fade_ms", 420)) / 1000.0)

        survivors: list[_ActiveToast] = []
        for toast in self._toasts:
            if now >= toast.expire_at:
                try:
                    toast.window.destroy()
                except Exception:
                    pass
                changed = True
                continue

            if now >= toast.fade_start_at:
                remaining = max(0.0, toast.expire_at - now)
                ratio = min(1.0, remaining / fade_s)
                try:
                    toast.window.attributes("-alpha", max(0.02, max_alpha * ratio))
                except Exception:
                    pass
            survivors.append(toast)

        self._toasts = survivors
        if changed and self._toasts:
            self._layout_toasts()

        try:
            self._master.after(30, self._tick)
        except Exception:
            pass

    def _upsert_toast(self, msg: ToastMessage) -> None:
        max_alpha = max(0.35, min(1.0, float(self._cfg.get("alpha", 0.92))))
        fade_s = max(0.05, float(self._cfg.get("fade_ms", 420)) / 1000.0)
        dur_s = max(0.6, float(msg.duration_ms) / 1000.0)
        now = time.monotonic()

        existing = next((t for t in self._toasts if t.toast_id == msg.toast_id), None)
        if existing is not None:
            self._style_toast(existing, msg, max_alpha)
            existing.fade_start_at = now + dur_s
            existing.expire_at = now + dur_s + fade_s
            if msg.anchor_pos is not None:
                existing.anchor_pos = msg.anchor_pos
            if msg.anchor_rect is not None:
                existing.anchor_rect = msg.anchor_rect
            self._layout_toasts()
            return

        max_toasts = max(1, int(self._cfg.get("max_toasts", 4)))
        while len(self._toasts) >= max_toasts:
            oldest = self._toasts.pop(0)
            try:
                oldest.window.destroy()
            except Exception:
                pass

        win = tk.Toplevel(self._master)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", max_alpha)

        outer = tk.Frame(win, padx=1, pady=1)
        outer.pack(fill=tk.BOTH, expand=True)

        inner = tk.Frame(outer)
        inner.pack(fill=tk.BOTH, expand=True)

        accent = tk.Frame(inner, width=5)
        accent.pack(side=tk.LEFT, fill=tk.Y)

        body = tk.Frame(inner, padx=12, pady=8)
        body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        top_row = tk.Frame(body)
        top_row.pack(fill=tk.X)

        badge_lbl = tk.Label(top_row, font=("Segoe UI", 8, "bold"), anchor="w")
        badge_lbl.pack(side=tk.LEFT)

        meta_lbl = tk.Label(top_row, font=("Segoe UI", 8), anchor="e")
        meta_lbl.pack(side=tk.RIGHT, padx=(12, 0))

        title_lbl = tk.Label(body, font=("Segoe UI", 11, "bold"), anchor="w")
        title_lbl.pack(fill=tk.X, pady=(2, 1))

        sub_lbl = tk.Label(body, font=("Segoe UI", 9), anchor="w", justify="left", wraplength=290)
        sub_lbl.pack(fill=tk.X)

        detail_lbl = tk.Label(body, font=("Segoe UI", 8), anchor="w", justify="left", wraplength=290)
        footer_lbl = tk.Label(body, font=("Segoe UI", 8), anchor="w")

        toast = _ActiveToast(
            toast_id=msg.toast_id,
            window=win,
            outer=outer,
            accent=accent,
            body=body,
            top_row=top_row,
            badge_lbl=badge_lbl,
            meta_lbl=meta_lbl,
            title_lbl=title_lbl,
            sub_lbl=sub_lbl,
            detail_lbl=detail_lbl,
            footer_lbl=footer_lbl,
            fade_start_at=now + dur_s,
            expire_at=now + dur_s + fade_s,
            anchor_pos=msg.anchor_pos,
            anchor_rect=msg.anchor_rect,
        )
        self._style_toast(toast, msg, max_alpha)
        self._toasts.append(toast)
        win.update_idletasks()
        _apply_click_through_styles(win)
        self._layout_toasts()

    def _style_toast(self, toast: _ActiveToast, msg: ToastMessage, max_alpha: float) -> None:
        theme = _THEMES.get(msg.kind, _THEMES["info"])
        bg = theme["bg"]

        toast.window.configure(bg=theme["border"])
        toast.window.attributes("-alpha", max_alpha)
        toast.outer.configure(bg=theme["border"])
        toast.accent.configure(bg=theme["accent"])
        toast.body.configure(bg=bg)
        toast.top_row.configure(bg=bg)

        toast.badge_lbl.configure(text=theme["badge_text"], bg=bg, fg=theme["badge_fg"])
        toast.meta_lbl.configure(text=msg.meta, bg=bg, fg="#9CA3AF")
        toast.title_lbl.configure(text=msg.title, bg=bg, fg=theme["title_fg"])
        toast.sub_lbl.configure(text=msg.subtitle, bg=bg, fg=theme["sub_fg"])

        if msg.detail:
            toast.detail_lbl.configure(text=msg.detail, bg=bg, fg="#D1D5DB")
            if not toast.detail_lbl.winfo_ismapped():
                toast.detail_lbl.pack(fill=tk.X, pady=(2, 0))
        elif toast.detail_lbl.winfo_ismapped():
            toast.detail_lbl.pack_forget()

        if msg.footer:
            toast.footer_lbl.configure(text=msg.footer, bg=bg, fg="#BFA26F")
            if not toast.footer_lbl.winfo_ismapped():
                toast.footer_lbl.pack(fill=tk.X, pady=(4, 0))
        elif toast.footer_lbl.winfo_ismapped():
            toast.footer_lbl.pack_forget()

        toast.window.update_idletasks()
        _apply_click_through_styles(toast.window)

    def _layout_toasts(self) -> None:
        if not self._toasts:
            return

        try:
            monitors = get_monitors()
        except Exception:
            monitors = [
                {
                    "left": 0,
                    "top": 0,
                    "width": self._master.winfo_screenwidth(),
                    "height": self._master.winfo_screenheight(),
                }
            ]

        pos = str(self._cfg.get("position", "near_scan")).lower()
        mx = int(self._cfg.get("margin_x", 20))
        my = int(self._cfg.get("margin_y", 20))
        gap = 10

        latest = self._toasts[-1]
        if pos == "near_scan" and latest.anchor_rect is not None:
            rl, rt, rw, rh = latest.anchor_rect
            _, mon = find_monitor_for_point(monitors, rl + rw // 2, rt + rh // 2)
        elif pos in ("cursor", "near_scan") and latest.anchor_pos is not None:
            ax, ay = latest.anchor_pos
            _, mon = find_monitor_for_point(monitors, ax, ay)
        else:
            mon = monitors[1] if len(monitors) > 1 else monitors[0]

        offset_y = 0
        # Newest toast sits closest to the scanned region / anchor
        for toast in reversed(self._toasts):
            toast.window.update_idletasks()
            w = max(280, toast.window.winfo_reqwidth())
            h = toast.window.winfo_reqheight()

            x, y = compute_toast_origin(
                position=pos,
                toast_w=w,
                toast_h=h,
                monitor=mon,
                offset_y=offset_y,
                margin_x=mx,
                margin_y=my,
                anchor_pos=toast.anchor_pos,
                anchor_rect=toast.anchor_rect,
            )
            toast.window.geometry(f"{w}x{h}{int(x):+d}{int(y):+d}")
            offset_y += h + gap
