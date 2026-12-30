"""Entry point for TFT Blacklist Checker (Desktop Launcher GUI + headless CLI mode)."""

from __future__ import annotations

import argparse
import signal
import sys
import tkinter as tk
import traceback
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from capture import enable_dpi_awareness
from config import load_config
from launcher import LauncherApp
from overlay import ToastOverlayManager
from paths import default_config_path, is_frozen, set_windows_app_id, user_data_dir
from service import HistoryEntry, OverlayService
from tft_api import TftBlacklistClient
from window_match import is_running_as_admin


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tft-blacklist-checker",
        description="Real-time passive TFT Blacklist Checker overlay and desktop app for Path of Exile 2.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config.json (default: portable config.json next to executable)",
    )
    parser.add_argument(
        "--no-gui",
        action="store_true",
        help="Run in terminal + click-through toast mode without the Launcher window.",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start minimized in the Windows System Tray.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable saving raw + preprocessed OCR images to debug/.",
    )
    parser.add_argument(
        "--test-toast",
        action="store_true",
        help="Display sample Clean and Blacklisted click-through toasts and exit.",
    )
    parser.add_argument(
        "--check",
        type=str,
        default=None,
        help="Directly query a single PoE account tag against TFT API and print result.",
    )
    return parser.parse_args(argv)


def run_single_cli_check(cfg: dict[str, Any], tag: str) -> int:
    console = Console()
    client = TftBlacklistClient(cfg["tft_api"])
    try:
        res = client.check(tag, bypass_cache=True)
    finally:
        client.close()

    link_info = (
        " | Discord: Linked"
        if res.linked is True
        else (" | Discord: Not Linked" if res.linked is False else "")
    )
    if res.status == "blacklisted":
        console.print(
            f"[bold red]BLACKLISTED[/bold red] {res.tag}  |  "
            f"Reason: {res.reason or 'N/A'}  |  Date: {res.formatted_when or 'N/A'}"
            f"{link_info}  [dim]({res.elapsed_ms:.0f} ms)[/dim]"
        )
        return 2
    if res.status == "clean":
        console.print(
            f"[bold green]CLEAN[/bold green] {res.tag} — Not on TFT Blacklist"
            f"{link_info}  [dim]({res.elapsed_ms:.0f} ms)[/dim]"
        )
        return 0
    console.print(f"[bold yellow]{res.status.upper()}[/bold yellow] {res.tag}: {res.error_message}")
    return 1


def run_test_toast_only(cfg: dict[str, Any], config_path: Path) -> int:
    root = tk.Tk()
    root.withdraw()
    toasts = ToastOverlayManager(root, cfg["overlay"])
    service = OverlayService(cfg=cfg, config_path=config_path, toast_manager=toasts)
    service.send_test_toasts()
    root.after(6800, lambda: (toasts.close(), service.stop(), root.destroy()))
    root.mainloop()
    return 0


def run_headless_mode(cfg: dict[str, Any], config_path: Path, dpi_mode: str) -> int:
    console = Console()
    root = tk.Tk()
    root.withdraw()
    toasts = ToastOverlayManager(root, cfg["overlay"])

    def on_event(ev_type: str, data: dict[str, Any]) -> None:
        if ev_type == "ocr_ready":
            console.print(f"[green]OCR Ready:[/green] {data.get('engine_name')}")
        elif ev_type == "ocr_failed":
            console.print(f"[bold red]OCR Failed:[/bold red] {data.get('error')}")
        elif ev_type == "lookup_result":
            entry: HistoryEntry = data["entry"]
            color = (
                "bold red"
                if entry.status == "blacklisted"
                else ("bold green" if entry.status == "clean" else "yellow")
            )
            link_str = (
                " [green][Linked][/green]"
                if entry.linked is True
                else (" [yellow][Not Linked][/yellow]" if entry.linked is False else "")
            )
            console.print(
                f"[dim]{entry.timestamp}[/dim] [{color}]{entry.status.upper()}[/{color}] "
                f"{entry.tag}{link_str} — {entry.detail}"
            )
        elif ev_type == "log":
            console.print(f"[yellow]{data.get('message')}[/yellow]")

    service = OverlayService(
        cfg=cfg,
        config_path=config_path,
        toast_manager=toasts,
        on_event=on_event,
    )
    service.start(async_ocr_load=False)

    hk = cfg["hotkeys"]
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_row("[bold cyan]Mode[/bold cyan]", f"{cfg['capture']['mode']} (DPI: {dpi_mode})")
    table.add_row(
        "[bold cyan]Hotkeys[/bold cyan]",
        f"{hk['manual_scan']}=Scan | {hk['copy_last']}=Copy | {hk['toggle_auto']}=Auto | {hk['clear_cache']}=Clear Cache",
    )
    table.add_row(
        "[bold cyan]Admin[/bold cyan]",
        "Yes" if is_running_as_admin() else "No (run elevated if PoE 2 runs as Admin)",
    )
    console.print(Panel(table, title="[bold gold1]TFT Blacklist Checker (Headless)[/bold gold1]", border_style="gold3"))

    def _stop(_sig: int = 0, _frame: Any = None) -> None:
        toasts.close()
        service.stop()
        root.quit()

    signal.signal(signal.SIGINT, _stop)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        _stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    set_windows_app_id()
    dpi_mode = enable_dpi_awareness()
    args = parse_args(argv)
    config_path = args.config if args.config is not None else default_config_path()
    cfg = load_config(config_path)

    if args.debug:
        cfg["debug"]["save_images"] = True

    if args.check:
        return run_single_cli_check(cfg, args.check)

    if args.test_toast:
        return run_test_toast_only(cfg, config_path)

    if args.no_gui:
        return run_headless_mode(cfg, config_path, dpi_mode)

    start_min = bool(args.minimized or cfg.get("launcher", {}).get("start_minimized", False))
    app = LauncherApp(
        cfg=cfg,
        config_path=config_path,
        dpi_mode=dpi_mode,
        start_minimized=start_min,
    )
    return app.run()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        if is_frozen():
            log_path = user_data_dir() / "launcher_error.log"
            log_path.write_text(traceback.format_exc(), encoding="utf-8")
            try:
                from tkinter import messagebox

                err_root = tk.Tk()
                err_root.withdraw()
                messagebox.showerror(
                    "TFT Blacklist Checker - Launch Error",
                    f"An unexpected error occurred.\nSee log: {log_path}",
                )
                err_root.destroy()
            except Exception:
                pass
        raise
