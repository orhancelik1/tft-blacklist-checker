"""Global hotkey listener using pynput with repeat suppression and stale modifier cleanup."""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass
from typing import Callable

from pynput import keyboard

_WIN_MODIFIER_VKS: dict[str, tuple[int, ...]] = {
    "ctrl": (0x11, 0xA2, 0xA3),
    "shift": (0x10, 0xA0, 0xA1),
    "alt": (0x12, 0xA4, 0xA5),
    "cmd": (0x5B, 0x5C),
}

_MODIFIER_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "alt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "alt_gr": "alt",
    "win": "cmd",
    "cmd": "cmd",
    "cmd_l": "cmd",
    "cmd_r": "cmd",
    "super": "cmd",
}

_SPECIAL_ALIASES: dict[str, str] = {
    "esc": "esc",
    "escape": "esc",
    "return": "enter",
    "enter": "enter",
    "space": "space",
    "tab": "tab",
    "backspace": "backspace",
    "del": "delete",
    "delete": "delete",
    "ins": "insert",
    "insert": "insert",
    "home": "home",
    "end": "end",
    "pageup": "page_up",
    "page_up": "page_up",
    "pgup": "page_up",
    "pagedown": "page_down",
    "page_down": "page_down",
    "pgdn": "page_down",
    "pause": "pause",
    "printscreen": "print_screen",
    "print_screen": "print_screen",
    "scrolllock": "scroll_lock",
    "scroll_lock": "scroll_lock",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
}


def _is_win_modifier_physically_down(mod: str) -> bool:
    if sys.platform != "win32":
        return True
    vks = _WIN_MODIFIER_VKS.get(mod)
    if not vks:
        return True
    get_state = ctypes.windll.user32.GetAsyncKeyState
    return any(bool(get_state(vk) & 0x8000) for vk in vks)


def parse_hotkey_spec(spec: str) -> frozenset[str]:
    """Parse a human-readable hotkey like 'F6' or 'Ctrl+Shift+R' into canonical key tokens."""
    cleaned = spec.strip().lower().replace("<", "").replace(">", "")
    parts = [p.strip() for p in cleaned.split("+") if p.strip()]
    if not parts:
        raise ValueError(f"Invalid empty hotkey specification: {spec!r}")

    tokens: set[str] = set()
    for part in parts:
        if part in _MODIFIER_ALIASES:
            tokens.add(_MODIFIER_ALIASES[part])
        elif part in _SPECIAL_ALIASES:
            tokens.add(_SPECIAL_ALIASES[part])
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            tokens.add(part)
        elif len(part) == 1:
            tokens.add(part)
        else:
            raise ValueError(f"Unsupported hotkey token {part!r} in {spec!r}")

    return frozenset(tokens)


def normalize_pynput_key(key: keyboard.Key | keyboard.KeyCode) -> str | None:
    """Convert a pynput key event into a layout-independent canonical token."""
    if isinstance(key, keyboard.Key):
        name = key.name.lower() if key.name else ""
        if name in _MODIFIER_ALIASES:
            return _MODIFIER_ALIASES[name]
        if name in _SPECIAL_ALIASES:
            return _SPECIAL_ALIASES[name]
        if name.startswith("f") and name[1:].isdigit():
            return name
        return name or None

    if isinstance(key, keyboard.KeyCode):
        vk = getattr(key, "vk", None)
        if vk is not None:
            if 0x70 <= vk <= 0x87:
                return f"f{vk - 0x6F}"
            if 0x41 <= vk <= 0x5A:
                return chr(vk).lower()
            if 0x30 <= vk <= 0x39:
                return chr(vk)
        if key.char:
            return key.char.lower()

    return None


@dataclass
class _Binding:
    name: str
    spec: str
    tokens: frozenset[str]
    callback: Callable[[], None]
    armed: bool = True


class HotkeyManager:
    """Global Windows keyboard listener that never blocks the OS input hook."""

    def __init__(self, on_error: Callable[[str, Exception], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._bindings: list[_Binding] = []
        self._pressed: set[str] = set()
        self._listener: keyboard.Listener | None = None
        self._on_error = on_error

    def register(self, name: str, spec: str, callback: Callable[[], None]) -> None:
        tokens = parse_hotkey_spec(spec)
        with self._lock:
            self._bindings.append(
                _Binding(name=name, spec=spec, tokens=tokens, callback=callback)
            )
            self._bindings.sort(key=lambda b: len(b.tokens), reverse=True)

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def _prune_stale_modifiers_unlocked(self) -> None:
        if sys.platform != "win32":
            return
        stale = [
            mod
            for mod in ("ctrl", "shift", "alt", "cmd")
            if mod in self._pressed and not _is_win_modifier_physically_down(mod)
        ]
        for mod in stale:
            self._pressed.discard(mod)

    def _on_press(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        token = normalize_pynput_key(key)
        if token is None:
            return

        to_trigger: list[_Binding] = []
        with self._lock:
            self._prune_stale_modifiers_unlocked()
            self._pressed.add(token)
            for binding in self._bindings:
                if binding.tokens.issubset(self._pressed) and binding.armed:
                    pressed_mods = self._pressed & {"ctrl", "shift", "alt", "cmd"}
                    binding_mods = binding.tokens & {"ctrl", "shift", "alt", "cmd"}
                    if pressed_mods == binding_mods:
                        binding.armed = False
                        to_trigger.append(binding)

        for binding in to_trigger:
            threading.Thread(
                target=self._invoke_safe,
                args=(binding,),
                name=f"Hotkey-{binding.name}",
                daemon=True,
            ).start()

    def _on_release(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        token = normalize_pynput_key(key)
        if token is None:
            return

        with self._lock:
            self._pressed.discard(token)
            for binding in self._bindings:
                if not binding.tokens.issubset(self._pressed):
                    binding.armed = True

    def _invoke_safe(self, binding: _Binding) -> None:
        try:
            binding.callback()
        except Exception as exc:
            if self._on_error:
                self._on_error(binding.name, exc)
