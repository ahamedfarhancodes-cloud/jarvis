"""time_date.py - "what time is it", "what's the date", "what day is it"."""

from datetime import datetime


def _now() -> datetime:
    return datetime.now()   # a separate function so tests can pretend it's another time


def tell_time(title: str) -> str:
    now = _now()
    hour = now.hour % 12        # 13 -> 1, 0 -> 0 ...
    if hour == 0:
        hour = 12               # ... and midnight/noon are 12, not 0
    return f"It's {hour}:{now:%M %p}, {title}."   # e.g. "It's 5:07 PM, sir."


def tell_date(title: str) -> str:
    now = _now()
    return f"Today is {now:%A}, {now.day} {now:%B %Y}, {title}."


def tell_day(title: str) -> str:
    return f"It's {_now():%A}, {title}."
