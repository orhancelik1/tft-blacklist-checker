"""Passive Win32 foreground window title and process name matcher for PoE 2."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


@dataclass(frozen=True)
class ForegroundWindowInfo:
    hwnd: int
    title: str
    process_name: str
    pid: int


def is_running_as_admin() -> bool:
    """Return True if the process is running elevated on Windows."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def get_foreground_window_info() -> ForegroundWindowInfo:
    """Passively read foreground HWND, window title, and executable name (no memory access)."""
    if sys.platform != "win32":
        return ForegroundWindowInfo(hwnd=0, title="", process_name="", pid=0)

    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        user32.GetWindowThreadProcessId.restype = ctypes.c_ulong

        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ForegroundWindowInfo(hwnd=0, title="", process_name="", pid=0)

        title = ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

        pid_val = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)

        proc_name = ""
        if pid > 0:
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if handle:
                try:
                    size = ctypes.c_ulong(1024)
                    path_buf = ctypes.create_unicode_buffer(1024)
                    if kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(size)):
                        proc_name = Path(path_buf.value).name
                finally:
                    kernel32.CloseHandle(handle)

        return ForegroundWindowInfo(
            hwnd=int(hwnd),
            title=title,
            process_name=proc_name,
            pid=pid,
        )
    except Exception:
        return ForegroundWindowInfo(hwnd=0, title="", process_name="", pid=0)


def matches_game_window(info: ForegroundWindowInfo, game_match_cfg: dict[str, Any]) -> bool:
    """Return True if the window title or process name matches configured PoE 2 patterns."""
    proc_cf = info.process_name.casefold()
    title_cf = info.title.casefold()

    proc_patterns = [
        str(p).strip().casefold()
        for p in game_match_cfg.get("process_names", [])
        if str(p).strip()
    ]
    title_patterns = [
        str(t).strip().casefold()
        for t in game_match_cfg.get("window_titles", [])
        if str(t).strip()
    ]

    if not proc_patterns and not title_patterns:
        return True

    if proc_cf and any(pat in proc_cf for pat in proc_patterns):
        return True
    if title_cf and any(pat in title_cf for pat in title_patterns):
        return True
    return False


def is_game_focused(game_match_cfg: dict[str, Any]) -> tuple[bool, ForegroundWindowInfo]:
    """Check whether Path of Exile 2 is currently the active foreground window."""
    info = get_foreground_window_info()
    return matches_game_window(info, game_match_cfg), info
