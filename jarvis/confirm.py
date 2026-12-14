"""
confirm.py - safety check for risky actions (shutdown, restart, log out, deleting files,
building without the sandbox).

    confirmed("shutdown")  ->  True only if the user says "confirm shutdown"

Jarvis says "Say confirm shutdown to go ahead.", listens ONCE, and goes ahead
only if the reply contains BOTH the word "confirm" AND the action word.
Anything else (silence, "yes", "confirm" alone, "shutdown" alone) cancels.
"""

import re

from jarvis.logger import get_logger

log = get_logger(__name__)

# Words that count as each action in the reply. Whisper may write
# "shut down" or "shutdown", "log out" or "logout", so all forms are listed.
ACTION_WORDS = {
    "shutdown": ["shutdown", "shut down"],
    "restart": ["restart", "reboot"],
    "logout": ["logout", "log out", "log off", "sign out"],
    "delete": ["delete"],
    # The whole phrase, so "confirm build" alone doesn't count.
    "build_unsandboxed": ["build without sandbox", "build without the sandbox",
                          "build without a sandbox"],
    "delete_project": ["delete project", "delete the project"],
}

# How Jarvis says each action out loud in "Say confirm ___ to go ahead."
SPOKEN = {"shutdown": "shut down", "restart": "restart", "logout": "log out", "delete": "delete",
          "build_unsandboxed": "build without sandbox", "delete_project": "delete project"}


def _speak(text: str) -> None:
    from jarvis import speech      # imported here so tests don't need speakers
    speech.speak(text)


def _listen() -> str:
    from jarvis import audio_in    # imported here so tests don't need a microphone
    return audio_in.record_command(chime=True)


# Tests replace these two with fakes.
speak_fn = _speak
listen_fn = _listen


def is_confirmation(reply: str, action: str) -> bool:
    """True if the reply contains "confirm" and one of the action's words."""
    text = " " + re.sub(r"[^a-z ]", " ", reply.lower()) + " "   # pad so " word " matches at the ends
    text = re.sub(r"\s+", " ", text)
    has_confirm = " confirm " in text
    has_action = any(f" {word} " in text for word in ACTION_WORDS[action])
    return has_confirm and has_action


def confirmed(action: str, reason: str = "") -> bool:
    """
    Ask for "confirm <action>" and listen once. Returns True only on a clear yes.
    reason: an optional sentence said first, explaining why we're asking.
    """
    question = f"Say confirm {SPOKEN[action]} to go ahead."
    if reason:
        question = f"{reason} {question}"
    speak_fn(question)
    reply = listen_fn()
    ok = is_confirmation(reply, action)
    log.info("confirm %s: heard %r -> %s", action, reply, "yes" if ok else "no")
    return ok
