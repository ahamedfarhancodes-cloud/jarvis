"""
power.py - shutdown, restart and log out (always confirmed first), and cancelling them.

Safety (CLAUDE.md): these only happen after you say "confirm <action>".
Even then, they're scheduled 60 seconds ahead, so "cancel shutdown" can undo them.
If an app blocks it when the time is up (e.g. unsaved work), Jarvis says which app
instead of forcing it.
"""

from jarvis import confirm, os_helper
from jarvis.logger import get_logger

log = get_logger(__name__)

DELAY_SECONDS = 60
WORDS = {"shutdown": "Shutting down", "restart": "Restarting", "logout": "Logging out"}
SPOKEN = {"shutdown": "shut down", "restart": "restart", "logout": "log out"}


def power(action: str, title: str) -> str:
    """action: "shutdown", "restart" or "logout"."""
    if not confirm.confirmed(action):
        return f"Okay {title}, I won't {SPOKEN[action]}."
    def blocked(problem: str) -> None:
        # Runs 60 s later in the timer thread, if the action was refused.
        if problem == os_helper.TERMINAL_BUSY:
            # GNOME blocks log out while a terminal runs a program, and that
            # program is often Jarvis itself, started from a terminal.
            _say(f"{title.capitalize()}, a terminal is still running a program, maybe me. "
                 "Close it or run me from autostart, then try again.")
        else:
            _say(f"{title.capitalize()}, I couldn't {SPOKEN[action]}. {problem}")

    if not os_helper.schedule_power(action, DELAY_SECONDS, on_fail=blocked):
        return f"Sorry {title}, the computer didn't let me {SPOKEN[action]}."
    return (f"{WORDS[action]} in {DELAY_SECONDS} seconds, {title}. "
            f"Say cancel {SPOKEN[action]} to stop it.")


def cancel(title: str) -> str:
    os_helper.cancel_power()
    return f"Cancelled, {title}. Nothing is scheduled now."


def _say(text: str) -> None:
    """Speak from the timer thread. Never raises."""
    log.warning(text)
    try:
        from jarvis import speech   # imported here so tests don't need speakers
        speech.speak(text)
    except Exception:
        log.exception("could not speak power message")
