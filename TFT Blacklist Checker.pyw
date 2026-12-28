"""Console-free Windows launcher entry point for Desktop shortcut (pythonw.exe)."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def _launch() -> int:
    from main import main

    return main()


if __name__ == "__main__":
    try:
        raise SystemExit(_launch())
    except Exception:
        log_path = BASE_DIR / "launcher_error.log"
        log_path.write_text(traceback.format_exc(), encoding="utf-8")
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "TFT Blacklist Checker - Launch Error",
                f"Failed to start TFT Blacklist Checker.\nSee log: {log_path}",
            )
            root.destroy()
        except Exception:
            pass
        raise
