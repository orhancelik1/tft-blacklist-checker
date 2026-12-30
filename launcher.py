"""PoE 2 dark-gold Desktop Launcher GUI with dark Windows title bar, region picker, and auto-updater."""

from __future__ import annotations

import ctypes
import queue
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any

from overlay import ToastMessage, ToastOverlayManager
from paths import icon_path
from region_selector import RegionSelectorDialog, show_region_highlight
from service import HistoryEntry, OverlayService
from tray import SystemTrayController
from updater import UpdateInfo
from version import __version__
from window_match import is_running_as_admin

_POS_OPTIONS: list[tuple[str, str]] = [
    ("Near Scan Region", "near_scan"),
    ("Near Cursor", "cursor"),
    ("Top Right", "top-right"),
    ("Top Left", "top-left"),
    ("Bottom Right", "bottom-right"),
    ("Bottom Left", "bottom-left"),
]

_PLACEHOLDER_TEXT = "Enter AccountName#1234 and press Enter..."


def _enable_dark_title_bar(root: tk.Tk) -> None:
    """Apply Windows 10/11 immersive dark title bar via DwmSetWindowAttribute."""
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetParent.restype = ctypes.c_void_p
        dwmapi.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        hwnd = user32.GetParent(root.winfo_id())
        if not hwnd:
            hwnd = root.winfo_id()
        dark_val = ctypes.c_int(1)
        # Try Windows 11 / 10 20H1+ attribute 20, then legacy attribute 19
        for attr in (20, 19):
            hr = dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
            )
            if hr == 0:
                break
    except Exception:
        pass


def _attach_hover(widget: tk.Widget, normal_bg: str, hover_bg: str) -> None:
    def _on_enter(_e: tk.Event) -> None:
        if str(widget.cget("state")) != "disabled":
            widget.configure(bg=hover_bg)

    def _on_leave(_e: tk.Event) -> None:
        widget.configure(bg=normal_bg)

    widget.bind("<Enter>", _on_enter, add="+")
    widget.bind("<Leave>", _on_leave, add="+")


