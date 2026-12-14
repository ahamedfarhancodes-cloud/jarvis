"""
state.py - small settings Jarvis remembers between runs, in ~/Jarvis/state.json.

    read_state()          -> the whole dict ({} if the file doesn't exist yet)
    write_state(state)    save the whole dict

Several features share this one file, each under its own key:
    "location"        the city you said today (skills/location.py)
    "active_project"  the build project follow-ups go to (claude_bridge.py)
    "last_greeted_boot"  when the laptop booted the last time Jarvis greeted you (main.py)
So always read, change your key, and write the whole dict back.
"""

import json
import threading
from pathlib import Path

from jarvis.logger import get_logger

log = get_logger(__name__)

STATE_FILE = Path.home() / "Jarvis" / "state.json"

# Background threads may save at the same time as the main thread.
_lock = threading.Lock()


def read_state() -> dict:
    with _lock:
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError:
            log.exception("state.json is damaged; ignoring it")
            return {}


def write_state(state: dict) -> None:
    with _lock:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = STATE_FILE.with_suffix(".tmp")     # write then rename: never half-written
        temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        temp.replace(STATE_FILE)
