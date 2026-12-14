"""
os_helper.py - the ONLY place where Jarvis checks which operating system it is on.

Rule from CLAUDE.md: every OS-specific call lives here, with both a Windows
and a Linux branch. Other files import these helpers instead of checking the
OS themselves. Later steps will add things like shutdown(), open_app(), etc.
"""

import platform


def is_windows() -> bool:
    """Return True on Windows, False otherwise (Ubuntu/Linux)."""
    # platform.system() returns "Windows", "Linux" or "Darwin" (macOS).
    return platform.system() == "Windows"


def os_name() -> str:
    """A friendly name for logs, e.g. 'Windows' or 'Linux'."""
    if is_windows():
        return "Windows"
    else:
        return "Linux"


def prepare_thread_for_offline_voice() -> None:
    """
    Call this at the start of any background thread that uses pyttsx3.

    Windows: pyttsx3 talks to the SAPI5 voice through "COM", and every thread
    that uses COM must switch it on first, or it fails with
    "CoInitialize has not been called".
    Linux: pyttsx3 uses espeak-ng, which needs no setup, so we do nothing.
    """
    if is_windows():
        import ctypes  # imported here because windll only exists on Windows
        ctypes.windll.ole32.CoInitialize(None)
    else:
        pass  # nothing needed for espeak-ng on Linux