class LauncherApp:
    """Single-Tk desktop launcher window with visual region picker, live settings, and history."""

    def __init__(
        self,
        cfg: dict[str, Any],
        config_path: Path,
        dpi_mode: str,
        start_minimized: bool = False,
        enable_tray: bool = True,
    ) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.dpi_mode = dpi_mode

        self._ui_queue: queue.SimpleQueue[tuple[str, dict[str, Any]]] = queue.SimpleQueue()
        self._selector_open = False
        self._tray_hint_shown = False
        self._quitting = False
        self._pending_update: UpdateInfo | None = None
        self._placeholder_active = True

        self.root = tk.Tk()
        self.root.title(f"TFT Blacklist Checker v{__version__}")
        self.root.geometry("640x760")
        self.root.minsize(590, 680)
        self.root.configure(bg="#0E0D0B")

        ico = icon_path()
        if ico.exists():
            try:
                self.root.iconbitmap(default=str(ico))
            except Exception:
                pass

        self.toast_manager = ToastOverlayManager(self.root, cfg["overlay"])
        self.service = OverlayService(
            cfg=cfg,
            config_path=config_path,
            toast_manager=self.toast_manager,
            on_event=self._enqueue_service_event,
        )

        self.tray: SystemTrayController | None = None
        if enable_tray:
            tray = SystemTrayController(
                ico_path=ico,
                on_open=lambda: self._enqueue_service_event("tray_open", {}),
                on_select_region=lambda: self._enqueue_service_event("request_select_region", {}),
                on_toggle_pause=lambda: self._enqueue_service_event("tray_toggle_pause", {}),
                on_toggle_auto=self.service.toggle_auto_right_click,
                on_test_toast=self.service.send_test_toasts,
                on_quit=lambda: self._enqueue_service_event("tray_quit", {}),
                is_paused=lambda: self.service.is_paused,
                is_auto_enabled=lambda: bool(self.cfg["trigger"].get("auto_right_click", True)),
            )
            if tray.start():
                self.tray = tray

        self._build_styles()
        self._build_ui()
        self._refresh_region_summary()
        _enable_dark_title_bar(self.root)

        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        if start_minimized and self.tray is not None:
            self.root.withdraw()
        self.service.start(async_ocr_load=True)
        self.root.after(60, self._drain_events)

    def _enqueue_service_event(self, event_type: str, payload: dict[str, Any]) -> None:
        self._ui_queue.put((event_type, payload))

    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        fg = "#F3E9D2"
        gold = "#D4B475"
        input_bg = "#211E19"
        input_hover = "#2A251F"

        # Style dropdown popup listbox for dark Combobox
        self.root.option_add("*TCombobox*Listbox.background", "#1C1915")
        self.root.option_add("*TCombobox*Listbox.foreground", fg)
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#3A3022")
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))

        style.configure(
            "Dark.TCombobox",
            fieldbackground=input_bg,
            background=input_bg,
            foreground=fg,
            arrowcolor=gold,
            bordercolor="#453B2D",
            darkcolor="#2B251D",
            lightcolor="#2B251D",
            insertcolor=gold,
            padding=(8, 4),
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", input_bg), ("active", input_hover), ("focus", input_bg)],
            background=[("readonly", input_bg), ("active", input_hover)],
            foreground=[("readonly", fg), ("focus", fg), ("disabled", "#777067")],
            selectbackground=[("readonly", input_bg), ("focus", input_bg)],
            selectforeground=[("readonly", fg), ("focus", fg)],
            bordercolor=[("focus", gold), ("hover", "#6B5A42")],
            arrowcolor=[("active", "#F5D99B")],
        )

        # Flat borderless dark Treeview
        style.layout("Dark.Treeview", [("Dark.Treeview.treearea", {"sticky": "nswe"})])
        style.configure(
            "Dark.Treeview",
            background="#13110E",
            foreground=fg,
            fieldbackground="#13110E",
            borderwidth=0,
            relief="flat",
            rowheight=28,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background="#1E1B16",
            foreground=gold,
            relief="flat",
            borderwidth=0,
            padding=(6, 5),
            font=("Segoe UI", 8, "bold"),
        )
        style.map(
            "Dark.Treeview.Heading",
            background=[("active", "#28231D")],
        )
        style.map(
            "Dark.Treeview",
            background=[("selected", "#352C20")],
            foreground=[("selected", "#FFFFFF")],
        )

        # Dark minimal vertical scrollbar
        style.configure(
            "Dark.Vertical.TScrollbar",
            background="#2F2A23",
            troughcolor="#13110E",
            bordercolor="#13110E",
            darkcolor="#2F2A23",
            lightcolor="#2F2A23",
            arrowcolor="#A69B8A",
            relief="flat",
            gripcount=0,
        )
        style.map(
            "Dark.Vertical.TScrollbar",
            background=[("active", "#4A4033"), ("pressed", "#6B5A42")],
            arrowcolor=[("active", gold)],
        )

        style.configure(
            "Gold.Horizontal.TProgressbar",
            troughcolor="#221E19",
            background="#C8A86B",
            bordercolor="#2F2921",
            lightcolor="#D9B97A",
            darkcolor="#A67C37",
            thickness=6,
        )

    def _build_ui(self) -> None:
        bg = "#0E0D0B"
        card = "#171512"
        border = "#2E2820"
        fg = "#F3E9D2"
        muted = "#9E9484"
        gold = "#D4B475"

        container = tk.Frame(self.root, bg=bg, padx=16, pady=14)
        container.pack(fill=tk.BOTH, expand=True)

        # --- Pin Footer FIRST at bottom so it can NEVER be clipped ---
        footer_bar = tk.Frame(container, bg=bg)
        footer_bar.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))

        self._footer_var = tk.StringVar(value=f"DPI: {self.dpi_mode}  •  Ready")
        tk.Label(
            footer_bar,
            textvariable=self._footer_var,
            bg=bg,
            fg=muted,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        quit_btn = tk.Button(
            footer_bar,
            text="Quit",
            command=self.quit_app,
            bg="#3B1C1C",
            fg="#FECACA",
            activebackground="#552525",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
            font=("Segoe UI", 8, "bold"),
        )
        quit_btn.pack(side=tk.RIGHT)
        _attach_hover(quit_btn, "#3B1C1C", "#522323")

        upd_chk_btn = tk.Button(
            footer_bar,
            text="Check Updates",
            command=self._manual_check_updates,
            bg="#231F1A",
            fg=fg,
            activebackground="#322C24",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
            font=("Segoe UI", 8),
        )
        upd_chk_btn.pack(side=tk.RIGHT, padx=(0, 6))
        _attach_hover(upd_chk_btn, "#231F1A", "#322C24")

        # --- Header ---
        header = tk.Frame(container, bg=bg)
        header.pack(fill=tk.X, pady=(0, 10))
        self._header_widget = header

        title_col = tk.Frame(header, bg=bg)
        title_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

        title_line = tk.Frame(title_col, bg=bg)
        title_line.pack(fill=tk.X)

        tk.Label(
            title_line,
            text="TFT BLACKLIST CHECKER",
            bg=bg,
            fg=gold,
            font=("Segoe UI", 14, "bold"),
            anchor="w",
        ).pack(side=tk.LEFT)

        tk.Label(
            title_line,
            text=f"v{__version__}",
            bg="#221E18",
            fg="#C8B79B",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=1,
        ).pack(side=tk.LEFT, padx=(8, 0), pady=(2, 0))

        status_line = tk.Frame(title_col, bg=bg)
        status_line.pack(fill=tk.X, pady=(2, 0))

        self._status_dot = tk.Canvas(status_line, width=8, height=8, bg=bg, highlightthickness=0)
        self._status_dot_id = self._status_dot.create_oval(0, 0, 8, 8, fill="#F59E0B", outline="")
        self._status_dot.pack(side=tk.LEFT, padx=(0, 6), pady=(2, 0))

        self._ocr_status_var = tk.StringVar(value="Loading local CPU OCR model...")
        self._ocr_status_lbl = tk.Label(
            status_line,
            textvariable=self._ocr_status_var,
            bg=bg,
            fg="#F59E0B",
            font=("Segoe UI", 8),
            anchor="w",
        )
        self._ocr_status_lbl.pack(side=tk.LEFT, fill=tk.X)

        self._ocr_progress = ttk.Progressbar(
            title_col,
            mode="determinate",
            maximum=100,
            style="Gold.Horizontal.TProgressbar",
        )

        btn_col = tk.Frame(header, bg=bg)
        btn_col.pack(side=tk.RIGHT, anchor="n", pady=(2, 0))

        self._pause_btn = tk.Button(
            btn_col,
            text="● ACTIVE",
            command=self._toggle_pause,
            bg="#19422A",
            fg="#BBF7D0",
            activebackground="#225938",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
        )
        self._pause_btn.pack(side=tk.LEFT, padx=(0, 6))

        test_btn = tk.Button(
            btn_col,
            text="Test Toast",
            command=self.service.send_test_toasts,
            bg="#24201A",
            fg=fg,
            activebackground="#342E25",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=11,
            pady=6,
            cursor="hand2",
            font=("Segoe UI", 9),
        )
        test_btn.pack(side=tk.LEFT)
        _attach_hover(test_btn, "#24201A", "#342E25")

        # --- Auto-Update Banner (hidden until a newer GitHub release is found) ---
        self._update_banner = tk.Frame(
            container,
            bg="#15281C",
            highlightbackground="#2E7D4A",
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        upd_top = tk.Frame(self._update_banner, bg="#15281C")
        upd_top.pack(fill=tk.X)

        self._update_var = tk.StringVar(value="")
        tk.Label(
            upd_top,
            textvariable=self._update_var,
            bg="#15281C",
            fg="#D1FAE5",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        self._update_btn = tk.Button(
            upd_top,
            text="Download & Install Update",
            command=self._start_update_install,
            bg="#22C55E",
            fg="#09150E",
            activebackground="#4ADE80",
            activeforeground="#09150E",
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
            font=("Segoe UI", 8, "bold"),
        )
        self._update_btn.pack(side=tk.RIGHT)

        self._update_progress = ttk.Progressbar(
            self._update_banner,
            mode="determinate",
            maximum=100,
            style="Gold.Horizontal.TProgressbar",
        )

        # Subtle dismissible Admin tip when running standard
        if not is_running_as_admin():
            adm = tk.Frame(
                container, bg="#1F1911", highlightbackground="#524124", highlightthickness=1
            )
            adm.pack(fill=tk.X, pady=(0, 10))
            tk.Label(
                adm,
                text="Tip: If PoE 2 runs as Administrator, run TFT Blacklist Checker as Administrator too.",
                bg="#1F1911",
                fg="#D9BE82",
                font=("Segoe UI", 8),
                padx=10,
                pady=4,
                anchor="w",
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)
            close_adm = tk.Button(
                adm,
                text="✕",
                command=adm.pack_forget,
                bg="#1F1911",
                fg="#9E8B63",
                activebackground="#2E2518",
                activeforeground="#F3E9D2",
                relief="flat",
                padx=6,
                pady=2,
                cursor="hand2",
                font=("Segoe UI", 8),
            )
            close_adm.pack(side=tk.RIGHT)

        # --- Region Selection Card ---
        reg_card = tk.Frame(
            container, bg=card, highlightbackground=border, highlightthickness=1, padx=14, pady=11
        )
        reg_card.pack(fill=tk.X, pady=(0, 10))

        reg_top = tk.Frame(reg_card, bg=card)
        reg_top.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            reg_top,
            text="OCR CAPTURE REGION",
            bg=card,
            fg=gold,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT)

        self._mode_var = tk.StringVar(value=self.cfg["capture"]["mode"])
        mode_frame = tk.Frame(reg_top, bg=card)
        mode_frame.pack(side=tk.RIGHT)

        for label, value in (("Selected Region", "fixed"), ("Around Cursor", "cursor")):
            tk.Radiobutton(
                mode_frame,
                text=label,
                variable=self._mode_var,
                value=value,
                command=self._on_mode_change,
                bg=card,
                fg=fg,
                selectcolor="#2A241C",
                activebackground=card,
                activeforeground=gold,
                font=("Segoe UI", 9),
                cursor="hand2",
            ).pack(side=tk.LEFT, padx=(10, 0))

        reg_btns = tk.Frame(reg_card, bg=card)
        reg_btns.pack(fill=tk.X, pady=(0, 7))

        sel_btn = tk.Button(
            reg_btns,
            text="Select Capture Region (Drag)",
            command=self.open_region_selector,
            bg="#B5893E",
            fg="#11100E",
            activebackground="#CFA253",
            activeforeground="#11100E",
            relief="flat",
            padx=14,
            pady=7,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
        )
        sel_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        _attach_hover(sel_btn, "#B5893E", "#CA9C4D")

        show_btn = tk.Button(
            reg_btns,
            text="Show Region (2s)",
            command=self._preview_current_region,
            bg="#26221C",
            fg=fg,
            activebackground="#363027",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=12,
            pady=7,
            cursor="hand2",
            font=("Segoe UI", 9),
        )
        show_btn.pack(side=tk.LEFT)
        _attach_hover(show_btn, "#26221C", "#363027")

        self._region_info_var = tk.StringVar(value="")
        tk.Label(
            reg_card,
            textvariable=self._region_info_var,
            bg=card,
            fg=muted,
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        ).pack(fill=tk.X)

        self._preview_ocr_var = tk.StringVar(value="")
        self._preview_ocr_lbl = tk.Label(
            reg_card,
            textvariable=self._preview_ocr_var,
            bg=card,
            fg="#4ADE80",
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        )

        # --- Quick Settings Card ---
        cfg_card = tk.Frame(
            container, bg=card, highlightbackground=border, highlightthickness=1, padx=14, pady=11
        )
        cfg_card.pack(fill=tk.X, pady=(0, 10))

        tk.Label(
            cfg_card,
            text="QUICK SETTINGS",
            bg=card,
            fg=gold,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        checks_grid = tk.Frame(cfg_card, bg=card)
        checks_grid.pack(fill=tk.X)
        checks_grid.columnconfigure(0, weight=1)
        checks_grid.columnconfigure(1, weight=1)

        self._auto_rc_var = tk.BooleanVar(
            value=bool(self.cfg["trigger"].get("auto_right_click", True))
        )
        self._copy_cmd_var = tk.BooleanVar(
            value=bool(self.cfg["clipboard"].get("copy_discord_cmd", True))
        )
        self._audio_bl_var = tk.BooleanVar(value=bool(self.cfg["audio"].get("enabled", True)))
        self._debug_var = tk.BooleanVar(value=bool(self.cfg["debug"].get("save_images", False)))
        self._close_tray_var = tk.BooleanVar(
            value=bool(self.cfg.get("launcher", {}).get("close_to_tray", True))
        )

        cb_opts = {
            "bg": card,
            "fg": fg,
            "selectcolor": "#26211A",
            "activebackground": card,
            "activeforeground": gold,
            "font": ("Segoe UI", 9),
            "anchor": "w",
            "cursor": "hand2",
        }
        tk.Checkbutton(
            checks_grid,
            text="Auto-Check on Right-Click (PoE 2)",
            variable=self._auto_rc_var,
            command=lambda: self.service.set_auto_right_click(self._auto_rc_var.get()),
            **cb_opts,
        ).grid(row=0, column=0, sticky="w", padx=(0, 12), pady=2)

        tk.Checkbutton(
            checks_grid,
            text="Copy !blacklist to Clipboard",
            variable=self._copy_cmd_var,
            command=lambda: self.service.set_copy_discord_cmd(self._copy_cmd_var.get()),
            **cb_opts,
        ).grid(row=0, column=1, sticky="w", pady=2)

        tk.Checkbutton(
            checks_grid,
            text="Alert Sound on Blacklisted",
            variable=self._audio_bl_var,
            command=lambda: self.service.set_audio_settings(
                self._audio_bl_var.get(),
                bool(self.cfg["audio"].get("only_on_blacklisted", True)),
            ),
            **cb_opts,
        ).grid(row=1, column=0, sticky="w", padx=(0, 12), pady=2)

        tk.Checkbutton(
            checks_grid,
            text="Save Debug Crops (debug/)",
            variable=self._debug_var,
            command=lambda: self.service.set_debug_save(self._debug_var.get()),
            **cb_opts,
        ).grid(row=1, column=1, sticky="w", pady=2)

        tk.Checkbutton(
            checks_grid,
            text="Minimize to System Tray on Close",
            variable=self._close_tray_var,
            command=self._on_close_tray_change,
            **cb_opts,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=2)

        pos_row = tk.Frame(cfg_card, bg=card)
        pos_row.pack(fill=tk.X, pady=(8, 6))

        tk.Label(
            pos_row,
            text="Toast Position:",
            bg=card,
            fg=muted,
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT, padx=(0, 8))

        cur_pos = str(self.cfg["overlay"].get("position", "near_scan"))
        cur_label = next((lbl for lbl, val in _POS_OPTIONS if val == cur_pos), _POS_OPTIONS[0][0])
        self._pos_var = tk.StringVar(value=cur_label)
        pos_combo = ttk.Combobox(
            pos_row,
            textvariable=self._pos_var,
            values=[lbl for lbl, _ in _POS_OPTIONS],
            state="readonly",
            width=22,
            style="Dark.TCombobox",
            font=("Segoe UI", 9),
        )
        pos_combo.pack(side=tk.LEFT)
        pos_combo.bind("<<ComboboxSelected>>", self._on_pos_change)

        # Hotkey badges row
        hk = self.cfg["hotkeys"]
        hk_row = tk.Frame(cfg_card, bg=card)
        hk_row.pack(fill=tk.X, pady=(2, 0))
        for key_txt, desc in (
            (hk["manual_scan"], "Scan"),
            (hk["copy_last"], "Copy"),
            (hk["toggle_auto"], "Auto"),
            (hk["clear_cache"], "Cache"),
            (hk.get("select_region", "Ctrl+Shift+R"), "Region"),
        ):
            chip = tk.Frame(hk_row, bg="#242019", highlightbackground="#3B3328", highlightthickness=1)
            chip.pack(side=tk.LEFT, padx=(0, 6))
            tk.Label(
                chip, text=key_txt, bg="#242019", fg=gold, font=("Segoe UI", 7, "bold"), padx=4, pady=1
            ).pack(side=tk.LEFT)
            tk.Label(
                chip, text=desc, bg="#1B1814", fg=muted, font=("Segoe UI", 7), padx=4, pady=1
            ).pack(side=tk.LEFT)

        # --- Manual Lookup Bar ---
        manual_card = tk.Frame(
            container, bg=card, highlightbackground=border, highlightthickness=1, padx=14, pady=9
        )
        manual_card.pack(fill=tk.X, pady=(0, 10))

        tk.Label(
            manual_card,
            text="MANUAL CHECK:",
            bg=card,
            fg=gold,
            font=("Segoe UI", 8, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 10))

        entry_wrap = tk.Frame(
            manual_card, bg="#211E19", highlightbackground="#3D3428", highlightthickness=1
        )
        entry_wrap.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        self._manual_entry_var = tk.StringVar(value=_PLACEHOLDER_TEXT)
        self._manual_entry = tk.Entry(
            entry_wrap,
            textvariable=self._manual_entry_var,
            bg="#211E19",
            fg="#7A7164",
            insertbackground=gold,
            relief="flat",
            bd=0,
            font=("Segoe UI", 9),
        )
        self._manual_entry.pack(fill=tk.X, padx=8, pady=5)
        self._manual_entry.bind("<FocusIn>", lambda _e: self._on_entry_focus_in(entry_wrap))
        self._manual_entry.bind("<FocusOut>", lambda _e: self._on_entry_focus_out(entry_wrap))
        self._manual_entry.bind("<Return>", lambda _e: self._run_manual_query())

        check_btn = tk.Button(
            manual_card,
            text="Check",
            command=self._run_manual_query,
            bg="#235738",
            fg="#ECFDF5",
            activebackground="#2E7048",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
        )
        check_btn.pack(side=tk.LEFT)
        _attach_hover(check_btn, "#235738", "#2E7048")

        # --- Recent Checks History ---
        hist_card = tk.Frame(
            container, bg=card, highlightbackground=border, highlightthickness=1, padx=14, pady=10
        )
        hist_card.pack(fill=tk.BOTH, expand=True)

        hist_top = tk.Frame(hist_card, bg=card)
        hist_top.pack(fill=tk.X, pady=(0, 7))

        tk.Label(
            hist_top,
            text="RECENT CHECKS",
            bg=card,
            fg=gold,
            font=("Segoe UI", 8, "bold"),
        ).pack(side=tk.LEFT)

        tk.Label(
            hist_top,
            text="  (double-click row to copy !blacklist)",
            bg=card,
            fg="#7B7265",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT)

        self._cache_btn_var = tk.StringVar(value="Clear Cache (0)")
        cache_btn = tk.Button(
            hist_top,
            textvariable=self._cache_btn_var,
            command=self.service.clear_cache,
            bg="#26221C",
            fg=fg,
            activebackground="#363027",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=9,
            pady=2,
            cursor="hand2",
            font=("Segoe UI", 8),
        )
        cache_btn.pack(side=tk.RIGHT)
        _attach_hover(cache_btn, "#26221C", "#363027")

        tree_frame = tk.Frame(
            hist_card, bg="#13110E", highlightbackground="#29231B", highlightthickness=1
        )
        tree_frame.pack(fill=tk.BOTH, expand=True)

        cols = ("time", "tag", "status", "linked", "detail")
        tree = ttk.Treeview(
            tree_frame,
            columns=cols,
            show="headings",
            selectmode="browse",
            style="Dark.Treeview",
        )
        tree.heading("time", text="Time")
        tree.heading("tag", text="Account")
        tree.heading("status", text="Status")
        tree.heading("linked", text="Discord")
        tree.heading("detail", text="Details")
        tree.column("time", width=62, anchor="center", stretch=False)
        tree.column("tag", width=150, anchor="w", stretch=False)
        tree.column("status", width=98, anchor="center", stretch=False)
        tree.column("linked", width=84, anchor="center", stretch=False)
        tree.column("detail", width=165, anchor="w", stretch=True)

        tree.tag_configure("blacklisted", foreground="#FCA5A5", background="#2A1214")
        tree.tag_configure("clean_linked", foreground="#86EFAC")
        tree.tag_configure("clean_unlinked", foreground="#FDE68A")
        tree.tag_configure("clean", foreground="#86EFAC")
        tree.tag_configure("error", foreground="#FDBA74")
        tree.tag_configure("rate_limited", foreground="#FDBA74")

        scroll = ttk.Scrollbar(
            tree_frame, orient="vertical", command=tree.yview, style="Dark.Vertical.TScrollbar"
        )
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.bind("<Double-1>", self._on_history_double_click)
        self._tree = tree

    def _on_entry_focus_in(self, wrap: tk.Frame) -> None:
        wrap.configure(highlightbackground="#C8A86B")
        if self._placeholder_active:
            self._placeholder_active = False
            self._manual_entry_var.set("")
            self._manual_entry.configure(fg="#F3E9D2")

    def _on_entry_focus_out(self, wrap: tk.Frame) -> None:
        wrap.configure(highlightbackground="#3D3428")
        if not self._manual_entry_var.get().strip():
            self._placeholder_active = True
            self._manual_entry_var.set(_PLACEHOLDER_TEXT)
            self._manual_entry.configure(fg="#7A7164")

    def _toggle_pause(self) -> None:
        paused = not self.service.is_paused
        self.service.set_paused(paused)
        if paused:
            self._pause_btn.configure(text="● PAUSED", bg="#5A2520", fg="#FEE2E2")
            self._footer_var.set("Monitoring paused.")
        else:
            self._pause_btn.configure(text="● ACTIVE", bg="#19422A", fg="#BBF7D0")
            hk = self.cfg["hotkeys"]["manual_scan"]
            self._footer_var.set(f"Monitoring active — right-click in PoE 2 or press {hk}.")
        if self.tray is not None:
            self.tray.refresh()

    def _on_close_tray_change(self) -> None:
        self.cfg.setdefault("launcher", {})["close_to_tray"] = bool(self._close_tray_var.get())
        self.service.save_current_config()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def _on_mode_change(self) -> None:
        self.service.set_capture_mode(self._mode_var.get())
        self._refresh_region_summary()

    def _on_pos_change(self, _event: tk.Event) -> None:
        selected = self._pos_var.get()
        pos_val = next((val for lbl, val in _POS_OPTIONS if lbl == selected), "near_scan")
        self.service.set_overlay_position(pos_val)
        self.root.focus_set()

    def _refresh_region_summary(self) -> None:
        cap = self.cfg["capture"]
        mode = cap["mode"]
        self._mode_var.set(mode)
        if mode == "fixed":
            f = cap["fixed_region"]
            configured = bool(cap.get("region_configured", False))
            prefix = "Selected Region" if configured else "Selected Region (not configured yet)"
            self._region_info_var.set(
                f"{prefix}: ({f['left']}, {f['top']})  •  {f['width']} x {f['height']} px"
            )
        else:
            c = cap["cursor_region"]
            self._region_info_var.set(
                f"Around Cursor Mode: scans {c['width']} x {c['height']} px box around mouse"
            )

    def _set_preview_ocr_note(self, text: str, color: str) -> None:
        self._preview_ocr_var.set(text)
        self._preview_ocr_lbl.configure(fg=color)
        if text:
            self._preview_ocr_lbl.pack(fill=tk.X, pady=(4, 0))
        else:
            self._preview_ocr_lbl.pack_forget()

    def open_region_selector(self) -> None:
        if self._selector_open:
            return
        self._selector_open = True
        self.service.mouse_trigger.paused = True
        self.root.withdraw()
        self.root.after(150, self._launch_selector_window)

    def _launch_selector_window(self) -> None:
        RegionSelectorDialog(
            master=self.root,
            on_selected=self._on_region_selected,
            on_cancel=self._on_region_cancelled,
        )

    def _restore_after_selector(self) -> None:
        self._selector_open = False
        self.service.mouse_trigger.paused = self.service.is_paused
        self.root.deiconify()
        self.root.lift()

    def _on_region_selected(self, region: dict[str, int]) -> None:
        self.service.update_fixed_region(region, switch_to_fixed=True)
        self._refresh_region_summary()
        self._set_preview_ocr_note("Region saved — running quick OCR test...", "#F59E0B")
        self._footer_var.set(
            f"Saved OCR region: ({region['left']}, {region['top']}) {region['width']}x{region['height']} px"
        )
        self.service.test_region_ocr_async(region)
        self._restore_after_selector()
        show_region_highlight(self.root, region, duration_ms=1800)

    def _on_region_cancelled(self) -> None:
        self._footer_var.set("Region selection cancelled.")
        self._restore_after_selector()

    def _preview_current_region(self) -> None:
        cap = self.cfg["capture"]
        if cap["mode"] == "fixed":
            show_region_highlight(self.root, cap["fixed_region"], duration_ms=2200)
        else:
            self._footer_var.set(
                "Currently in Around Cursor mode — click 'Select Capture Region' to define a fixed area."
            )

    def _run_manual_query(self) -> None:
        if self._placeholder_active:
            return
        tag = self._manual_entry_var.get().strip()
        if not tag:
            return
        self._manual_entry_var.set("")
        self._footer_var.set(f"Querying TFT API for {tag}...")
        self.service.check_tag_async(tag, bypass_cache=False)

    def _on_history_double_click(self, _event: tk.Event) -> None:
        sel = self._tree.selection()
        if not sel:
            return
        vals = self._tree.item(sel[0], "values")
        if len(vals) >= 2 and vals[1]:
            cmd = self.service.copy_tag_command(str(vals[1]), notify=True)
            self._footer_var.set(f"Copied to clipboard: {cmd}")

    def _manual_check_updates(self) -> None:
        self._footer_var.set("Checking GitHub Releases for updates...")
        self.service.check_updates_async(silent_if_latest=False)

    def _start_update_install(self) -> None:
        if self._pending_update is None:
            return
        self._update_btn.configure(state=tk.DISABLED, text="Downloading...")
        self._update_progress.pack(fill=tk.X, pady=(6, 0))
        self._update_progress["value"] = 0
        self.service.install_update_async(self._pending_update)

    def _drain_events(self) -> None:
        while True:
            try:
                ev_type, data = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            if ev_type == "ocr_loading":
                self._status_dot.itemconfig(self._status_dot_id, fill="#F59E0B")
                self._ocr_status_var.set(str(data.get("message", "Loading OCR model...")))
                self._ocr_status_lbl.configure(fg="#F59E0B")
            elif ev_type == "ocr_progress":
                self._status_dot.itemconfig(self._status_dot_id, fill="#F59E0B")
                self._ocr_status_var.set(str(data.get("message", "Downloading OCR models...")))
                self._ocr_status_lbl.configure(fg="#F59E0B")
                self._ocr_progress.pack(fill=tk.X, pady=(4, 0))
                self._ocr_progress["value"] = max(
                    0, min(100, int(float(data.get("progress", 0.0)) * 100))
                )
            elif ev_type == "ocr_ready":
                # Always unpack unconditionally (avoids stale bar when progress & ready arrive in same tick)
                self._ocr_progress.pack_forget()
                self._status_dot.itemconfig(self._status_dot_id, fill="#4ADE80")
                self._ocr_status_var.set(f"Ready  •  {data.get('engine_name', 'OCR')}")
                self._ocr_status_lbl.configure(fg="#86EFAC")
            elif ev_type == "ocr_failed":
                self._ocr_progress.pack_forget()
                self._status_dot.itemconfig(self._status_dot_id, fill="#EF4444")
                self._ocr_status_var.set(f"OCR Error: {data.get('error', '')}")
                self._ocr_status_lbl.configure(fg="#FCA5A5")
            elif ev_type == "update_available":
                info: UpdateInfo = data["info"]
                self._pending_update = info
                size_mb = (
                    f" ({info.installer_size / (1024 * 1024):.1f} MB)"
                    if info.installer_size > 0
                    else ""
                )
                self._update_var.set(f"Update available: v{info.latest_version}{size_mb}")
                self._update_btn.configure(state=tk.NORMAL, text="Download & Install Update")
                self._update_banner.pack(fill=tk.X, pady=(0, 10), after=self._header_widget)
                self._footer_var.set(f"New release v{info.latest_version} available on GitHub.")
            elif ev_type == "update_up_to_date":
                self._footer_var.set(f"You are on the latest version (v{__version__}).")
            elif ev_type == "update_progress":
                self._update_var.set(str(data.get("message", "Downloading update...")))
                self._update_progress["value"] = max(
                    0, min(100, int(float(data.get("progress", 0.0)) * 100))
                )
            elif ev_type == "update_launching":
                self._update_var.set(f"Installing v{data.get('version', '')} — restarting...")
                self.root.after(250, self.quit_app)
            elif ev_type == "update_error":
                self._update_btn.configure(state=tk.NORMAL, text="Retry Update")
                self._update_progress.pack_forget()
                self._footer_var.set(f"Update error: {data.get('error', '')}")
            elif ev_type == "config_changed":
                self._auto_rc_var.set(bool(self.cfg["trigger"].get("auto_right_click", True)))
                self._copy_cmd_var.set(bool(self.cfg["clipboard"].get("copy_discord_cmd", True)))
                self._audio_bl_var.set(bool(self.cfg["audio"].get("enabled", True)))
                self._debug_var.set(bool(self.cfg["debug"].get("save_images", False)))
                self._refresh_region_summary()
                if self.tray is not None:
                    self.tray.refresh()
            elif ev_type == "tray_open":
                self.show_window()
            elif ev_type == "tray_toggle_pause":
                self._toggle_pause()
            elif ev_type == "tray_quit":
                self.quit_app()
            elif ev_type == "cache_cleared":
                self._cache_btn_var.set("Clear Cache (0)")
                self._footer_var.set(f"Cache cleared ({data.get('removed', 0)} entry(s)).")
            elif ev_type == "request_select_region":
                self.open_region_selector()
            elif ev_type == "region_preview":
                tags = data.get("tags", ())
                raw_lines = data.get("raw_lines", ())
                if tags:
                    self._set_preview_ocr_note(f"Test OCR OK: {', '.join(tags)}", "#4ADE80")
                elif raw_lines:
                    sample = " | ".join(raw_lines)[:75]
                    self._set_preview_ocr_note(
                        f"Region saved (no #tag visible; read: {sample})", "#D4B475"
                    )
                else:
                    note = data.get("note", "Region saved — ready for right-click or manual scan.")
                    self._set_preview_ocr_note(str(note), "#9E9484")
            elif ev_type == "lookup_result":
                entry: HistoryEntry = data["entry"]
                badge = {
                    "blacklisted": "BLACKLISTED",
                    "clean": "CLEAN",
                    "rate_limited": "RATE LIMIT",
                    "error": "ERROR",
                }.get(entry.status, entry.status.upper())
                if entry.cached:
                    badge += " (cache)"
                linked_txt = (
                    "Linked"
                    if entry.linked is True
                    else ("Not Linked" if entry.linked is False else "-")
                )
                row_tag = entry.status
                if entry.status == "clean":
                    if entry.linked is True:
                        row_tag = "clean_linked"
                    elif entry.linked is False:
                        row_tag = "clean_unlinked"
                self._tree.insert(
                    "",
                    0,
                    values=(entry.timestamp, entry.tag, badge, linked_txt, entry.detail),
                    tags=(row_tag,),
                )
                children = self._tree.get_children()
                for extra in children[100:]:
                    self._tree.delete(extra)
                self._cache_btn_var.set(f"Clear Cache ({data.get('cache_size', 0)})")
                link_suffix = f" ({linked_txt})" if entry.linked is not None else ""
                self._footer_var.set(f"Last check: {entry.tag} -> {badge}{link_suffix}")
            elif ev_type == "log":
                self._footer_var.set(str(data.get("message", "")))

        try:
            self.root.after(60, self._drain_events)
        except Exception:
            pass

    def _on_window_close(self) -> None:
        close_to_tray = bool(self.cfg.get("launcher", {}).get("close_to_tray", True))
        if close_to_tray and self.tray is not None:
            self.root.withdraw()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.toast_manager.push(
                    ToastMessage(
                        toast_id="__tray_hint__",
                        kind="info",
                        title="Running in System Tray",
                        subtitle="Still monitoring PoE 2. Right-click the tray icon to open or quit.",
                        duration_ms=2600,
                    )
                )
            return
        self.quit_app()

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        if self.tray is not None:
            self.tray.stop()
        self.toast_manager.close()
        self.service.stop()
        try:
            self.root.destroy()
        except Exception:
            pass

    def _on_close(self) -> None:
        self.quit_app()

    def run(self) -> int:
        self.root.mainloop()
        return 0
