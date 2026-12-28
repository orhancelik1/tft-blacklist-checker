"""Windows System Tray controller powered by pystray (runs on a background thread)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw

try:
    import pystray
except ImportError:  # pragma: no cover
    pystray = None


def _load_tray_image(ico_path: Path | None) -> Image.Image:
    if ico_path is not None and ico_path.exists():
        try:
            return Image.open(ico_path).convert("RGBA")
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (20, 18, 16, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=12, outline=(200, 168, 107, 255), width=4)
    draw.ellipse([20, 20, 44, 44], fill=(245, 208, 112, 255))
    return img


class SystemTrayController:
    """Non-blocking Windows notification-area icon with quick launcher/overlay actions."""

    def __init__(
        self,
        ico_path: Path | None,
        on_open: Callable[[], None],
        on_select_region: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_toggle_auto: Callable[[], None],
        on_test_toast: Callable[[], None],
        on_quit: Callable[[], None],
        is_paused: Callable[[], bool],
        is_auto_enabled: Callable[[], bool],
    ) -> None:
        self._ico_path = ico_path
        self._on_open = on_open
        self._on_select_region = on_select_region
        self._on_toggle_pause = on_toggle_pause
        self._on_toggle_auto = on_toggle_auto
        self._on_test_toast = on_test_toast
        self._on_quit = on_quit
        self._is_paused = is_paused
        self._is_auto_enabled = is_auto_enabled
        self._icon = None

    @property
    def available(self) -> bool:
        return pystray is not None

    def start(self) -> bool:
        if pystray is None or self._icon is not None:
            return False

        menu = pystray.Menu(
            pystray.MenuItem("Open TFT Blacklist Checker", lambda _icon, _item: self._on_open(), default=True),
            pystray.MenuItem("Select Capture Region", lambda _icon, _item: self._on_select_region()),
            pystray.MenuItem("Test Toast", lambda _icon, _item: self._on_test_toast()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _item: "Resume Monitoring" if self._is_paused() else "Pause Monitoring",
                lambda _icon, _item: self._on_toggle_pause(),
            ),
            pystray.MenuItem(
                "Auto-Check on Right-Click",
                lambda _icon, _item: self._on_toggle_auto(),
                checked=lambda _item: self._is_auto_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _icon, _item: self._on_quit()),
        )

        self._icon = pystray.Icon(
            "tft-blacklist-checker",
            _load_tray_image(self._ico_path),
            "TFT Blacklist Checker",
            menu=menu,
        )
        self._icon.run_detached()
        return True

    def refresh(self) -> None:
        if self._icon is not None:
            try:
                self._icon.update_menu()
            except Exception:
                pass

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
