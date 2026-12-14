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
