"""
weather.py - "what's the weather", "what's the weather in Chennai".

City: the one you named in the question, otherwise location.current_city()
(the city you told Jarvis today, or else one looked up from the internet).
Weather: wttr.in, a free weather service that needs no account.
"""

import re
from urllib.parse import quote

import requests

from jarvis.logger import get_logger
from jarvis.skills import location

log = get_logger(__name__)


def _degrees(text: str) -> int:
    """'+31°C' -> 31."""
    return int(re.search(r"-?\d+", text).group(0))


def _fetch(city: str):
    """Ask wttr.in. Returns (condition, temperature, feels like), e.g. ("partly cloudy", 31, 35)."""
    # format: %C = condition ("Partly cloudy"), %t = temperature, %f = "feels like".
    # "m" = metric units (Celsius).
    url = f"https://wttr.in/{quote(city)}?format=%C|%t|%f&m"
    reply = requests.get(url, timeout=10)
    reply.raise_for_status()
    condition, temperature, feels_like = reply.text.strip().split("|")
    return condition.strip().lower(), _degrees(temperature), _degrees(feels_like)


def conditions(city: str) -> str:
    """A short phrase for the start-up greeting: "partly cloudy and 31 degrees"."""
    condition, temp, _feels = _fetch(city)
    return f"{condition} and {temp} degrees"


def weather(city: str, title: str) -> str:
    """city may be None, meaning "where I am"."""
    if not city:
        city, _source = location.current_city()
    condition, temp, feels = _fetch(city)

    sentence = f"It's {condition} and {temp} degrees in {city.title()}, {title}."
    if abs(feels - temp) >= 2:
        sentence += f" It feels like {feels}."
    return sentence
