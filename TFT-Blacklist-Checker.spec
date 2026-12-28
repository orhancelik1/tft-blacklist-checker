# -*- mode: python ; coding: utf-8 -*-
"""Ultra-slim PyInstaller spec for TFT-Blacklist-Checker.exe (Zero OpenCV, Zero RapidOCR).

PP-OCRv5 multi-script ONNX models are downloaded once into %APPDATA%\\TFT-Blacklist-Checker\\models
on first launch and preserved across all future auto-updates.
"""

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = [
    ("assets/app_icon.ico", "assets"),
    ("config.json", "."),
]
datas += collect_data_files("onnxruntime")

binaries = []
binaries += collect_dynamic_libs("onnxruntime")

hiddenimports = [
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "pystray._win32",
    "PIL._tkinter_finder",
    "onnxruntime",
]

block_cipher = None

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "cv2",
        "rapidocr",
        "shapely",
        "pyclipper",
        "omegaconf",
        "yaml",
        "torch",
        "torchvision",
        "torchaudio",
        "matplotlib",
        "scipy",
        "pandas",
        "pytest",
        "IPython",
        "jupyter",
        "PIL._avif",
        "PIL.AvifImagePlugin",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Strip unused optional Pillow codecs (e.g. 7.5 MB _avif.pyd) to keep the installer tiny
a.binaries = [
    b for b in a.binaries if "_avif" not in b[0].lower() and "opencv" not in b[0].lower()
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TFT-Blacklist-Checker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/app_icon.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TFT-Blacklist-Checker",
)
