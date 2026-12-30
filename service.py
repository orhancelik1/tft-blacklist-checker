"""Background orchestration service connecting triggers, OCR, TFT API, clipboard, audio, and UI."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from audio import AudioFeedback
from capture import (
    capture_region_direct,
    capture_screen,
    get_cursor_pos,
    preprocess_image,
    save_debug_images,
)
from clipboard_utils import set_clipboard_text
from config import save_config
from hotkeys import HotkeyManager
from mouse_trigger import MouseRightClickTrigger
from ocr import OcrBackend, create_ocr_backend, run_ocr_and_extract
from overlay import ToastMessage, ToastOverlayManager
from tft_api import BlacklistLookupResult, TftBlacklistClient
from updater import (
    UpdateInfo,
    check_for_updates,
    download_update_installer,
    launch_installer_and_replace,
)


@dataclass(frozen=True)
class HistoryEntry:
    timestamp: str
    tag: str
    status: str  # "clean", "blacklisted", "rate_limited", "error"
    detail: str
    cached: bool
    elapsed_ms: float
    linked: bool | None = None


class OverlayService:
    """Thread-safe controller shared by the Desktop Launcher GUI and headless CLI mode."""

    def __init__(
        self,
        cfg: dict[str, Any],
        config_path: Path,
        toast_manager: ToastOverlayManager | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.config_path = config_path.resolve()
        self.base_dir = self.config_path.parent
        self.toast_manager = toast_manager
        self._on_event = on_event

        self._cfg_lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="TftWorker")

        self.ocr_backend: OcrBackend | None = None
        self.ocr_ready = threading.Event()
        self.ocr_error: str | None = None

        self.tft_client = TftBlacklistClient(cfg["tft_api"])
        self.audio = AudioFeedback(cfg["audio"])
        self.hotkeys = HotkeyManager(on_error=self._on_hotkey_error)
        self.mouse_trigger = MouseRightClickTrigger(
            trigger_cfg=cfg["trigger"],
            game_match_cfg=cfg["game_match"],
            on_trigger=self._on_auto_right_click,
        )

        self._paused = False
        self._last_tag: str | None = None
        self._started = False
        self._updating = False

    def _emit(self, event_type: str, **payload: Any) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def _push_toast(self, msg: ToastMessage) -> None:
        if self.toast_manager is not None:
            self.toast_manager.push(msg)

    def _default_anchor(
        self,
    ) -> tuple[tuple[int, int] | None, tuple[int, int, int, int] | None]:
        """Return (anchor_pos, anchor_rect) for non-scan toasts (e.g. Test Toast / manual query)."""
        with self._cfg_lock:
            cap = self.cfg["capture"]
            if cap["mode"] == "fixed" or cap.get("region_configured", False):
                f = cap["fixed_region"]
                return None, (int(f["left"]), int(f["top"]), int(f["width"]), int(f["height"]))
        try:
            return get_cursor_pos(), None
        except Exception:
            return None, None

    def start(self, async_ocr_load: bool = True) -> None:
        """Start global hotkeys, passive right-click trigger, and OCR warmup."""
        if self._started:
            return
        self._started = True

        hk = self.cfg["hotkeys"]
        self.hotkeys.register("manual_scan", hk["manual_scan"], self.trigger_manual_scan)
        self.hotkeys.register("copy_last", hk["copy_last"], self.copy_last_command)
        self.hotkeys.register("toggle_auto", hk["toggle_auto"], self.toggle_auto_right_click)
        self.hotkeys.register("clear_cache", hk["clear_cache"], self.clear_cache)
        if hk.get("select_region"):
            self.hotkeys.register(
                "select_region",
                hk["select_region"],
                lambda: self._emit("request_select_region"),
            )
        if hk.get("toggle_debug"):
            self.hotkeys.register("toggle_debug", hk["toggle_debug"], self.toggle_debug)
        self.hotkeys.start()
        self.mouse_trigger.start()

        if async_ocr_load:
            threading.Thread(
                target=self._init_ocr_worker,
                name="OcrWarmup",
                daemon=True,
            ).start()
        else:
            self._init_ocr_worker()

        if bool(self.cfg.get("updates", {}).get("auto_check", True)):
            self.check_updates_async(silent_if_latest=True)

    def _init_ocr_worker(self) -> None:
        self._emit("ocr_loading", message="Loading local CPU OCR model...")
        try:
            backend = create_ocr_backend(self.cfg["ocr"])
            backend.warmup(
                on_progress=lambda msg, frac: self._emit(
                    "ocr_progress", message=msg, progress=frac
                )
            )
            self.ocr_backend = backend
            self.ocr_error = None
            self.ocr_ready.set()
            self._emit("ocr_ready", engine_name=backend.name, notes=backend.get_startup_notes())
        except Exception as exc:
            self.ocr_error = str(exc)
            self.ocr_ready.set()
            self._emit("ocr_failed", error=str(exc))

    def check_updates_async(self, silent_if_latest: bool = False) -> None:
        """Check GitHub Releases in the background for a newer Setup.exe installer."""
        threading.Thread(
            target=self._check_updates_worker,
            args=(silent_if_latest,),
            name="UpdateChecker",
            daemon=True,
        ).start()

    def _check_updates_worker(self, silent_if_latest: bool) -> None:
        try:
            info = check_for_updates()
            if info is not None:
                self._emit("update_available", info=info)
            elif not silent_if_latest:
                self._emit("update_up_to_date")
        except Exception as exc:
            if not silent_if_latest:
                self._emit("update_error", error=str(exc))

    def install_update_async(self, info: UpdateInfo) -> None:
        """Download, verify SHA-256, launch silent installer, and signal app exit."""
        if self._updating:
            return
        self._updating = True
        threading.Thread(
            target=self._install_update_worker,
            args=(info,),
            name="UpdateInstaller",
            daemon=True,
        ).start()

    def _install_update_worker(self, info: UpdateInfo) -> None:
        try:
            installer_path = download_update_installer(
                info,
                on_progress=lambda msg, frac: self._emit(
                    "update_progress", message=msg, progress=frac
                ),
            )
            launch_installer_and_replace(installer_path)
            self._emit("update_launching", version=info.latest_version)
        except Exception as exc:
            self._updating = False
            self._emit("update_error", error=str(exc))

    def stop(self) -> None:
        self.mouse_trigger.stop()
        self.hotkeys.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self.tft_client.close()
        self.audio.close()

    def save_current_config(self) -> None:
        with self._cfg_lock:
            save_config(self.cfg, self.config_path)

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.mouse_trigger.paused = paused
        if paused:
            self.mouse_trigger.cancel_pending()
        self._emit("paused_changed", paused=paused)

    @property
    def is_paused(self) -> bool:
        return self._paused

    def set_capture_mode(self, mode: str) -> None:
        with self._cfg_lock:
            self.cfg["capture"]["mode"] = mode
        self.save_current_config()
        self._emit("config_changed")

    def update_fixed_region(self, region: dict[str, int], switch_to_fixed: bool = True) -> None:
        with self._cfg_lock:
            self.cfg["capture"]["fixed_region"] = {
                "monitor": int(region.get("monitor", 0)),
                "left": int(region["left"]),
                "top": int(region["top"]),
                "width": int(region["width"]),
                "height": int(region["height"]),
            }
            self.cfg["capture"]["region_configured"] = True
            if switch_to_fixed:
                self.cfg["capture"]["mode"] = "fixed"
        self.save_current_config()
        self._emit("config_changed")

    def set_auto_right_click(self, enabled: bool) -> None:
        with self._cfg_lock:
            self.cfg["trigger"]["auto_right_click"] = bool(enabled)
            self.mouse_trigger.enabled = bool(enabled)
        self.save_current_config()
        self._emit("config_changed")

    def toggle_auto_right_click(self) -> None:
        new_val = not bool(self.cfg["trigger"].get("auto_right_click", True))
        self.set_auto_right_click(new_val)
        self.audio.play("toggle_on" if new_val else "toggle_off")
        anchor_pos, anchor_rect = self._default_anchor()
        self._push_toast(
            ToastMessage(
                toast_id="__auto_toggle__",
                kind="info",
                title=f"Auto Right-Click: {'ON' if new_val else 'OFF'}",
                subtitle=(
                    "Right-clicking players in PoE 2 will auto-check TFT."
                    if new_val
                    else "Auto right-click paused (manual hotkey still active)."
                ),
                duration_ms=2200,
                anchor_pos=anchor_pos,
                anchor_rect=anchor_rect,
            )
        )

    def set_copy_discord_cmd(self, enabled: bool) -> None:
        with self._cfg_lock:
            self.cfg["clipboard"]["copy_discord_cmd"] = bool(enabled)
        self.save_current_config()
        self._emit("config_changed")

    def set_audio_settings(self, enabled: bool, only_on_blacklisted: bool) -> None:
        with self._cfg_lock:
            self.cfg["audio"]["enabled"] = bool(enabled)
            self.cfg["audio"]["only_on_blacklisted"] = bool(only_on_blacklisted)
            self.audio.enabled = bool(enabled)
            self.audio.only_on_blacklisted = bool(only_on_blacklisted)
        self.save_current_config()
        self._emit("config_changed")

    def set_overlay_position(self, position: str) -> None:
        with self._cfg_lock:
            self.cfg["overlay"]["position"] = position
        self.save_current_config()
        self._emit("config_changed")

    def set_debug_save(self, enabled: bool) -> None:
        with self._cfg_lock:
            self.cfg["debug"]["save_images"] = bool(enabled)
        self.save_current_config()
        self._emit("config_changed")

    def toggle_debug(self) -> None:
        new_val = not bool(self.cfg["debug"].get("save_images", False))
        self.set_debug_save(new_val)
        anchor_pos, anchor_rect = self._default_anchor()
        self._push_toast(
            ToastMessage(
                toast_id="__debug_toggle__",
                kind="info",
                title=f"Debug Image Saving: {'ON' if new_val else 'OFF'}",
                subtitle=str(self.base_dir / self.cfg["debug"].get("dir", "debug")),
                duration_ms=2200,
                anchor_pos=anchor_pos,
                anchor_rect=anchor_rect,
            )
        )

    def clear_cache(self) -> int:
        removed = self.tft_client.clear_cache()
        self._emit("cache_cleared", removed=removed)
        anchor_pos, anchor_rect = self._default_anchor()
        self._push_toast(
            ToastMessage(
                toast_id="__cache_clear__",
                kind="info",
                title="TFT Cache Cleared",
                subtitle=f"Removed {removed} cached entry(s).",
                duration_ms=2000,
                anchor_pos=anchor_pos,
                anchor_rect=anchor_rect,
            )
        )
        return removed

    def format_discord_command(self, tag: str) -> str:
        template = str(self.cfg["clipboard"].get("command_template", "!blacklist {tag}"))
        return template.format(tag=tag)

    def copy_tag_command(self, tag: str, notify: bool = True) -> str:
        cmd = self.format_discord_command(tag)
        set_clipboard_text(cmd)
        if notify:
            self.audio.play("copied")
            anchor_pos, anchor_rect = self._default_anchor()
            self._push_toast(
                ToastMessage(
                    toast_id="__copied__",
                    kind="info",
                    title="Copied to Clipboard",
                    subtitle=cmd,
                    duration_ms=1900,
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )
        return cmd

    def copy_last_command(self) -> None:
        if not self._last_tag:
            anchor_pos, anchor_rect = self._default_anchor()
            self._push_toast(
                ToastMessage(
                    toast_id="__copied__",
                    kind="info",
                    title="No Player Scanned Yet",
                    subtitle=f"Right-click a player or press {self.cfg['hotkeys']['manual_scan']}.",
                    duration_ms=2000,
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )
            return
        try:
            self.copy_tag_command(self._last_tag, notify=True)
        except Exception as exc:
            self._emit("log", level="error", message=f"Clipboard error: {exc}")

    def _on_hotkey_error(self, name: str, exc: Exception) -> None:
        self._emit("log", level="error", message=f"Hotkey '{name}' error: {exc}")

    def _on_auto_right_click(self, click_pos: tuple[int, int]) -> None:
        if self._paused:
            return
        self._executor.submit(self._perform_scan, "auto", click_pos)

    def trigger_manual_scan(self) -> None:
        if self._paused:
            return
        self._executor.submit(self._perform_scan, "manual", None)

    def test_region_ocr_async(self, region: dict[str, int]) -> None:
        """Capture newly selected region once and run a quick OCR preview for user feedback."""
        self._executor.submit(self._run_region_preview, region)

    def _run_region_preview(self, region: dict[str, int]) -> None:
        try:
            cap = capture_region_direct(region)
            if self.ocr_backend is None:
                self._emit(
                    "region_preview",
                    region=cap.region,
                    tags=(),
                    raw_lines=(),
                    note="OCR model still loading...",
                )
                return
            pre = preprocess_image(cap.image, self.cfg["preprocessing"])
            res = run_ocr_and_extract(
                backend=self.ocr_backend,
                preprocessed_image=pre,
                extraction_cfg=self.cfg["extraction"],
                pre_cfg=self.cfg["preprocessing"],
            )
            self._emit(
                "region_preview",
                region=cap.region,
                tags=res.tags,
                raw_lines=res.raw_lines,
                elapsed_ms=res.elapsed_ms,
            )
        except Exception as exc:
            self._emit(
                "region_preview",
                region=region,
                tags=(),
                raw_lines=(),
                note=f"Preview error: {exc}",
            )

    def _perform_scan(self, source: str, trigger_pos: tuple[int, int] | None) -> None:
        if self.ocr_backend is None:
            if source == "manual":
                anchor_pos, anchor_rect = self._default_anchor()
                self._push_toast(
                    ToastMessage(
                        toast_id="__ocr_wait__",
                        kind="info",
                        title="OCR Still Loading",
                        subtitle="Please wait a moment and try again.",
                        duration_ms=2200,
                        anchor_pos=anchor_pos,
                        anchor_rect=anchor_rect,
                    )
                )
            return

        if not self._scan_lock.acquire(blocking=False):
            return

        try:
            with self._cfg_lock:
                cap_cfg = dict(self.cfg["capture"])
                pre_cfg = dict(self.cfg["preprocessing"])
                ext_cfg = dict(self.cfg["extraction"])
                debug_save = bool(self.cfg["debug"].get("save_images", False))
                debug_dir_raw = str(self.cfg["debug"].get("dir", "debug"))
                keep_history = bool(self.cfg["debug"].get("keep_history", False))
                capture_at = str(self.cfg["trigger"].get("capture_at", "trigger")).lower()

            cursor_override = (
                trigger_pos
                if (trigger_pos is not None and capture_at == "trigger")
                else None
            )
            cap = capture_screen(cap_cfg, cursor_pos_override=cursor_override)
            pre_img = preprocess_image(cap.image, pre_cfg)

            if debug_save:
                debug_dir = Path(debug_dir_raw)
                if not debug_dir.is_absolute():
                    debug_dir = self.base_dir / debug_dir
                save_debug_images(
                    cap.image, pre_img, debug_dir=debug_dir, keep_history=keep_history
                )

            scan_res = run_ocr_and_extract(
                backend=self.ocr_backend,
                preprocessed_image=pre_img,
                extraction_cfg=ext_cfg,
                pre_cfg=pre_cfg,
                cursor_rel=cap.cursor_rel,
            )

            anchor_pos = trigger_pos or cap.cursor_pos
            anchor_rect = (
                int(cap.region["left"]),
                int(cap.region["top"]),
                int(cap.region["width"]),
                int(cap.region["height"]),
            )

            if not scan_res.tags:
                # Stay completely silent on auto right-clicks (e.g. combat clicks in maps)
                if source == "manual":
                    raw_text = (
                        " | ".join(scan_res.raw_lines)
                        if scan_res.raw_lines
                        else "(no text detected)"
                    )
                    self._emit(
                        "log",
                        level="warn",
                        message=f"No tag found ({scan_res.elapsed_ms:.0f} ms) | Raw OCR: {raw_text}",
                    )
                    self._push_toast(
                        ToastMessage(
                            toast_id="__no_tag__",
                            kind="info",
                            title="No Account Tag Found",
                            subtitle=raw_text[:110],
                            meta=f"{scan_res.elapsed_ms:.0f} ms",
                            duration_ms=2600,
                            anchor_pos=anchor_pos,
                            anchor_rect=anchor_rect,
                        )
                    )
                return

            for idx, tag in enumerate(scan_res.tags):
                self._last_tag = tag
                copied_cmd: str | None = None
                if idx == 0 and bool(self.cfg["clipboard"].get("copy_discord_cmd", True)):
                    try:
                        copied_cmd = self.copy_tag_command(tag, notify=False)
                    except Exception:
                        copied_cmd = None
                self._executor.submit(
                    self._lookup_and_notify,
                    tag,
                    anchor_pos,
                    anchor_rect,
                    copied_cmd,
                    False,
                )
        except Exception as exc:
            self._emit("log", level="error", message=f"Scan error: {exc}")
        finally:
            self._scan_lock.release()

    def check_tag_async(
        self,
        tag: str,
        bypass_cache: bool = False,
        copy_to_clipboard: bool | None = None,
    ) -> None:
        """Directly check an explicit AccountName#1234 tag via TFT API (manual box / CLI)."""
        clean = tag.strip()
        if not clean:
            return
        self._last_tag = clean
        should_copy = (
            bool(self.cfg["clipboard"].get("copy_discord_cmd", True))
            if copy_to_clipboard is None
            else copy_to_clipboard
        )
        copied_cmd: str | None = None
        if should_copy:
            try:
                copied_cmd = self.copy_tag_command(clean, notify=False)
            except Exception:
                copied_cmd = None
        anchor_pos, anchor_rect = self._default_anchor()
        self._executor.submit(
            self._lookup_and_notify, clean, anchor_pos, anchor_rect, copied_cmd, bypass_cache
        )

    def _lookup_and_notify(
        self,
        tag: str,
        anchor_pos: tuple[int, int] | None,
        anchor_rect: tuple[int, int, int, int] | None,
        copied_cmd: str | None,
        bypass_cache: bool,
    ) -> BlacklistLookupResult:
        toast_id = f"tag:{tag.casefold()}"
        ov_cfg = self.cfg["overlay"]
        footer = f"Copied: {copied_cmd}" if copied_cmd else ""

        cached_hit = None if bypass_cache else self.tft_client.get_cached(tag)
        if cached_hit is None and bool(ov_cfg.get("show_checking_toast", True)):
            self._push_toast(
                ToastMessage(
                    toast_id=toast_id,
                    kind="checking",
                    title=tag,
                    subtitle="Checking TFT Blacklist...",
                    footer=footer,
                    duration_ms=int(self.cfg["tft_api"].get("timeout_seconds", 4.5) * 1000) + 500,
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )

        res = (
            cached_hit
            if cached_hit is not None
            else self.tft_client.check(tag, bypass_cache=bypass_cache)
        )
        self._dispatch_lookup_result(
            res,
            toast_id=toast_id,
            anchor_pos=anchor_pos,
            anchor_rect=anchor_rect,
            footer=footer,
        )
        return res

    def _dispatch_lookup_result(
        self,
        res: BlacklistLookupResult,
        toast_id: str,
        anchor_pos: tuple[int, int] | None,
        anchor_rect: tuple[int, int, int, int] | None,
        footer: str,
    ) -> None:
        ov_cfg = self.cfg["overlay"]
        meta = "cached" if res.cached else f"{res.elapsed_ms:.0f} ms"

        if res.status == "blacklisted":
            self.audio.play("blacklisted")
            reason_txt = f"Reason: {res.reason}" if res.reason else "Listed on TFT Blacklist"
            detail_parts: list[str] = []
            if res.formatted_when:
                detail_parts.append(f"Date: {res.formatted_when}")
            if res.linked is True:
                detail_parts.append("Discord: Linked")
            elif res.linked is False:
                detail_parts.append("Discord: Not Linked")
            detail_txt = "  •  ".join(detail_parts)
            self._push_toast(
                ToastMessage(
                    toast_id=toast_id,
                    kind="blacklisted",
                    title=res.tag,
                    subtitle=reason_txt,
                    detail=detail_txt,
                    meta=meta,
                    footer=footer,
                    duration_ms=int(ov_cfg.get("blacklisted_duration_ms", 8500)),
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )
            detail_summary = f"{res.reason or 'Blacklisted'}" + (
                f" ({res.formatted_when})" if res.formatted_when else ""
            )
        elif res.status == "clean":
            self.audio.play("clean")
            if res.linked is True:
                toast_kind = "clean_linked"
                sub_txt = "Not on TFT Blacklist  •  Discord Linked"
                detail_summary = "Not on TFT Blacklist"
            elif res.linked is False:
                toast_kind = "clean_unlinked"
                sub_txt = "Not on TFT Blacklist  •  Discord Not Linked"
                detail_summary = "Not on TFT Blacklist (unverified)"
            else:
                toast_kind = "clean"
                sub_txt = "Not on TFT Blacklist"
                detail_summary = "Not on TFT Blacklist"
            self._push_toast(
                ToastMessage(
                    toast_id=toast_id,
                    kind=toast_kind,
                    title=res.tag,
                    subtitle=sub_txt,
                    meta=meta,
                    footer=footer,
                    duration_ms=int(ov_cfg.get("clean_duration_ms", 3800)),
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )
        elif res.status == "rate_limited":
            self.audio.play("error")
            self._push_toast(
                ToastMessage(
                    toast_id=toast_id,
                    kind="rate_limited",
                    title=res.tag,
                    subtitle=res.error_message or "TFT API rate limited (HTTP 429)",
                    meta=meta,
                    footer=footer,
                    duration_ms=int(ov_cfg.get("error_duration_ms", 4500)),
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )
            detail_summary = res.error_message or "Rate limited"
        else:
            self.audio.play("error")
            self._push_toast(
                ToastMessage(
                    toast_id=toast_id,
                    kind="error",
                    title=res.tag,
                    subtitle=res.error_message or "TFT API lookup failed",
                    meta=meta,
                    footer=footer,
                    duration_ms=int(ov_cfg.get("error_duration_ms", 4500)),
                    anchor_pos=anchor_pos,
                    anchor_rect=anchor_rect,
                )
            )
            detail_summary = res.error_message or "Lookup error"

        entry = HistoryEntry(
            timestamp=datetime.now().strftime("%H:%M:%S"),
            tag=res.tag,
            status=res.status,
            detail=detail_summary,
            cached=res.cached,
            elapsed_ms=res.elapsed_ms,
            linked=res.linked,
        )
        self._emit(
            "lookup_result",
            entry=entry,
            result=res,
            cache_size=self.tft_client.cache_size(),
        )

    def send_test_toasts(self) -> None:
        """Show sample Clean (Linked), Clean (Not Linked), and Blacklisted toasts near the scan area."""
        anchor_pos, anchor_rect = self._default_anchor()
        self._push_toast(
            ToastMessage(
                toast_id="__test_clean_linked__",
                kind="clean_linked",
                title="ExileDemo#4821",
                subtitle="Not on TFT Blacklist  •  Discord Linked",
                meta="demo",
                footer="Copied: !blacklist ExileDemo#4821",
                duration_ms=4200,
                anchor_pos=anchor_pos,
                anchor_rect=anchor_rect,
            )
        )
        self._push_toast(
            ToastMessage(
                toast_id="__test_clean_unlinked__",
                kind="clean_unlinked",
                title="NewBuyerDemo#9012",
                subtitle="Not on TFT Blacklist  •  Discord Not Linked",
                meta="demo",
                footer="Copied: !blacklist NewBuyerDemo#9012",
                duration_ms=4800,
                anchor_pos=anchor_pos,
                anchor_rect=anchor_rect,
            )
        )
        self._push_toast(
            ToastMessage(
                toast_id="__test_blacklisted__",
                kind="blacklisted",
                title="POEGamer#1234",
                subtitle="Reason: Stole items",
                detail="Date: 2026-06-28  •  Discord: Not Linked",
                meta="demo",
                footer="Copied: !blacklist POEGamer#1234",
                duration_ms=6000,
                anchor_pos=anchor_pos,
                anchor_rect=anchor_rect,
            )
        )
