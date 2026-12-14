"""
location.py - which city you're in, for the weather and the local news.

    "I'm in Chennai" / "set my location to Chennai"  -> set_location()
    "Where am I?"                                    -> where_am_i()
    current_city()  -> (city, source), source is "you", "settings" or "internet"

A city you say out loud is saved in ~/Jarvis/state.json (see state.py) with today's date,
and only counts for the rest of that day: after midnight Jarvis goes back to
news.get_location(), which uses location_override from config.yaml if you set
one, or else looks you up from your internet address (cached for 1 hour).
"""

import re
from datetime import date

from jarvis import news
from jarvis.logger import get_logger
from jarvis.state import read_state, write_state

log = get_logger(__name__)

# "I'm in a meeting" isn't a city. A city can't start with these words.
NOT_A_CITY = {"a", "an", "the", "my", "your", "this", "that", "trouble", "bed", "class", "love"}


def _today() -> str:
    return date.today().isoformat()      # e.g. "2026-12-14"; a function so tests can change "today"


# ---------- finding the city ----------

def _spoken_city_for_today():
    """The city you said today, or None (never set, or set on an earlier day)."""
    saved = read_state().get("location")
    if saved and saved.get("date") == _today():
        return saved["city"]
    return None


def current_city():
    """Returns (city, source): source is "you" (said today), "settings" or "internet"."""
    city = _spoken_city_for_today()
    if city:
        return city, "you"
    # news.get_location() knows about location_override and the 1-hour cache.
    source = "settings" if news.location_override() else "internet"
    return news.get_location()["city"], source


# ---------- the commands ----------

def set_location(city: str, title: str):
    """Returns a reply, or None if this doesn't look like a city ("I'm in a meeting")."""
    city = city.strip(" .")
    words = city.split()
    if not words or words[0] in NOT_A_CITY or len(words) > 3 or not re.fullmatch(r"[a-z .'-]+", city):
        return None
    city = city.title()          # "new delhi" -> "New Delhi"
    state = read_state()
    state["location"] = {"city": city, "date": _today()}
    write_state(state)
    log.info("location set to %s for today", city)
    return f"Got it, {title}. You're in {city} until midnight."


def where_am_i(title: str) -> str:
    city, source = current_city()
    if source == "you":
        return f"You're in {city}, {title}. You told me that today."
    if source == "settings":
        return f"You're in {city}, {title}, going by your settings."
    return f"You're in {city}, {title}, going by your internet connection."
