"""Passive PoE 2-focused right-click listener with hold, drag, and cooldown filtering."""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable

from pynput import mouse

from window_match import is_game_focused


def should_trigger_right_click(
    down_time: float | None,
    release_time: float,
    down_pos: tuple[int, int] | None,
    release_pos: tuple[int, int],
    last_trigger_time: float,
    max_duration_ms: float,
    max_drift_px: float,
    cooldown_ms: float,
) -> tuple[bool, str]:
    """Pure predicate deciding whether a right-click release looks like a UI menu click vs combat."""
    if down_time is None or down_pos is None:
        return False, "missing_down_event"

    duration_ms = (release_time - down_time) * 1000.0
    if duration_ms > max_duration_ms:
        return False, f"held_too_long ({duration_ms:.0f}ms)"

    drift_px = math.hypot(release_pos[0] - down_pos[0], release_pos[1] - down_pos[1])
    if drift_px > max_drift_px:
        return False, f"dragged ({drift_px:.1f}px)"

    since_last_ms = (release_time - last_trigger_time) * 1000.0
    if last_trigger_time > 0 and since_last_ms < cooldown_ms:
        return False, f"cooldown ({since_last_ms:.0f}ms)"

    return True, "ok"


class MouseRightClickTrigger:
    """Passively monitors right-clicks only when PoE 2 is focused; never blocks or injects input."""

    def __init__(
        self,
        trigger_cfg: dict[str, Any],
        game_match_cfg: dict[str, Any],
        on_trigger: Callable[[tuple[int, int]], None],
        focus_checker: Callable[[dict[str, Any]], tuple[bool, Any]] = is_game_focused,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._trigger_cfg = trigger_cfg
        self._game_match_cfg = game_match_cfg
        self._on_trigger = on_trigger
        self._focus_checker = focus_checker
        self._clock = clock

        self.enabled: bool = bool(trigger_cfg.get("auto_right_click", True))
        self.paused: bool = False

        self._lock = threading.Lock()
        self._down_time: float | None = None
        self._down_pos: tuple[int, int] | None = None
        self._last_trigger_time: float = 0.0
        self._pending_timer: threading.Timer | None = None
        self._listener: mouse.Listener | None = None

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = mouse.Listener(on_click=self._on_click)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        self.cancel_pending()
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def cancel_pending(self) -> None:
        with self._lock:
            if self._pending_timer is not None:
                self._pending_timer.cancel()
                self._pending_timer = None

    def _on_click(self, x: int, y: int, button: mouse.Button, pressed: bool) -> None:
        if button != mouse.Button.right:
            return
        if not self.enabled or self.paused:
            return

        now = self._clock()
        pos = (int(x), int(y))

        if pressed:
            with self._lock:
                self._down_time = now
                self._down_pos = pos
            return

        with self._lock:
            down_time = self._down_time
            down_pos = self._down_pos
            self._down_time = None
            self._down_pos = None
            last_trig = self._last_trigger_time

        ok, _ = should_trigger_right_click(
            down_time=down_time,
            release_time=now,
            down_pos=down_pos,
            release_pos=pos,
            last_trigger_time=last_trig,
            max_duration_ms=float(self._trigger_cfg.get("max_click_duration_ms", 350)),
            max_drift_px=float(self._trigger_cfg.get("max_click_drift_px", 16)),
            cooldown_ms=float(self._trigger_cfg.get("cooldown_ms", 400)),
        )
        if not ok:
            return

        focused, _ = self._focus_checker(self._game_match_cfg)
        if not focused:
            return

        delay_s = max(0.0, float(self._trigger_cfg.get("delay_ms", 200)) / 1000.0)
        with self._lock:
            self._last_trigger_time = now
            if self._pending_timer is not None:
                self._pending_timer.cancel()
            timer = threading.Timer(delay_s, self._fire_delayed, args=(pos,))
            timer.daemon = True
            self._pending_timer = timer
            timer.start()

    def _fire_delayed(self, click_pos: tuple[int, int]) -> None:
        with self._lock:
            self._pending_timer = None
        if not self.enabled or self.paused:
            return
        focused, _ = self._focus_checker(self._game_match_cfg)
        if not focused:
            return
        try:
            self._on_trigger(click_pos)
        except Exception:
            pass
