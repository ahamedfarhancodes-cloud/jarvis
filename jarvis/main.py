"""
main.py - Jarvis entry point. Run it with:  python -m jarvis.main

The main loop:
    1. wait for "hey jarvis"
    2. play a chime
    3. record a command and turn it into text
    4. router.handle() runs local commands (time, apps, volume, research ...);
       anything else is asked to Claude (claude_bridge.ask)
    5. back to 1

Interrupting: if "hey jarvis" is heard while Jarvis is talking, Jarvis stops
mid-sentence and listens for a new command.
Ctrl+C exits cleanly and closes the microphone.
"""

import re

from jarvis import audio_in, claude_bridge, router, speech
from jarvis.config import load_config
from jarvis.logger import LOG_FILE, get_logger
from jarvis.os_helper import os_name
from jarvis.skills import reminders

log = get_logger(__name__)

# Saying just one of these after the wake word means "never mind".
CANCEL_PHRASES = {"stop", "cancel", "never mind", "nevermind"}


def is_cancel(text: str) -> bool:
    """True if the whole command is just "stop", "cancel" or "never mind"."""
    # Whisper adds capitals and punctuation ("Never mind."), so strip them first.
    words = re.sub(r"[^a-z ]", " ", text.lower()).split()
    return " ".join(words) in CANCEL_PHRASES


def on_wake() -> None:
    """
    Runs in the wake word thread each time "hey jarvis" is heard.
    If Jarvis is talking, cut it off; the main loop then sees wake_event
    and starts listening.
    """
    if speech.is_speaking():
        speech.stop_speaking()


def handle_command(title: str) -> None:
    """Chime, listen for one command, and respond."""
    text = audio_in.record_command(chime=True)   # plays the chime, then records
    # If "hey jarvis" was heard while we were recording, that was part of
    # the command (or the tail of the first one), not a new request.
    audio_in.wake_event.clear()

    if not text:
        speech.speak(f"Sorry {title}, I didn't catch that.")
    elif is_cancel(text):
        speech.speak("Okay.")
    else:
        reply = router.handle(text)
        if reply is None:
            # Not a local command: ask Claude. If it takes more than a few
            # seconds, say "Let me check" once so the silence isn't confusing.
            reply = claude_bridge.ask(text, on_slow=lambda: speech.speak(f"Let me check, {title}."))
        speech.speak(reply)


def main() -> None:
    cfg = load_config()
    title = cfg["user_title"]
    log.info("Jarvis starting on %s", os_name())

    try:
        print("Loading speech model...")
        audio_in.load_model()
        audio_in.start_microphone()
        audio_in.start_wake_word(on_wake=on_wake)
        reminders.start(title)   # announces timers and reminders when they're due
        print(f"Jarvis is ready. Say 'hey jarvis'. (Ctrl+C to quit; log: {LOG_FILE})")

        while True:
            # wait() with a timeout instead of forever: on Windows, Ctrl+C
            # can't interrupt a wait that has no timeout.
            if not audio_in.wake_event.wait(timeout=0.2):
                continue
            audio_in.wake_event.clear()
            try:
                handle_command(title)
            except Exception:
                # Never crash: one short sentence out loud, details in the log.
                log.exception("command failed")
                speech.speak(f"Sorry {title}, something went wrong.")

    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        # Runs on Ctrl+C and on any unexpected error: release the microphone.
        speech.stop_speaking()
        reminders.stop()
        audio_in.stop_wake_word()
        audio_in.stop_microphone()
        log.info("Jarvis stopped")


if __name__ == "__main__":
    main()
