# TFT Blacklist Checker

[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6)](#installation)
[![License: MIT](https://img.shields.io/badge/license-MIT-C8A86B)](LICENSE)

A lightweight, strictly passive Windows desktop app and **click-through** in-game overlay for **Path of Exile 2** that checks players against **The Forbidden Trove (TFT) Public Blacklist API** in real time — supporting **Latin, Cyrillic, Chinese (Simplified & Traditional), Japanese (Kanji/Hiragana/Katakana), and Korean (Hangul)** account tags on CPU (zero OpenCV, no CUDA required).

---

## Features
- **Single-File Windows Installer (`TFT-Blacklist-Checker-Setup.exe`, ~30–35 MB):** Installs cleanly per-user with Start Menu & Desktop shortcuts and standard Windows Uninstall — zero Python setup required.
- **Built-In Auto-Updater:** Checks GitHub Releases automatically on launch (and on demand via **Check Updates**). One click downloads the new installer, verifies its SHA-256 checksum, installs silently, and relaunches — preserving your saved region, settings, and cached OCR models in `%APPDATA%\TFT-Blacklist-Checker`.
- **All-Script Local CPU OCR (Zero OpenCV):** Custom lightweight ONNX Runtime PP-OCRv5 engine supporting **Latin, Cyrillic, Chinese, Japanese, and Korean**. On first launch, the app automatically downloads the compact language models (~41 MB total) once into `%APPDATA%\TFT-Blacklist-Checker\models` and runs 100% offline thereafter.
- **Visual Drag-to-Select OCR Region:** Click **"Select Capture Region (Drag)"** (or press `Ctrl+Shift+R`) to draw a capture box over your PoE 2 UI, preview it anytime with a 2-second gold frame, or switch to **Around Cursor** mode in one click.
- **Auto-Check on Right-Click (PoE 2 Focused Only):** Passively listens for short right-clicks only while PoE 2 is focused (`200ms` render delay, filters out combat skill holds `>350ms` and drags `>16px`, stays completely silent when no `#1234` tag is present).
- **Near-Scan Click-Through Toasts:** Non-focus-stealing, click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`) fade-out popups placed right beside the scanned area with color-coded TFT status: **Green (`CLEAN • LINKED`)**, **Amber (`CLEAN • NOT LINKED`)**, and **Red (`BLACKLISTED` + reason & date)**.
- **System Tray + Hybrid Discord Clipboard:** Minimizes cleanly to the Windows System Tray and optionally copies `!blacklist AccountName#1234` to the clipboard (or on demand via `F9`).

---

## Safety & ToS Compliance
- **No** game memory reading or process injection
- **No** automated keyboard or mouse macros sent to PoE 2 or Discord
- **No** Discord tokens or self-botting
- Strictly passive Win32 window/process checks, passive input listeners, local CPU OCR, public HTTPS `GET https://api.tftrove.com/blacklist/check` requests, and local Windows clipboard management.

---

## Installation

### Option 1: Windows Installer (Recommended)
1. Download **`TFT-Blacklist-Checker-Setup-vX.Y.Z.exe`** from **[GitHub Releases](https://github.com/orhancelik1/tft-blacklist-checker/releases)**.
2. Run the installer (no administrator password required; installs cleanly to your user Programs folder).
3. Launch **TFT Blacklist Checker** — on first launch it downloads the multi-language OCR models (~41 MB) once and is then ready offline.
   - *Tip:* If Path of Exile 2 runs **as Administrator**, right-click the **TFT Blacklist Checker** shortcut → **Run as administrator** so Windows UIPI allows global hotkeys/clicks while the game is focused.
4. Run Path of Exile 2 in **Windowed** or **Windowed Fullscreen (Borderless)** mode.

### Option 2: Run from Source (Python 3.10+)
```powershell
git clone https://github.com/orhancelik1/tft-blacklist-checker.git
cd tft-blacklist-checker
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python main.py
```

### Build the Windows Installer Locally
Requires [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`):
```powershell
.\.venv\Scripts\pip install pyinstaller
.\build_exe.ps1
```
Produces `dist\TFT-Blacklist-Checker-Setup-vX.Y.Z.exe` and `dist\SHA256SUMS.txt`.

---

## Hotkeys & Controls

| Trigger / Hotkey | Action |
| :--- | :--- |
| **Right-Click in PoE 2** *(auto)* | Waits `200ms`, extracts `AccountName#1234` (Latin/Cyrillic/CN/JP/KR), checks TFT API, shows click-through toast beside the scanned region. |
| **`F6`** | Manual scan on demand. |
| **`F9`** | Copy `!blacklist <AccountName#1234>` for the last detected player to clipboard. |
| **`F7`** | Toggle automatic right-click checks ON/OFF (handy while mapping). |
| **`F10`** | Clear the in-memory TFT API TTL cache. |
| **`Ctrl+Shift+R`** | Open the drag-to-select OCR region overlay. |
| **`Ctrl+F7`** | Toggle saving raw and preprocessed OCR crops into `debug/`. |

---

## Disclaimer
Not affiliated with Grinding Gear Games or The Forbidden Trove. Uses TFT's public blacklist check endpoint read-only. Licensed under the [MIT License](LICENSE).
