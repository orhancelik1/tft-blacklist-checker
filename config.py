"""Configuration defaults, validation, and atomic JSON persistence for TFT Blacklist Checker."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "game_match": {
        "process_names": [
            "PathOfExile",
            "PathOfExileSteam",
            "PathOfExile_x64",
        ],
        "window_titles": [
            "Path of Exile 2",
        ],
    },
    "trigger": {
        "auto_right_click": True,
        "delay_ms": 200,
        "max_click_duration_ms": 350,
        "max_click_drift_px": 16,
        "cooldown_ms": 400,
        "capture_at": "trigger",  # "trigger" (right-click spot) or "current" (cursor after delay)
    },
    "hotkeys": {
        "manual_scan": "F6",
        "copy_last": "F9",
        "toggle_auto": "F7",
        "clear_cache": "F10",
        "select_region": "Ctrl+Shift+R",
        "toggle_debug": "Ctrl+F7",
    },
    "capture": {
        "mode": "cursor",  # "cursor" or "fixed"
        "region_configured": False,
        "cursor_region": {
            "width": 560,
            "height": 260,
            "offset_x": 0,
            "offset_y": 0,
        },
        "fixed_region": {
            "monitor": 0,  # 0 = virtual desktop physical coordinates
            "left": 200,
            "top": 200,
            "width": 420,
            "height": 160,
        },
    },
    "preprocessing": {
        "grayscale": True,
        "scale_factor": 2.0,
        "autocontrast": True,
        "autocontrast_cutoff": 1,
        "contrast_factor": 1.6,
        "sharpness_factor": 1.2,
        "invert": False,
        "binarize": False,
        "threshold": "otsu",
        "padding": 20,
    },
    "ocr": {
        "engine": "onnx",  # "onnx" (zero-OpenCV multi-script), "rapidocr", "windows", or "easyocr"
        "onnx": {
            "scripts": ["cyrillic", "cjk", "korean"],
            "text_score": 0.35,
            "det_thresh": 0.30,
            "box_thresh": 0.45,
        },
        "rapidocr": {
            "rec_lang": "cyrillic",
            "ocr_version": "PP-OCRv5",
            "use_angle_cls": False,
            "text_score": 0.35,
        },
        "windows": {
            "languages": ["ru-RU", "en-US"],
        },
        "easyocr": {
            "languages": ["en", "ru"],
        },
    },
    "extraction": {
        "min_name_length": 2,
        "max_name_length": 32,
        "max_tags_per_scan": 0,  # 0 = check all valid tags found in capture region
        "ignore_tags": [],
    },
    "tft_api": {
        "base_url": "https://api.tftrove.com/blacklist/check",
        "timeout_seconds": 4.5,
        "clean_ttl_seconds": 600,
        "blacklisted_ttl_seconds": 1800,
    },
    "clipboard": {
        "copy_discord_cmd": True,
        "command_template": "!blacklist {tag}",
    },
    "overlay": {
        "enabled": True,
        "position": "near_scan",  # "near_scan", "cursor", "top-right", "top-left", "bottom-right", "bottom-left"
        "margin_x": 20,
        "margin_y": 20,
        "max_toasts": 4,
        "clean_duration_ms": 3800,
        "blacklisted_duration_ms": 8500,
        "error_duration_ms": 4500,
        "alpha": 0.92,
        "fade_ms": 420,
        "show_checking_toast": True,
    },
    "audio": {
        "enabled": True,
        "only_on_blacklisted": True,
        "cues": {
            "blacklisted": [[980, 110], [740, 110], [980, 160]],
            "clean": [[1046, 55]],
            "error": [[310, 130]],
            "copied": [[1180, 50]],
            "toggle_on": [[1320, 45]],
            "toggle_off": [[480, 45]],
        },
    },
    "debug": {
        "save_images": False,
        "dir": "debug",
        "keep_history": False,
    },
    "launcher": {
        "close_to_tray": True,
        "start_minimized": False,
    },
    "updates": {
        "auto_check": True,
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override dictionary into a deep copy of base."""
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_config(config_path: str | Path) -> dict[str, Any]:
    """Load config.json, merging defaults and validating critical fields."""
    path = Path(config_path)
    user_data: dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if not isinstance(loaded, dict):
            raise ValueError(f"Config root must be a JSON object: {path}")
        user_data = loaded

    cfg = deep_merge(DEFAULT_CONFIG, user_data)
    validate_config(cfg)
    return cfg


def save_config(cfg: dict[str, Any], config_path: str | Path) -> None:
    """Validate and atomically persist configuration to config.json."""
    validate_config(cfg)
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".cfg_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def validate_config(cfg: dict[str, Any]) -> None:
    """Validate critical configuration values."""
    mode = str(cfg["capture"]["mode"]).lower()
    if mode not in ("cursor", "fixed"):
        raise ValueError(f"capture.mode must be 'cursor' or 'fixed', got {mode!r}")
    cfg["capture"]["mode"] = mode

    for region_key in ("cursor_region", "fixed_region"):
        reg = cfg["capture"][region_key]
        if int(reg["width"]) <= 0 or int(reg["height"]) <= 0:
            raise ValueError(f"capture.{region_key} width and height must be positive")

    scale = float(cfg["preprocessing"]["scale_factor"])
    if scale <= 0 or scale > 8:
        raise ValueError(f"preprocessing.scale_factor must be in (0, 8], got {scale}")

    engine = str(cfg["ocr"]["engine"]).lower()
    if engine not in ("onnx", "rapidocr", "windows", "easyocr"):
        raise ValueError(
            f"ocr.engine must be 'onnx', 'rapidocr', 'windows', or 'easyocr', got {engine!r}"
        )
    cfg["ocr"]["engine"] = engine

    template = str(cfg["clipboard"]["command_template"])
    if "{tag}" not in template:
        raise ValueError("clipboard.command_template must contain '{tag}'")

    pos = str(cfg["overlay"]["position"]).lower()
    valid_pos = ("near_scan", "cursor", "top-right", "top-left", "bottom-right", "bottom-left")
    if pos not in valid_pos:
        raise ValueError(f"overlay.position must be one of {valid_pos}, got {pos!r}")
    cfg["overlay"]["position"] = pos

    timeout = float(cfg["tft_api"]["timeout_seconds"])
    if timeout <= 0 or timeout > 30:
        raise ValueError(f"tft_api.timeout_seconds must be in (0, 30], got {timeout}")
