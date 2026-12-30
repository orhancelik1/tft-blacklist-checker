"""Comprehensive unit and integration tests for TFT Blacklist Checker."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests
from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from capture import (
    clamp_region_to_bounds,
    compute_capture_region,
    enable_dpi_awareness,
    preprocess_image,
)
from clipboard_utils import get_clipboard_text, set_clipboard_text
from config import DEFAULT_CONFIG, deep_merge, load_config, save_config, validate_config
from hotkeys import parse_hotkey_spec
from mouse_trigger import should_trigger_right_click
from ocr import (
    OcrLine,
    OcrTextBox,
    create_ocr_backend,
    extract_poe_tags,
    group_boxes_into_lines,
    run_ocr_and_extract,
)
from overlay import ToastMessage, ToastOverlayManager, compute_toast_origin
from paths import default_config_path, icon_path, is_frozen, resource_dir, user_data_dir
from region_selector import normalize_selection_rect
from tft_api import TftBlacklistClient
from tray import SystemTrayController
from updater import _parse_sha256sums, check_for_updates, is_newer_version, parse_semver
from window_match import ForegroundWindowInfo, matches_game_window


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        if self._payload is None:
            raise ValueError("No JSON")
        return self._payload


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse | Exception]) -> None:
        self.headers: dict[str, str] = {}
        self.calls: list[tuple[str, dict, float]] = []
        self._responses = list(responses)

    def get(self, url: str, params: dict, timeout: float) -> _FakeResponse:
        self.calls.append((url, dict(params), timeout))
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def close(self) -> None:
        pass


class TestTftBlacklistClient(unittest.TestCase):
    def test_blacklisted_clean_cache_and_ttl_expiry(self) -> None:
        fake_now = [1000.0]
        session = _FakeSession(
            [
                _FakeResponse(
                    200,
                    {
                        "category": "poe_username",
                        "term": "POEGamer#1234",
                        "linked": False,
                        "blacklisted": True,
                        "reason": "Stole items",
                        "when": "2026-06-28T21:20:38.000Z",
                    },
                ),
                _FakeResponse(
                    200,
                    {
                        "category": "poe_username",
                        "term": "Кибер_Волк#0123",
                        "linked": True,
                        "blacklisted": False,
                    },
                ),
                _FakeResponse(
                    200,
                    {
                        "category": "poe_username",
                        "term": "Кибер_Волк#0123",
                        "linked": False,
                        "blacklisted": False,
                    },
                ),
            ]
        )
        client = TftBlacklistClient(
            {
                "base_url": "https://api.tftrove.com/blacklist/check",
                "timeout_seconds": 4.5,
                "clean_ttl_seconds": 60,
                "blacklisted_ttl_seconds": 300,
            },
            session=session,  # type: ignore[arg-type]
            clock=lambda: fake_now[0],
        )

        # 1. Blacklisted hit
        r1 = client.check("POEGamer#1234")
        self.assertEqual(r1.status, "blacklisted")
        self.assertTrue(r1.blacklisted)
        self.assertIs(r1.linked, False)
        self.assertEqual(r1.reason, "Stole items")
        self.assertEqual(r1.formatted_when, "2026-06-28")
        self.assertFalse(r1.cached)
        self.assertEqual(session.calls[0][1], {"term": "POEGamer#1234"})

        # 2. Cached case-insensitive lookup should preserve linked status without hitting HTTP
        r1_cached = client.check("poegamer#1234")
        self.assertTrue(r1_cached.cached)
        self.assertEqual(r1_cached.status, "blacklisted")
        self.assertIs(r1_cached.linked, False)
        self.assertEqual(len(session.calls), 1)

        # 3. Clean + Linked Cyrillic lookup
        r2 = client.check("Кибер_Волк#0123")
        self.assertEqual(r2.status, "clean")
        self.assertFalse(r2.blacklisted)
        self.assertIs(r2.linked, True)
        self.assertEqual(len(session.calls), 2)

        # 4. Expire clean TTL -> hits API again
        fake_now[0] += 61.0
        r2_refreshed = client.check("Кибер_Волк#0123")
        self.assertFalse(r2_refreshed.cached)
        self.assertIs(r2_refreshed.linked, False)
        self.assertEqual(len(session.calls), 3)

    def test_timeout_and_rate_limit_are_not_cached(self) -> None:
        session = _FakeSession(
            [
                requests.Timeout("timed out"),
                _FakeResponse(429, {}),
                _FakeResponse(200, {"category": "poe_username", "term": "Ok#1111", "blacklisted": False}),
            ]
        )
        client = TftBlacklistClient(DEFAULT_CONFIG["tft_api"], session=session)  # type: ignore[arg-type]

        r_timeout = client.check("Ok#1111")
        self.assertEqual(r_timeout.status, "error")
        self.assertEqual(client.cache_size(), 0)

        r_429 = client.check("Ok#1111")
        self.assertEqual(r_429.status, "rate_limited")
        self.assertEqual(client.cache_size(), 0)

        r_ok = client.check("Ok#1111")
        self.assertEqual(r_ok.status, "clean")
        self.assertEqual(client.cache_size(), 1)

    def test_live_public_tft_api_smoke(self) -> None:
        client = TftBlacklistClient(DEFAULT_CONFIG["tft_api"])
        try:
            res = client.check("ExileDemo#4821", bypass_cache=True)
            self.assertIn(res.status, ("clean", "blacklisted"))
            self.assertIsInstance(res.linked, bool)
        finally:
            client.close()


class TestWindowAndRightClickFilters(unittest.TestCase):
    def test_game_window_matching(self) -> None:
        cfg = DEFAULT_CONFIG["game_match"]
        poe_steam = ForegroundWindowInfo(1, "Path of Exile 2", "PathOfExileSteam.exe", 100)
        poe_title_only = ForegroundWindowInfo(2, "Path of Exile 2", "unknown.exe", 101)
        discord = ForegroundWindowInfo(3, "#general - Discord", "Discord.exe", 102)
        self.assertTrue(matches_game_window(poe_steam, cfg))
        self.assertTrue(matches_game_window(poe_title_only, cfg))
        self.assertFalse(matches_game_window(discord, cfg))

    def test_right_click_filters_combat_hold_drag_and_cooldown(self) -> None:
        # Short clean click -> passes
        ok, _ = should_trigger_right_click(
            down_time=10.0,
            release_time=10.09,
            down_pos=(500, 500),
            release_pos=(503, 502),
            last_trigger_time=0.0,
            max_duration_ms=350,
            max_drift_px=16,
            cooldown_ms=400,
        )
        self.assertTrue(ok)

        # Long combat hold (600ms) -> rejected
        ok_hold, reason_hold = should_trigger_right_click(
            down_time=10.0,
            release_time=10.6,
            down_pos=(500, 500),
            release_pos=(500, 500),
            last_trigger_time=0.0,
            max_duration_ms=350,
            max_drift_px=16,
            cooldown_ms=400,
        )
        self.assertFalse(ok_hold)
        self.assertIn("held", reason_hold)

        # Dragged click (40px) -> rejected
        ok_drag, reason_drag = should_trigger_right_click(
            down_time=10.0,
            release_time=10.08,
            down_pos=(500, 500),
            release_pos=(540, 500),
            last_trigger_time=0.0,
            max_duration_ms=350,
            max_drift_px=16,
            cooldown_ms=400,
        )
        self.assertFalse(ok_drag)
        self.assertIn("dragged", reason_drag)

        # Within cooldown -> rejected
        ok_cd, reason_cd = should_trigger_right_click(
            down_time=10.1,
            release_time=10.2,
            down_pos=(500, 500),
            release_pos=(500, 500),
            last_trigger_time=10.0,
            max_duration_ms=350,
            max_drift_px=16,
            cooldown_ms=400,
        )
        self.assertFalse(ok_cd)
        self.assertIn("cooldown", reason_cd)


class TestRegionSelectionAndConfig(unittest.TestCase):
    def test_normalize_selection_rect_handles_reverse_drag_and_negative_monitors(self) -> None:
        # Reverse drag (bottom-right to top-left) on a left monitor at x=-1920
        rect = normalize_selection_rect(
            x1=400, y1=250, x2=100, y2=130, virtual_left=-1920, virtual_top=0
        )
        self.assertEqual(
            rect,
            {"monitor": 0, "left": -1820, "top": 130, "width": 300, "height": 120},
        )
        # Tiny accidental click rejected
        self.assertIsNone(normalize_selection_rect(10, 10, 18, 15))

    def test_atomic_save_and_reload_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "capture": {
                        "mode": "fixed",
                        "region_configured": True,
                        "fixed_region": {"monitor": 0, "left": 100, "top": 200, "width": 350, "height": 110},
                    }
                },
            )
            save_config(cfg, path)
            reloaded = load_config(path)
            self.assertEqual(reloaded["capture"]["mode"], "fixed")
            self.assertEqual(reloaded["capture"]["fixed_region"]["width"], 350)
            self.assertTrue(reloaded["capture"]["region_configured"])

    def test_multi_monitor_capture_math(self) -> None:
        monitors = [
            {"left": -1920, "top": 0, "width": 4480, "height": 1440},
            {"left": 0, "top": 0, "width": 2560, "height": 1440},
            {"left": -1920, "top": 180, "width": 1920, "height": 1080},
        ]
        cfg = deep_merge(DEFAULT_CONFIG["capture"], {"mode": "cursor"})
        region, mon_idx, rel = compute_capture_region(cfg, monitors, cursor_pos=(-1800, 220))
        self.assertEqual(mon_idx, 2)
        self.assertEqual(region["left"], -1920)
        self.assertEqual(region["top"], 180)
        self.assertIsNotNone(rel)
        self.assertGreaterEqual(clamp_region_to_bounds(9999, 9999, 50, 50, monitors[1])["width"], 1)

    def test_hotkeys_validation(self) -> None:
        self.assertEqual(parse_hotkey_spec("F6"), frozenset({"f6"}))
        self.assertEqual(parse_hotkey_spec("Ctrl+Shift+R"), frozenset({"ctrl", "shift", "r"}))

    def test_paths_and_tray_init(self) -> None:
        self.assertFalse(is_frozen())
        self.assertTrue(resource_dir().exists())
        self.assertTrue(user_data_dir().exists())
        self.assertTrue(icon_path().exists())
        self.assertEqual(default_config_path().name, "config.json")
        tray = SystemTrayController(
            ico_path=icon_path(),
            on_open=lambda: None,
            on_select_region=lambda: None,
            on_toggle_pause=lambda: None,
            on_toggle_auto=lambda: None,
            on_test_toast=lambda: None,
            on_quit=lambda: None,
            is_paused=lambda: False,
            is_auto_enabled=lambda: True,
        )
        self.assertTrue(tray.available)


class TestOcrClipboardAndOverlay(unittest.TestCase):
    def test_extract_tags_homoglyphs_and_line_grouping(self) -> None:
        boxes = [
            OcrTextBox("Призрак_", 0.99, (20.0, 40.0, 110.0, 62.0)),
            OcrTextBox("Изгнанник", 0.99, (114.0, 41.0, 220.0, 63.0)),
            OcrTextBox("#З141", 0.99, (226.0, 40.0, 285.0, 62.0)),
        ]
        lines = group_boxes_into_lines(boxes)
        self.assertEqual(extract_poe_tags(lines), ["Призрак_Изгнанник#3141"])

    def test_onnx_multiscript_latin_cyrillic_chinese_japanese_korean(self) -> None:
        cfg = load_config(PROJECT_ROOT / "config.json")
        self.assertEqual(cfg["ocr"]["engine"], "onnx")
        backend = create_ocr_backend(cfg["ocr"])
        backend.warmup()

        font_lat = (
            ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", 17)
            if Path(r"C:\Windows\Fonts\segoeui.ttf").exists()
            else ImageFont.load_default()
        )
        font_cjk = next(
            (
                ImageFont.truetype(p, 17)
                for p in (
                    r"C:\Windows\Fonts\msyh.ttc",
                    r"C:\Windows\Fonts\simhei.ttf",
                    r"C:\Windows\Fonts\meiryo.ttc",
                )
                if Path(p).exists()
            ),
            font_lat,
        )
        font_jp = next(
            (
                ImageFont.truetype(p, 17)
                for p in (
                    r"C:\Windows\Fonts\YuGothM.ttc",
                    r"C:\Windows\Fonts\meiryo.ttc",
                    r"C:\Windows\Fonts\msgothic.ttc",
                )
                if Path(p).exists()
            ),
            font_cjk,
        )
        font_kr = next(
            (
                ImageFont.truetype(p, 17)
                for p in (r"C:\Windows\Fonts\malgun.ttf", r"C:\Windows\Fonts\gulim.ttc")
                if Path(p).exists()
            ),
            font_lat,
        )

        cases = [
            ("(ExileDemo#4821)", font_lat, ["ExileDemo#4821"]),
            ("(Кибер_Волк#0123)", font_lat, ["Кибер_Волк#0123"]),
            ("(ЩукаЁжЪыЭюЯ#3141)", font_lat, ["ЩукаЁжЪыЭюЯ#3141"]),
            ("(暗影刺客#4821)", font_cjk, ["暗影刺客#4821"]),
            ("(サムライ#9034)", font_jp, ["サムライ#9034"]),
            ("(黒騎士#2468)", font_jp, ["黒騎士#2468"]),
            ("(그림자검사#5512)", font_kr, ["그림자검사#5512"]),
            ("Velzarothh", font_lat, []),
        ]

        for text, font, expected in cases:
            img = Image.new("RGB", (340, 92), color=(18, 17, 15))
            draw = ImageDraw.Draw(img)
            draw.rectangle([8, 8, 332, 84], fill=(24, 22, 19), outline=(92, 76, 52))
            draw.text((20, 14), "CharacterName", fill=(160, 150, 130), font=font_lat)
            draw.text((20, 42), text, fill=(232, 204, 154), font=font)
            pre = preprocess_image(img, cfg["preprocessing"])
            res = run_ocr_and_extract(backend, pre, cfg["extraction"], cfg["preprocessing"])
            self.assertEqual(list(res.tags), expected, msg=f"Failed on {text!r}; raw={res.raw_lines!r}")

    def test_auto_updater_semver_and_release_parsing(self) -> None:
        self.assertEqual(parse_semver("v1.2.0"), (1, 2, 0))
        self.assertTrue(is_newer_version("v1.3.0", "1.2.0"))
        self.assertFalse(is_newer_version("v1.2.0", "1.2.0"))
        self.assertFalse(is_newer_version("v1.1.9", "1.2.0"))

        sha_line = "a" * 64 + "  TFT-Blacklist-Checker-Setup-v1.3.0.exe\n"
        self.assertEqual(
            _parse_sha256sums(sha_line, "TFT-Blacklist-Checker-Setup-v1.3.0.exe"),
            "a" * 64,
        )

        fake_release = _FakeResponse(
            200,
            {
                "tag_name": "v1.3.0",
                "html_url": "https://github.com/orhancelik1/tft-blacklist-checker/releases/tag/v1.3.0",
                "body": "Bug fixes",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {
                        "name": "TFT-Blacklist-Checker-Setup-v1.3.0.exe",
                        "browser_download_url": "https://example.invalid/setup.exe",
                        "size": 34_000_000,
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://example.invalid/SHA256SUMS.txt",
                        "size": 120,
                    },
                ],
            },
        )
        fake_sha_resp = mock.MagicMock(status_code=200, text=sha_line)
        with mock.patch("updater.requests.get", side_effect=[fake_release, fake_sha_resp]):
            info = check_for_updates(current_version="1.2.0")
        self.assertIsNotNone(info)
        self.assertEqual(info.latest_version, "1.3.0")  # type: ignore[union-attr]
        self.assertEqual(info.sha256_expected, "a" * 64)  # type: ignore[union-attr]

    @unittest.skipUnless(sys.platform == "win32", "Windows clipboard test")
    def test_clipboard_cyrillic_roundtrip(self) -> None:
        original = ""
        try:
            original = get_clipboard_text()
        except Exception:
            pass
        sample = "!blacklist Кибер_Волк#0123"
        try:
            set_clipboard_text(sample)
            self.assertEqual(get_clipboard_text(), sample)
        finally:
            if original:
                try:
                    set_clipboard_text(original)
                except Exception:
                    pass

    def test_near_scan_toast_placement_and_edge_flip(self) -> None:
        mon = {"left": 0, "top": 0, "width": 3440, "height": 1440}
        # Windowed PoE 2 in center of ultrawide -> toast sits immediately right of scanned box
        x, y = compute_toast_origin(
            position="near_scan",
            toast_w=300,
            toast_h=95,
            monitor=mon,
            anchor_rect=(1200, 500, 360, 120),
        )
        self.assertEqual((x, y), (1574, 500))  # 1200 + 360 + 14

        # Scanned box near right edge -> flips cleanly to left side of scanned box
        x_flip, y_flip = compute_toast_origin(
            position="near_scan",
            toast_w=300,
            toast_h=95,
            monitor=mon,
            anchor_rect=(3180, 500, 220, 120),
        )
        self.assertEqual((x_flip, y_flip), (2866, 500))  # 3180 - 14 - 300

    def test_toast_overlay_lifecycle_and_upsert(self) -> None:
        import tkinter as tk

        enable_dpi_awareness()
        root = tk.Tk()
        root.withdraw()
        cfg = deep_merge(
            DEFAULT_CONFIG["overlay"],
            {"clean_duration_ms": 600, "blacklisted_duration_ms": 600, "fade_ms": 150},
        )
        mgr = ToastOverlayManager(root, cfg)

        def driver() -> None:
            mgr.push(ToastMessage("tag:a#1111", "checking", "A#1111", "Checking...", duration_ms=1000))
            time.sleep(0.12)
            mgr.push(
                ToastMessage(
                    "tag:a#1111",
                    "blacklisted",
                    "A#1111",
                    "Reason: Stole items",
                    detail="Date: 2026-06-28",
                    footer="Copied: !blacklist A#1111",
                    duration_ms=300,
                )
            )
            mgr.push(
                ToastMessage(
                    "tag:b#2222",
                    "clean_linked",
                    "B#2222",
                    "Not on TFT Blacklist  •  Discord Linked",
                    duration_ms=300,
                )
            )
            mgr.push(
                ToastMessage(
                    "tag:c#3333",
                    "clean_unlinked",
                    "C#3333",
                    "Not on TFT Blacklist  •  Discord Not Linked",
                    duration_ms=300,
                )
            )
            time.sleep(0.25)
            root.after(0, lambda: (mgr.close(), root.destroy()))

        threading.Thread(target=driver, daemon=True).start()
        root.mainloop()


if __name__ == "__main__":
    unittest.main()
