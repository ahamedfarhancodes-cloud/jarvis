"""
hud_control.py - "show HUD", "hide HUD" and "HUD on top".

On Windows the HUD normally sits behind your other windows, like a live wallpaper;
"HUD on top" brings it in front of them until you say "show HUD" again.
On Ubuntu it's a normal full-screen window; "HUD on top" keeps it above the rest.
"""

from jarvis.hud import hud


def show(title: str) -> str:
    if hud.show():
        return f"HUD is up, {title}."
    return f"Sorry {title}, the HUD couldn't open. The details are in hud.log."


def hide(title: str) -> str:
    if hud.hide():
        return f"HUD hidden, {title}."
    return f"The HUD isn't open, {title}."


def on_top(title: str) -> str:
    if hud.on_top():
        return f"HUD on top, {title}."
    return f"Sorry {title}, the HUD couldn't open. The details are in hud.log."
