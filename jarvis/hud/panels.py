"""
panels.py - collects what the HUD's side panels show and sends it with hud.update_panel().

    start()   start the two background threads below (main.py calls it once)

Fast thread, every 2 seconds:
    "stats"  CPU, RAM, disk, battery (psutil) and Wi-Fi (os_helper.wifi_status, every 10 s)
    "todo"   your notes (notes_file), as the to-do list
    "jobs"   running Claude builds and research ("Building todo-app... 2 min")
Slow thread (needs the internet), every 30 minutes, or 5 minutes after a failure:
    "weather"  now + 2-day forecast for your city
    "news"     top 5 headlines

The clock and date are drawn by the page itself, so they need nothing from here.
Nothing is collected while the HUD window is closed.
"""

import threading
import time
from pathlib import Path

import psutil

from jarvis import claude_bridge, news, os_helper
from jarvis.hud import hud
from jarvis.logger import get_logger
from jarvis.skills import location, notes, weather

log = get_logger(__name__)

FAST_SECONDS = 2
WIFI_SECONDS = 10           # asking nmcli/netsh every 2 s would be wasteful
SLOW_SECONDS = 30 * 60      # weather and news don't change quickly
RETRY_SECONDS = 5 * 60      # after a failure (e.g. no internet yet)
TODO_COUNT = 8              # how many notes fit in the panel

_started = False


def start() -> None:
    """Start collecting. Safe to call twice (only starts once)."""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_fast_loop, daemon=True, name="hud-fast").start()
    threading.Thread(target=_slow_loop, daemon=True, name="hud-slow").start()


# ---------- what each panel shows ----------

def system_stats(wifi) -> dict:
    """CPU, RAM and disk in percent; battery and Wi-Fi may be None (a desktop has no battery)."""
    battery = psutil.sensors_battery()
    return {
        # interval=None: the CPU use since the last call, without waiting.
        "cpu": round(psutil.cpu_percent(interval=None)),
        "ram": round(psutil.virtual_memory().percent),
        # The disk your home folder is on (works the same on Ubuntu and Windows).
        "disk": round(psutil.disk_usage(str(Path.home())).percent),
        "battery": None if battery is None else {"percent": round(battery.percent),
                                                 "plugged": bool(battery.power_plugged)},
        "wifi": None if wifi is None else {"name": wifi[0], "signal": wifi[1]},
    }


def todo_list() -> list[str]:
    """The newest notes, newest first."""
    return list(reversed(notes.note_texts()[-TODO_COUNT:]))


def weather_panel() -> dict:
    city, _source = location.current_city()
    return weather.forecast(city)


def news_panel() -> list[dict]:
    return news.top_headlines(5)


# ---------- the loops ----------

def _fast_loop() -> None:
    wifi = None
    last_wifi = 0.0
    while True:
        try:
            if hud.is_running():
                if time.monotonic() - last_wifi >= WIFI_SECONDS:
                    wifi = os_helper.wifi_status()
                    last_wifi = time.monotonic()
                hud.update_panel("stats", system_stats(wifi))
                hud.update_panel("todo", todo_list())
                hud.update_panel("jobs", claude_bridge.job_lines())
        except Exception:
            # Never let one bad reading stop the panels for good.
            log.exception("could not update the HUD's stats")
        time.sleep(FAST_SECONDS)


def _slow_loop() -> None:
    while True:
        if not hud.is_running():
            time.sleep(FAST_SECONDS)
            continue
        wait = SLOW_SECONDS
        for name, collect in (("weather", weather_panel), ("news", news_panel)):
            try:
                data = collect()
                if data:
                    hud.update_panel(name, data)
                else:
                    wait = RETRY_SECONDS
            except Exception:
                log.warning("could not get the HUD's %s", name, exc_info=True)
                wait = RETRY_SECONDS
        time.sleep(wait)
