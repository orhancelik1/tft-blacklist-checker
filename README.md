# TFT Blacklist Checker

[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6)](#installation)
[![License: MIT](https://img.shields.io/badge/license-MIT-C8A86B)](LICENSE)

A lightweight, strictly passive Windows desktop app and **click-through** in-game overlay for **Path of Exile 2** that checks players against **The Forbidden Trove (TFT) Public Blacklist API** in real time — supporting **both Latin and Cyrillic** account tags on CPU (no CUDA required).

---

## Features
- **Standalone Windows Desktop App (`TFT-Blacklist-Checker.exe`):** Ships with offline PP-OCRv5 ONNX models bundled — zero Python setup required for end users.
- **Visual Drag-to-Select OCR Region:** Click **"Select Capture Region (Drag)"** (or press `Ctrl+Shift+R`) to draw a capture box over your PoE 2 UI, preview it anytime with a 2-second gold frame, or switch to **Around Cursor** mode in one click.
- **Auto-Check on Right-Click (PoE 2 Focused Only):** Passively listens for short right-clicks only while PoE 2 is focused (`200ms` render delay, filters out combat skill holds `>350ms` and drags `>16px`, completely silent when no `#1234` tag is present).
- **Near-Scan Click-Through Toasts:** Sleek, non-focus-stealing, click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`) fade-out popups placed right beside the scanned area — ideal for ultrawide monitors and windowed/borderless PoE 2.
- **System Tray Support:** Minimizes cleanly to the Windows notification area while continuing to monitor PoE 2 in the background.
- **Hybrid Discord Clipboard:** Automatically copies `!blacklist AccountName#1234` (configurable, or on-demand via `F9`) so you can double-check linked status in Discord if needed.
- **Fast Local CPU OCR + TTL Caching:** RapidOCR (`PP-OCRv5 cyrillic`) on ONNX Runtime + in-memory TTL cache (10 min Clean / 30 min Blacklisted) so repeat right-clicks resolve instantly without hammering the API.

---

## Safety & ToS Compliance
- **No** game memory reading or process injection
- **No** automated keyboard or mouse macros sent to PoE 2 or Discord
- **No** Discord tokens or self-botting
- Strictly passive Win32 window/process checks, passive input listeners, local CPU OCR, public HTTPS `GET https://api.tftrove.com/blacklist/check` requests, and local Windows clipboard management.

---

## Installation

### Option 1: Standalone Release (Recommended)
1. Download `TFT-Blacklist-Checker-vX.Y.Z-win64.zip` from **[GitHub Releases](https://github.com/orhancelik1/tft-blacklist-checker/releases)**.
2. Extract the folder anywhere (e.g., `C:\Tools\TFT-Blacklist-Checker`).
3. Run **`TFT-Blacklist-Checker.exe`** (no Python installation required).
   - *Tip:* If Path of Exile 2 runs **as Administrator**, right-click `TFT-Blacklist-Checker.exe` → **Run as administrator** so Windows UIPI allows global hotkeys/clicks while the game is focused.
4. Run Path of Exile 2 in **Windowed** or **Windowed Fullscreen (Borderless)** mode.

### Option 2: Run from Source (Python 3.10+)
```powershell
git clone https://github.com/orhancelik1/tft-blacklist-checker.git
cd tft-blacklist-checker
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python main.py
```

### Build Your Own Standalone `.exe`
```powershell
.\.venv\Scripts\pip install pyinstaller
.\build_exe.ps1 -Version 1.1.0
```
Output is written to `dist\TFT-Blacklist-Checker\TFT-Blacklist-Checker.exe` and `dist\TFT-Blacklist-Checker-v1.1.0-win64.zip`.
Run `powershell -ExecutionPolicy Bypass -File create_desktop_shortcut.ps1` to create a Desktop shortcut pointing directly to the built `.exe`.

---

## Hotkeys & Controls

| Trigger / Hotkey | Action |
| :--- | :--- |
| **Right-Click in PoE 2** *(auto)* | Waits `200ms`, extracts `AccountName#1234`, checks TFT API, shows click-through toast beside the scanned region. |
| **`F6`** | Manual scan on demand. |
| **`F9`** | Copy `!blacklist <AccountName#1234>` for the last detected player to clipboard. |
| **`F7`** | Toggle automatic right-click checks ON/OFF (handy while mapping). |
| **`F10`** | Clear the in-memory TFT API TTL cache. |
| **`Ctrl+Shift+R`** | Open the drag-to-select OCR region overlay. |
| **`Ctrl+F7`** | Toggle saving raw and preprocessed OCR crops into `debug/`. |

---

## TFT API & Toast States
- **Endpoint:** `GET https://api.tftrove.com/blacklist/check?term=<AccountName%231234>` (`4.5s` timeout, non-blocking background worker).
- **Green (`CLEAN`):** Not listed on TFT Blacklist (fades out after `3.8s`).
- **Red (`BLACKLISTED`):** Displays `Reason`, `Date`, and optional alert beep (stays visible `8.5s`).
- **Orange (`API ERROR` / `RATE LIMITED`):** Displays network/HTTP error instead of falsely reporting Clean, and is never cached.

### CLI Utilities
```powershell
TFT-Blacklist-Checker.exe --minimized
python main.py --check "Zeldriss#1589"
python main.py --test-toast
python main.py --no-gui
```

---

## Disclaimer
Not affiliated with Grinding Gear Games or The Forbidden Trove. Uses TFT's public blacklist check endpoint read-only. Licensed under the [MIT License](LICENSE).
