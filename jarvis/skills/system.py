"""
system.py - volume, brightness, music controls, screenshots and locking.

The actual OS-specific work is in os_helper.py; this file turns it into
spoken replies.
"""

from datetime import datetime
from pathlib import Path

from jarvis import os_helper

STEP = 10   # "volume up" / "brighter" changes by 10%
SCREENSHOT_DIR = Path.home() / "Pictures" / "Jarvis"


# ---------- volume ----------

def volume_up(title: str) -> str:
    os_helper.change_volume(+STEP)
    return f"Volume up, {title}."


def volume_down(title: str) -> str:
    os_helper.change_volume(-STEP)
    return f"Volume down, {title}."


def volume_set(percent: str, title: str) -> str:
    value = min(100, int(percent))
    os_helper.set_volume(value)
    return f"Volume set to {value} percent, {title}."


def mute(title: str) -> str:
    os_helper.set_mute(True)
    return f"Muted, {title}."


def unmute(title: str) -> str:
    os_helper.set_mute(False)
    return f"Sound is back on, {title}."


# ---------- brightness ----------

def brightness_up(title: str) -> str:
    value = min(100, os_helper.get_brightness() + STEP)
    os_helper.set_brightness(value)
    return f"Brightness up to {value} percent, {title}."


def brightness_down(title: str) -> str:
    value = max(5, os_helper.get_brightness() - STEP)   # never fully black: you couldn't see to fix it
    os_helper.set_brightness(value)
    return f"Brightness down to {value} percent, {title}."


def brightness_set(percent: str, title: str) -> str:
    value = min(100, max(5, int(percent)))
    os_helper.set_brightness(value)
    return f"Brightness set to {value} percent, {title}."


# ---------- music ----------

MEDIA_REPLIES = {"play": "Playing", "pause": "Paused", "next": "Next track",
                 "previous": "Previous track"}


def media(action: str, title: str) -> str:
    if os_helper.media(action):
        return f"{MEDIA_REPLIES[action]}, {title}."
    return f"Nothing is playing right now, {title}."


# ---------- screenshot and lock ----------

def screenshot(title: str) -> str:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SCREENSHOT_DIR / f"screenshot_{datetime.now():%Y-%m-%d_%H-%M-%S}.png"
    if os_helper.take_screenshot(path):
        return f"Screenshot saved in Pictures, Jarvis folder, {title}."
    return (f"Sorry {title}, I can't take screenshots here yet. "
            "Please install gnome-screenshot.")


def lock(title: str) -> str:
    os_helper.lock_screen()
    return f"Locking the screen, {title}."
