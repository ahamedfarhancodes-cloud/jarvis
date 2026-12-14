"""
reminders.py - timers ("set a timer for 20 minutes") and reminders
("remind me to call mom at 5 pm", "remind me in 10 minutes to stretch").

    add_timer(text, title)        -> reply
    add_reminder(text, title)     -> reply
    list_reminders(title)         "list my reminders"
    cancel_reminder(about, title) "cancel the reminder about mom"
    clear_reminders(title)        "clear all reminders"
    take_next_due()               remove and return ONE due item (announcements.py says it)
    take_missed(title)            at start-up: the ones that came due while Jarvis was off

Every timer and reminder is saved in ~/Jarvis/reminders.json, so they survive
a restart. This file never speaks: announcements.py says due ones on the main
thread when Jarvis is quiet, so a reminder can't talk over anything.
A due item is removed from the file BEFORE it is said, so it's said only once.
"""

import difflib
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

# The file is used by the main thread and by announcements, maybe from different threads.
_lock = threading.Lock()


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


# "for" + something that can only be a clock time: "for 5 pm", "for 5:30", "for noon".
# A bare number isn't enough: "for 2" (a table for 2) and "for 5 minutes" aren't times.
FOR_CLOCK_RE = re.compile(r"\bfor (?=(?:\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)|\d{1,2}[:.]\d{2}|noon|midnight)\b)")


def for_means_at(text: str) -> str:
    """ "remind me for 5 pm to call mom" -> "remind me at 5 pm to call mom"."""
    return FOR_CLOCK_RE.sub("at ", text)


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
    text = for_means_at(normalise(text))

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
    # "for tomorrow at 9 to call mom" leaves "for to call mom": strip all the lead-in words.
    task = re.sub(r"^(?:(?:for|to|that|about|me to)\s+)+", "", task)
    if not task:
        task = "this"
    _add(when, "reminder", task)
    return f"Okay {title}, I'll remind you {spoken_when}."


def due_message(item: dict, title: str) -> str:
    if item["kind"] == "timer":
        return f"{title.capitalize()}, your {item['label']} timer is done."
    return f"Reminder, {title}: {item['label']}."


# ---------- notifications and due items ----------

def notify(message: str) -> None:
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


def take_next_due(now: datetime = None):
    """
    Remove the earliest item that is due now and return it (None if nothing is due).
    The file is saved BEFORE the caller says it, so it can never be said twice:
    not by the next check, and not after a restart.
    """
    now = now or datetime.now()
    with _lock:
        items = _load()
        due = [i for i in items if datetime.fromisoformat(i["due"]) <= now]
        if not due:
            return None
        first = min(due, key=lambda i: i["due"])
        _save([i for i in items if i["id"] != first["id"]])
    return first


def take_due(now: datetime = None) -> list[dict]:
    """Remove and return everything that is due now (or overdue)."""
    taken = []
    while True:
        item = take_next_due(now)
        if item is None:
            return taken
        taken.append(item)


def describe_when(when: datetime, now: datetime) -> str:
    """'at 5:00 PM', 'tomorrow at 9:00 AM', 'yesterday at ...' or 'on Friday at ...'."""
    days = (when.date() - now.date()).days
    clock = f"at {describe_clock(when)}"
    if days == 0:
        return clock
    if days == 1:
        return f"tomorrow {clock}"
    if days == -1:
        return f"yesterday {clock}"
    return f"on {when:%A} {clock}"


def missed_message(item: dict, title: str, now: datetime) -> str:
    when = describe_when(datetime.fromisoformat(item["due"]), now)
    if item["kind"] == "timer":
        return f"Your {item['label']} timer went off {when} while I was off, {title}."
    return f"You missed a reminder {when}: {item['label']}."


def take_missed(title: str, now: datetime = None) -> list[str]:
    """
    At start-up: remove everything that came due while Jarvis was off and
    return one sentence for each ("You missed a reminder at 3:00 PM: call dad.").
    """
    now = now or datetime.now()
    return [missed_message(item, title, now) for item in take_due(now)]


# ---------- list, cancel, clear ----------

MAX_LISTED = 5   # spoken replies stay short: name at most this many


def _upcoming_reminders() -> list[dict]:
    with _lock:
        items = _load()
    return sorted((i for i in items if i["kind"] == "reminder"), key=lambda i: i["due"])


