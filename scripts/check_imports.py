"""
check_imports.py - tries to import every library Jarvis needs and reports which work.

Run from the project root:  python scripts/check_imports.py
"""

import importlib
import sys
from pathlib import Path

# Let this script find the "jarvis" package in the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# (name to import, what it's for)
MODULES = [
    ("openwakeword", "wake word"),
    ("onnxruntime", "runs wake word models"),
    ("sounddevice", "microphone"),
    ("numpy", "audio arrays"),
    ("faster_whisper", "speech to text"),
    ("edge_tts", "online voice"),
    ("pyttsx3", "offline voice"),
    ("miniaudio", "decodes the voice audio"),
    ("webview", "HUD window (pywebview)"),
    ("yaml", "config file"),
    ("requests", "web requests"),
    ("feedparser", "news feeds"),
    ("pypdf", "reading PDF shortcuts"),
    ("psutil", "boot time (greet once per boot)"),
    ("jarvis.config", "our config loader"),
    ("jarvis.logger", "our logging"),
    ("jarvis.os_helper", "our OS helper"),
    ("jarvis.main", "entry point"),
]

failed = 0
for name, purpose in MODULES:
    try:
        importlib.import_module(name)
        print(f"  OK    {name:<18} ({purpose})")
    except Exception as e:  # some libraries raise OSError, not ImportError, when a system lib is missing
        failed += 1
        print(f"  FAIL  {name:<18} ({purpose}): {e}")

print()
print("All imports OK." if failed == 0 else f"{failed} import(s) failed.")
sys.exit(1 if failed else 0)
