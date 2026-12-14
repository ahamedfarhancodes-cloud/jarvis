"""
reminders.py - timers ("set a timer for 20 minutes") and reminders
("remind me to call mom at 5 pm", "remind me in 10 minutes to stretch").

    add_timer(text, title)      -> reply
    add_reminder(text, title)   -> reply
    start(title)                 start the background thread that announces due ones
    stop()

Every timer and reminder is saved in ~/Jarvis/reminders.json, so they survive
a restart. Ones that came due while Jarvis was off are announced at start-up.
When one is due, Jarvis shows a desktop notification (plyer) and says it.
"""

import json
import re
import threading
import uuid
import warnings
from datetime import datetime, timedelta
from pathlib import Path

from jarvis.logger import get_logger

log = get_logger(__name__)

REMINDERS_FILE = Path.home() / "Jarvis" / "reminders.json"
CHECK_EVERY = 1.0          # seconds between "is anything due?" checks

_lock = threading.Lock()   # the file is used by the main thread AND the reminder thread
_stop = threading.Event()
_thread = None


# ---------- understanding times ----------

NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
TENS_WORDS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60}

UNIT = r"(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)"
# One or more "<number> <unit>" pieces: "20 minutes", "1 hour and 30 minutes".
DURATION_RE = re.compile(rf"\d+\s*{UNIT}(?:\s*,?\s*(?:and\s*)?\d+\s*{UNIT})*")
# "at 5", "at 5 pm", "at 5:30 pm", "at 17:00", "at noon".
CLOCK_RE = re.compile(r"\bat (\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\b|\bat (noon|midnight)\b")


def normalise(text: str) -> str:
    """
    Make time phrases easy to match:
    "Twenty-five minutes" -> "25 minutes", "half an hour" -> "30 minutes",
    "an hour" -> "1 hour", "5 p.m." -> "5 pm".
    """
    text = text.lower()
    text = re.sub(r"\b([ap])\.?\s?m\b\.?", r"\1m", text)        # p.m. / p m / pm -> pm
    text = text.replace("-", " ")

    # "twenty five" -> 25, "twenty" -> 20
    def tens(match):
        value = TENS_WORDS[match.group(1)]
        if match.group(2):
            value += NUMBER_WORDS[match.group(2)]
        return str(value)
    units_alternatives = "|".join(k for k in NUMBER_WORDS if NUMBER_WORDS[k] < 10)
    text = re.sub(rf"\b({'|'.join(TENS_WORDS)})(?:\s+({units_alternatives}))?\b", tens, text)
    # "five" -> 5
    text = re.sub(rf"\b({'|'.join(NUMBER_WORDS)})\b", lambda m: str(NUMBER_WORDS[m.group(1)]), text)

    text = re.sub(r"\ban hour and a half\b", "90 minutes", text)
    text = re.sub(r"\bhalf an hour\b", "30 minutes", text)
    text = re.sub(rf"\ban? ({UNIT})\b", r"1 \1", text)            # "a minute" -> "1 minute"
    return re.sub(r"\s+", " ", text).strip()


def duration_seconds(phrase: str) -> int:
    """'1 hour and 30 minutes' -> 5400."""
    total = 0
    for number, unit in re.findall(r"(\d+)\s*(h|m|s)", phrase):
        total += int(number) * {"h": 3600, "m": 60, "s": 1}[unit]
    return total


def describe_duration(seconds: int) -> str:
    """5400 -> '1 hour 30 minutes'."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    for value, word in [(hours, "hour"), (minutes, "minute"), (secs, "second")]:
        if value:
            parts.append(f"{value} {word}{'' if value == 1 else 's'}")
    return " ".join(parts) or "0 seconds"


def describe_clock(when: datetime) -> str:
    """A time of day to speak: '5:00 PM'."""
    hour = when.hour % 12
    if hour == 0:
        hour = 12
    return f"{hour}:{when:%M %p}"


def find_clock_time(text: str, now: datetime):
    """
    Find "at 5 pm" (etc.) in text. Returns (datetime, matched_text) or (None, None).
    Times that have already passed today mean tomorrow.
    """
    match = CLOCK_RE.search(text)
    if not match:
        return None, None
    if match.group(4):                                   # noon / midnight
        hour, minute = (12, 0) if match.group(4) == "noon" else (0, 0)
        candidates = [now.replace(hour=hour, minute=minute, second=0, microsecond=0)]
    else:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
        ampm = match.group(3)
        if hour > 23 or minute > 59:
            return None, None
        if ampm == "pm" and hour < 12:
            hour += 12
        if ampm == "am" and hour == 12:
            hour = 0
        base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        candidates = [base]
        if ampm is None and hour < 12:
            # "at 5" with no am/pm: whichever 5 o'clock comes next.
            candidates.append(base + timedelta(hours=12))

    if "tomorrow" in text:
        when = candidates[0] + timedelta(days=1)
    else:
        upcoming = [c for c in candidates if c > now]
        when = min(upcoming) if upcoming else candidates[0] + timedelta(days=1)
    return when, match.group(0)


# ---------- saving and loading ----------

def _load() -> list[dict]:
    if not REMINDERS_FILE.exists():
        return []
    try:
        return json.loads(REMINDERS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.exception("reminders.json is damaged; starting with an empty list")
        return []


def _save(items: list[dict]) -> None:
    REMINDERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Write a temporary file and then rename it, so a crash halfway through
    # never leaves a half-written (unreadable) reminders file.
    temp = REMINDERS_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(items, indent=2), encoding="utf-8")
    temp.replace(REMINDERS_FILE)


def _add(when: datetime, kind: str, label: str) -> None:
    with _lock:
        items = _load()
        items.append({"id": uuid.uuid4().hex[:8], "due": when.isoformat(timespec="seconds"),
                      "kind": kind, "label": label})
        _save(items)
    log.info("%s set for %s: %s", kind, when, label)


# ---------- the commands ----------

def add_timer(text: str, title: str, now: datetime = None) -> str:
    now = now or datetime.now()
    match = DURATION_RE.search(normalise(text))
    if not match:
        return f"How long should the timer be, {title}?"
    seconds = duration_seconds(match.group(0))
    if seconds <= 0:
        return f"How long should the timer be, {title}?"
    label = describe_duration(seconds)
    _add(now + timedelta(seconds=seconds), "timer", label)
    return f"Timer set for {label}, {title}."


def add_reminder(text: str, title: str, now: datetime = None) -> str:
    """text is everything after "remind me", e.g. "to call mom at 5 pm"."""
    now = now or datetime.now()
    text = normalise(text)

    # When? Either "in <duration>" or "at <time>".
    when, time_words, spoken_when = None, None, None
    duration = re.search(rf"\b(?:in|after) ({DURATION_RE.pattern})", text)
    if duration:
        seconds = duration_seconds(duration.group(1))
        when, time_words = now + timedelta(seconds=seconds), duration.group(0)
        spoken_when = f"in {describe_duration(seconds)}"
    else:
        when, time_words = find_clock_time(text, now)
        if when:
            day = "tomorrow " if when.date() > now.date() else ""
            spoken_when = f"{day}at {describe_clock(when)}"
    if when is None:
        return f"When should I remind you, {title}?"

    # What? Whatever is left once the time words are removed.
    task = text.replace(time_words, " ").replace("tomorrow", " ")
    task = re.sub(r"\s+", " ", task).strip(" .,")
    task = re.sub(r"^(?:to|that|about|me to)\s+", "", task)
    if not task:
        task = "this"
    _add(when, "reminder", task)
    return f"Okay {title}, I'll remind you {spoken_when}."


def due_message(item: dict, title: str) -> str:
    if item["kind"] == "timer":
        return f"{title.capitalize()}, your {item['label']} timer is done."
    return f"Reminder, {title}: {item['label']}."


# ---------- the background thread ----------

def _notify(message: str) -> None:
    """Desktop notification. plyer picks the right method on Ubuntu and Windows."""
    try:
        from plyer import notification
        with warnings.catch_warnings():
            # On Ubuntu, plyer warns that the optional "dbus" package is missing,
            # then uses the notify-send program instead, which works fine.
            warnings.filterwarnings("ignore", message=".*dbus.*")
            notification.notify(title="Jarvis", message=message, app_name="Jarvis", timeout=10)
    except Exception:
        log.exception("desktop notification failed")


def _announce(message: str) -> None:
    _notify(message)
    try:
        from jarvis import speech   # imported here so tests don't need speakers
        speech.speak(message)
    except Exception:
        log.exception("could not speak reminder")


def take_due(now: datetime = None) -> list[dict]:
    """Remove and return everything that is due now (or overdue)."""
    now = now or datetime.now()
    with _lock:
        items = _load()
        due = [i for i in items if datetime.fromisoformat(i["due"]) <= now]
        if due:
            _save([i for i in items if i not in due])
    return due


def _loop(title: str) -> None:
    while not _stop.wait(CHECK_EVERY):   # wait() returns True when stop() is called
        try:
            for item in take_due():
                log.info("due: %s", item)
                _announce(due_message(item, title))
        except Exception:
            log.exception("reminder check failed")   # never let this thread die


def start(title: str) -> None:
    global _thread
    if _thread is not None:
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(title,), daemon=True, name="reminders")
    _thread.start()


def stop() -> None:
    global _thread
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=2)
    _thread = None