def _join_words(phrases: list[str]) -> str:
    """['a'] -> 'a';  ['a', 'b'] -> 'a and b';  ['a', 'b', 'c'] -> 'a, b, and c'."""
    if len(phrases) == 1:
        return phrases[0]
    if len(phrases) == 2:
        return f"{phrases[0]} and {phrases[1]}"
    return ", ".join(phrases[:-1]) + ", and " + phrases[-1]


def list_reminders(title: str, now: datetime = None) -> str:
    now = now or datetime.now()
    upcoming = _upcoming_reminders()
    with _lock:
        timers = sum(1 for i in _load() if i["kind"] == "timer")
    if not upcoming:
        reply = f"You have no reminders, {title}."
    else:
        phrases = [f"{i['label']} {describe_when(datetime.fromisoformat(i['due']), now)}"
                   for i in upcoming[:MAX_LISTED]]
        if len(upcoming) > MAX_LISTED:
            phrases.append(f"{len(upcoming) - MAX_LISTED} more")
        count = "1 reminder" if len(upcoming) == 1 else f"{len(upcoming)} reminders"
        reply = f"You have {count}, {title}: {_join_words(phrases)}."
    if timers:
        reply += " There's also 1 timer running." if timers == 1 else f" There are also {timers} timers running."
    return reply


# Words that say nothing about WHICH reminder you mean.
MATCH_FILLER = {"the", "a", "an", "my", "to", "about", "for", "that", "of", "one"}


def _match_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in MATCH_FILLER]


def _same_word(said: str, saved: str) -> bool:
    """'call' = 'call'; 'calling' ~ 'call' (one starts the other); 'assignmnt' ~ 'assignment'."""
    if said == saved:
        return True
    if min(len(said), len(saved)) >= 3 and (said.startswith(saved) or saved.startswith(said)):
        return True
    # Small spelling slips from Whisper. Whole words only, so "dad" never matches "mom".
    return len(said) >= 5 and difflib.SequenceMatcher(None, said, saved).ratio() >= 0.8


def _match_score(about: str, label: str) -> float:
    """
    The share of the words you said that appear in the reminder (0.0 to 1.0).
    "call home" vs "call home tonight" -> 1.0: extra words in the reminder don't matter.
    "call dad" vs "call mom" -> 0.5: half isn't enough (cancel_reminder needs 0.6).
    """
    said = _match_words(about)
    saved = _match_words(label)
    if not said:
        return 0.0
    found = sum(1 for word in said if any(_same_word(word, other) for other in saved))
    return found / len(said)


def cancel_reminder(about: str, title: str) -> str:
    """ "cancel the reminder about mom": removes the best match (and exact copies of it)."""
    about = re.sub(r"^(?:to|about|for|that says|that|called) ", "", about.lower().strip(" .")).strip()
    with _lock:
        items = _load()
        reminders_only = [i for i in items if i["kind"] == "reminder"]
        if not reminders_only:
            return f"You have no reminders, {title}."
        if not about:
            # "cancel the reminder": fine if there's only one, otherwise ask which.
            if len(reminders_only) > 1:
                return f"Which reminder should I cancel, {title}?"
            best = reminders_only[0]
        else:
            # Best match first; if two match equally, the one with fewer extra words.
            best = max(reminders_only, key=lambda i: (_match_score(about, i["label"]),
                                                      -len(_match_words(i["label"]))))
            if _match_score(about, best["label"]) < 0.6:
                return f"I couldn't find a reminder about {about}, {title}."
        # Copies with exactly the same words go too: you meant that reminder.
        gone = [i for i in reminders_only if i["label"] == best["label"]]
        _save([i for i in items if i not in gone])
    log.info("cancelled %d reminder(s): %s", len(gone), best["label"])
    if len(gone) > 1:
        return f"Okay {title}, I've cancelled {len(gone)} reminders: {best['label']}."
    return f"Okay {title}, I've cancelled the reminder: {best['label']}."


def clear_reminders(title: str) -> str:
    """ "clear all reminders": removes every reminder (timers keep running)."""
    with _lock:
        items = _load()
        kept = [i for i in items if i["kind"] != "reminder"]
        cleared = len(items) - len(kept)
        _save(kept)
    log.info("cleared %d reminders", cleared)
    if cleared == 0:
        return f"You have no reminders, {title}."
    count = "1 reminder" if cleared == 1 else f"{cleared} reminders"
    return f"Done, {title}. I've cleared {count}."
