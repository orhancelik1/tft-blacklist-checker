"""Win32 Unicode clipboard helper (Latin + Cyrillic safe, 64-bit pointer safe)."""

from __future__ import annotations

import ctypes
import sys
import time

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    _user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    _user32.OpenClipboard.restype = ctypes.c_bool
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = ctypes.c_bool
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = ctypes.c_bool
    _user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    _user32.SetClipboardData.restype = ctypes.c_void_p
    _user32.GetClipboardData.argtypes = [ctypes.c_uint]
    _user32.GetClipboardData.restype = ctypes.c_void_p

    _kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = ctypes.c_void_p
    _kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalUnlock.restype = ctypes.c_bool
    _kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalFree.restype = ctypes.c_void_p


def set_clipboard_text(text: str, retries: int = 8, retry_delay_s: float = 0.015) -> None:
    """Copy a Unicode string to the Windows clipboard with transient-lock retries."""
    if sys.platform != "win32":
        raise RuntimeError("Windows clipboard API is only available on Windows")

    encoded = text.encode("utf-16-le") + b"\x00\x00"
    last_error: Exception | None = None

    for _ in range(retries):
        if not _user32.OpenClipboard(None):
            time.sleep(retry_delay_s)
            continue

        hglobal = None
        try:
            if not _user32.EmptyClipboard():
                raise OSError("EmptyClipboard failed")

            hglobal = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not hglobal:
                raise MemoryError("GlobalAlloc failed")

            ptr = _kernel32.GlobalLock(hglobal)
            if not ptr:
                raise OSError("GlobalLock failed")

            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                _kernel32.GlobalUnlock(hglobal)

            if not _user32.SetClipboardData(CF_UNICODETEXT, hglobal):
                raise OSError("SetClipboardData failed")

            hglobal = None  # Ownership transferred to Windows
            return
        except Exception as exc:
            last_error = exc
            time.sleep(retry_delay_s)
        finally:
            if hglobal is not None:
                _kernel32.GlobalFree(hglobal)
            _user32.CloseClipboard()

    raise OSError(f"Failed to write to Windows clipboard after {retries} attempts: {last_error}")


def get_clipboard_text(retries: int = 5, retry_delay_s: float = 0.015) -> str:
    """Read a Unicode string from the Windows clipboard."""
    if sys.platform != "win32":
        raise RuntimeError("Windows clipboard API is only available on Windows")

    for _ in range(retries):
        if not _user32.OpenClipboard(None):
            time.sleep(retry_delay_s)
            continue
        try:
            handle = _user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = _kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                _kernel32.GlobalUnlock(handle)
        finally:
            _user32.CloseClipboard()

    raise OSError(f"Failed to read Windows clipboard after {retries} attempts")
