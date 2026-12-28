"""Runtime path resolution for source, portable, and installed Windows builds."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen bundle."""
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Directory containing bundled read-only assets (e.g. assets/app_icon.ico)."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def app_dir() -> Path:
    """Directory containing the executable (frozen) or project scripts (source)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def user_data_dir() -> Path:
    """Persistent user data folder for config.json, models/, debug/, and logs.

    - Installed frozen app: %APPDATA%\\TFT-Blacklist-Checker (preserved across updates!)
    - Source execution or portable build (with portable.flag): project/exe folder
    """
    if not is_frozen() or (app_dir() / "portable.flag").exists():
        return app_dir()

    appdata = os.environ.get("APPDATA")
    base = (Path(appdata) if appdata else Path.home()) / "TFT-Blacklist-Checker"
    base.mkdir(parents=True, exist_ok=True)
    return base


def models_dir() -> Path:
    """Persistent cache directory for downloaded PP-OCRv5 ONNX models."""
    target = user_data_dir() / "models"
    target.mkdir(parents=True, exist_ok=True)
    return target


def default_config_path() -> Path:
    """Resolve user config.json path, seeding from bundled default if missing."""
    target = user_data_dir() / "config.json"
    if not target.exists():
        bundled = resource_dir() / "config.json"
        if bundled.exists() and bundled.resolve() != target.resolve():
            try:
                shutil.copy2(bundled, target)
            except OSError:
                pass
    return target


def icon_path() -> Path:
    """Locate bundled app_icon.ico across both frozen and source layouts."""
    bundled = resource_dir() / "assets" / "app_icon.ico"
    if bundled.exists():
        return bundled
    return app_dir() / "assets" / "app_icon.ico"


def set_windows_app_id(app_id: str = "TftBlacklistChecker.DesktopApp.1") -> None:
    """Set explicit Windows AppUserModelID so Taskbar uses the custom app icon."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass
