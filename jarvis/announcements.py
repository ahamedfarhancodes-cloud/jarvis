"""
announcements.py - things Jarvis says on its own: due reminders and timers,
finished research and builds, and power problems.

    add(message)          any thread: queue a message to be said later
    speak_pending(title)  MAIN THREAD ONLY: say what's waiting, if the user isn't talking

Why a queue: background threads used to call speech.speak() themselves. They
talked over the news briefing, and a reminder spoken while the microphone was
recording a command got recorded as the command. Now only the main thread
speaks, and only when it has nothing else to do (main.py's idle loop) or
between briefing sections (news.py). So nothing can talk over anything else.

Due reminders aren't queued: they stay in reminders.json until the moment they
are said, and each one is removed from the file (and the file saved) BEFORE it
is spoken. So a reminder is said once, never twice, even if Jarvis is stopped
halfway through.
"""

import queue
import time

from jarvis.logger import get_logger
from jarvis.skills import reminders

log = get_logger(__name__)

CHECK_REMINDERS_EVERY = 1.0   # seconds; main.py calls us 5 times a second, the file needn't be read that often

_messages = queue.Queue()    # thread-safe: background threads put, the main thread gets
_last_check = [0.0]          # a list so functions can change it without 'global'


def add(message: str) -> None:
    """Queue a message (from any thread). It's said at the next quiet moment."""
    _messages.put(message)


def _next_message(title: str):
    """The next thing to say, or None. A due reminder is removed from the file here."""
    now = time.monotonic()
    if now - _last_check[0] >= CHECK_REMINDERS_EVERY:
        item = reminders.take_next_due()
        if item is not None:
            log.info("due: %s", item)
            return reminders.due_message(item, title)
        # Nothing due: don't read the file again for a second.
        _last_check[0] = now
    try:
        return _messages.get_nowait()
    except queue.Empty:
        return None


def speak_pending(title: str) -> None:
    """Say everything that's waiting, one at a time. Main thread only. Never raises."""
    from jarvis import audio_in, speech   # imported here so tests don't need speakers
    try:
        while True:
            # "hey jarvis" was heard: the user comes first. What's left waits.
            if audio_in.wake_event.is_set():
                return
            message = _next_message(title)
            if message is None:
                return
            reminders.notify(message)
            speech.speak(message)
    except Exception:
        log.exception("could not say an announcement")
