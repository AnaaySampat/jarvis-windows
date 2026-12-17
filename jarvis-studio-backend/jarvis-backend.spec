# PyInstaller spec — one-folder bundle (dist/jarvis-backend/).
# Build: pyinstaller jarvis-backend.spec --noconfirm --clean
#
# "Balanced" build: bundles the full local voice stack (openWakeWord + its ONNX
# models and Piper neural TTS) AND browser
# control (Playwright), but EXCLUDES the multi-GB ML extras for camera-OCR
# (torch / easyocr / opencv). The camera-OCR feature degrades gracefully when
# those are absent (its import is guarded), and screen-vision uses the cloud.
#
# First-run browser/voice/STT assets are staged by scripts/package-backend.ps1
# under dist/jarvis-backend/preload-assets/. OCR libraries stay excluded.

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_submodules,
    collect_data_files,
    collect_dynamic_libs,
)

block_cipher = None
root = Path(SPECPATH)

# ── Python modules to force-include (hidden / dynamically imported) ──────────
hiddenimports = [
    *collect_submodules("actions"),
    *collect_submodules("llm"),
    *collect_submodules("server"),
    # Remote-control crypto identity. device_identity is imported at module top in
    # server/websocket_server.py, but main.py imports it lazily inside a function,
    # so force the package in. `cryptography`'s compiled Rust backend is exactly
    # the kind of binary-only import PyInstaller's static scan drops (C6) — collect
    # its submodules explicitly (PyInstaller's own cryptography hook adds the .pyd).
    *collect_submodules("autonomy"),
    *collect_submodules("cryptography"),
    *collect_submodules("wake_word"),
    *collect_submodules("transcription"),
    *collect_submodules("tts"),
    # Playwright drives browser control, but it's imported lazily INSIDE functions
    # (browser.py), so PyInstaller's static scan can miss the package entirely —
    # force the whole thing in. _impl._driver is what download-on-first-use calls
    # to fetch Chromium via the bundled Node driver. The driver binaries (node.exe
    # + package/cli.js) ride along via collect_data_files("playwright") below.
    *collect_submodules("playwright"),
    # NB: the local "ocr" package (easyocr/opencv camera feature) is intentionally
    # NOT collected — it's dropped in the balanced build and guarded at the call
    # site (main.py), so it fails with a friendly message instead of crashing.
    "jarvis_paths",
    "app_secrets",
    "storage",
    "camera_ocr",
    "provisioning",     # first-run asset download — root module, easily missed by the scan
    "telemetry",
    "weather",
    "places",
    "news",
    "memory_store",
    "reminders",
    "activity_timers",
    "gesture_actions",
    "routines",
    "playbooks",
    # Root modules main.py imports lazily (inside functions) or that are new.
    "heartbeat",
    "skill_files",
    "updates",
    "whatsapp_channel",
    "mcp_client",
    "memory_sync",
    "memory_digest",
    "turn_recorder",
    "websockets",
    "websockets.legacy",
    "websockets.legacy.server",
    "httpx",
    "httpx._transports",
    "httpx._transports.default",
    "anyio",
    "sniffio",
    "certifi",
    # ── local voice stack ──
    "openwakeword",
    "openwakeword.model",
    "onnxruntime",
    "pyaudio",
    "numpy",
    # offline STT fallback (faster-whisper → ctranslate2 + av)
    "av",
    # TTS
    "piper",
    "edge_tts",
    "pygame",
    "pyttsx3",
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    # misc features kept in balanced
    "psutil",
    "comtypes",
    "comtypes.client",
    "pycaw",
    "qrcode",
    "mss",
    "pypdf",
    "fpdf",
    "fpdf.fpdf",
    "send2trash",
    "spotipy",
    "pygetwindow",
    "pyperclip",
    "PIL",
    "PIL.Image",
    "google.auth",
    "google.auth.transport.requests",
    "uiautomation",
    "pyautogui",
    # "send this to the TV": Windows' media controls (actions/now_playing.py)
    "winrt.windows.media.control",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "cv2",
    "pynvml",
]

# ── Data files & native libs the above packages load at runtime ─────────────
datas = [("chrome-extension", "chrome-extension")]   # Settings ▸ Connectors ▸ Chrome
# The phone ↔ PC contracts (contract_schema.py reads them from sys._MEIPASS/contracts).
datas += [(str(root.parent / "contracts" / n), f"contracts/{n}")
          for n in ("pc-tools-v1", "devices-v1")]
binaries = []

# openWakeWord ships its melspectrogram / embedding / "hey_jarvis" ONNX models as
# package data — without these the wake word silently never fires. (Pre-fetch with
# `python -m openwakeword.utils.download_models` before building; package-backend
# does this automatically.)
datas += collect_data_files("openwakeword")

# Piper needs its bundled assets (espeak-ng phoneme data, etc.). Playwright ships
# its node-based driver as package data — without it the frozen browser can't
# launch. (The Chromium binary itself stays in the user's `playwright install`
# cache, %LOCALAPPDATA%\ms-playwright, which the frozen app reads at runtime.)
for pkg in ("piper", "piper_phonemize", "espeakng_loader", "playwright"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

# WhatsApp channel (optional): neonize loads its Go core with ctypes from its own
# package folder (neonize-windows-amd64.dll), and python-magic-bin ships libmagic's
# DLL and database the same way. Missing → the channel says to pip install neonize.
# MCP servers (optional, mcp_client.py): the SDK is imported lazily, and its 2.x wire
# types live in a sibling package (mcp_types).
for pkg in ("mcp", "mcp_types"):
    try:
        hiddenimports += collect_submodules(pkg)
        datas += collect_data_files(pkg)
    except Exception:
        pass

for pkg in ("neonize", "magic"):
    try:
        hiddenimports += collect_submodules(pkg)
        # neonize's protobuf modules import each other as top-level packages ("from
        # waAdv import WAAdv_pb2") after putting neonize/proto on sys.path, which the
        # import scan can't follow: ship its .py files so that path has them.
        datas += collect_data_files(pkg, include_py_files=(pkg == "neonize"))
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

# Native runtime libraries (DLLs) for the ONNX / PyAV backends.
for pkg in ("onnxruntime", "av", "piper", "cv2"):
    try:
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

# ── Exclude the multi-GB extras (balanced build) ────────────────────────────
excludes = [
    "faster_whisper", "ctranslate2", "tokenizers", "huggingface_hub",
    "torch", "torchvision", "torchaudio",
    "easyocr",
    "ocr",          # local camera-OCR package (guarded; feature dropped)
    "matplotlib",
    "pandas",
    "tkinter",
    "PyQt5", "PySide2", "PySide6", "PyQt6",
    "IPython", "notebook",
]
# NB: scipy + scikit-learn are intentionally KEPT — openWakeWord's __init__
# imports its training module (custom_verifier_model), which needs both just to
# `import openwakeword`. Excluding them would break wake-word detection.

a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="jarvis-backend",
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
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="jarvis-backend",
)
