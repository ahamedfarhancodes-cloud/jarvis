"""
location.py - which city you're in, for the weather (and the news later).

    "I'm in Chennai" / "set my location to Chennai"  -> set_location()
    "Where am I?"                                    -> where_am_i()
    current_city()  -> (city, source), source is "you" or "internet"

A city you say out loud is saved in ~/Jarvis/state.json with today's date,
and only counts for the rest of that day: after midnight Jarvis goes back to
looking you up from your internet address (ipinfo.io). That lookup is
remembered for 1 hour in ~/Jarvis/location.json so we don't ask every time.
"""

import json
import re
import time
from datetime import date
from pathlib import Path

import requests

from jarvis.logger import get_logger

log = get_logger(__name__)

STATE_FILE = Path.home() / "Jarvis" / "state.json"
CACHE_FILE = Path.home() / "Jarvis" / "location.json"
CACHE_SECONDS = 3600

# "I'm in a meeting" isn't a city. A city can't start with these words.
NOT_A_CITY = {"a", "an", "the", "my", "your", "this", "that", "trouble", "bed", "class", "love"}


def _today() -> str:
    return date.today().isoformat()      # e.g. "2026-12-14"; a function so tests can change "today"


# ---------- state.json (small saved settings; more may join later) ----------

def _read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        log.exception("state.json is damaged; ignoring it")
        return {}


def _write_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_FILE.with_suffix(".tmp")     # write then rename: never half-written
    temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temp.replace(STATE_FILE)


# ---------- finding the city ----------

def _spoken_city_for_today():
    """The city you said today, or None (never set, or set on an earlier day)."""
    saved = _read_state().get("location")
    if saved and saved.get("date") == _today():
        return saved["city"]
    return None


def _city_from_internet() -> str:
    """Look the city up from your internet address, remembered for an hour."""
    if CACHE_FILE.exists():
        try:
            cached = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if time.time() - cached["saved_at"] < CACHE_SECONDS:
                return cached["city"]
        except (json.JSONDecodeError, KeyError):
            pass   # damaged cache: just look it up again

    city = requests.get("https://ipinfo.io/json", timeout=5).json()["city"]
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps({"city": city, "saved_at": time.time()}), encoding="utf-8")
    return city


def current_city():
    """Returns (city, source): source is "you" (said today) or "internet"."""
    city = _spoken_city_for_today()
    if city:
        return city, "you"
    return _city_from_internet(), "internet"


# ---------- the commands ----------

def set_location(city: str, title: str):
    """Returns a reply, or None if this doesn't look like a city ("I'm in a meeting")."""
    city = city.strip(" .")
    words = city.split()
    if not words or words[0] in NOT_A_CITY or len(words) > 3 or not re.fullmatch(r"[a-z .'-]+", city):
        return None
    city = city.title()          # "new delhi" -> "New Delhi"
    state = _read_state()
    state["location"] = {"city": city, "date": _today()}
    _write_state(state)
    log.info("location set to %s for today", city)
    return f"Got it, {title}. You're in {city} until midnight."


def where_am_i(title: str) -> str:
    city, source = current_city()
    if source == "you":
        return f"You're in {city}, {title}. You told me that today."
    return f"You're in {city}, {title}, going by your internet connection."
