"""
main.py - Jarvis entry point. Run it with:  python -m jarvis.main

At start-up (first start since the laptop booted only):
    wait up to 60 s for the internet, say "Good morning, sir. It's 7:05 AM, sunny and
    24 degrees in Chennai.", and read the news briefing (prepared in a background
    thread while the greeting plays).

The main loop:
    1. wait for "hey jarvis"
    2. play a chime
    3. record a command and turn it into text
    4. router.handle() runs local commands (time, apps, volume, research ...);
       anything else is asked to Claude (claude_bridge.ask)
    5. back to 1
While waiting for "hey jarvis", the loop says anything announcements.py has
waiting (due reminders, finished research...). Only this thread speaks those,
so they never talk over a reply, the briefing, or a recording.

Interrupting: if "hey jarvis" is heard while Jarvis is talking, Jarvis stops
mid-sentence and listens for a new command.
Ctrl+C exits cleanly and closes the microphone.
"""

import re
import socket
import threading
import time

import psutil

from jarvis import announcements, audio_in, claude_bridge, news, router, speech
from jarvis.config import load_config
from jarvis.logger import LOG_FILE, get_logger
from jarvis.os_helper import os_name
from jarvis.skills import location, reminders, time_date, weather
from jarvis.state import read_state, write_state

log = get_logger(__name__)

INTERNET_WAIT_SECONDS = 60
# psutil.boot_time() can differ by a second or so between runs on Windows
# (it's worked out from the uptime), so "same boot" means "within 10 seconds".
SAME_BOOT_SECONDS = 10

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


def respond(text: str, title: str) -> None:
    """Carry out one command that has already been turned into text."""
    if router.is_briefing(text):
        # A command said during the briefing (not skip/stop) comes back here.
        news.brief(title, on_other_command=lambda command: respond(command, title))
        return
    reply = router.handle(text)
    if reply is None:
        # Not a local command: ask Claude. If it takes more than a few
        # seconds, say "Let me check" once so the silence isn't confusing.
        reply = claude_bridge.ask(text, on_slow=lambda: speech.speak(f"Let me check, {title}."))
    speech.speak(reply)


def handle_command(title: str) -> None:
    """Chime, listen for one command, and respond."""
    text = audio_in.record_command(chime=True)   # plays the chime, then records
    # If "hey jarvis" was heard while we were recording, that was part of
    # the command (or the tail of the first one), not a new request.
    audio_in.wake_event.clear()

    if not text and audio_in.last_was_own_voice:
        return   # the microphone heard Jarvis itself: nothing to answer
    if not text:
        speech.speak(f"Sorry {title}, I didn't catch that.")
    elif is_cancel(text):
        speech.speak("Okay.")
    else:
        respond(text, title)


# ---------- the start-up greeting ----------

def internet_is_up() -> bool:
    """True if we can open a connection to Google (also checks that DNS works)."""
    try:
        with socket.create_connection(("www.google.com", 443), timeout=3):
            return True
    except OSError:
        return False


def wait_for_internet(seconds: float = INTERNET_WAIT_SECONDS) -> bool:
    """Right after boot Wi-Fi may still be connecting: try for up to `seconds`."""
    deadline = time.monotonic() + seconds
    while True:
        if internet_is_up():
            return True
        if time.monotonic() >= deadline:
            log.warning("no internet after %s s", seconds)
            return False
        time.sleep(2)


def first_start_since_boot(boot_time: float) -> bool:
    """True if Jarvis hasn't greeted you since the laptop last booted."""
    last = read_state().get("last_greeted_boot")
    return last is None or abs(boot_time - last) > SAME_BOOT_SECONDS


def remember_greeting(boot_time: float) -> None:
    state = read_state()
    state["last_greeted_boot"] = boot_time
    write_state(state)


def greeting_sentence(title: str, online: bool) -> str:
    """ "Good morning, sir. It's 7:05 AM, sunny and 24 degrees in Chennai." """
    hello = f"Good {time_date.part_of_day()}, {title}."
    now = time_date.spoken_time()
    if not online:
        return f"{hello} It's {now}. I can't reach the internet yet."
    try:
        # The city you said today ("I'm in Vellore"), else location_override / online lookup.
        city, _source = location.current_city()
        return f"{hello} It's {now}, {weather.conditions(city)} in {city}."
    except Exception:
        # No weather is no reason to skip the greeting.
        log.warning("weather for the greeting failed", exc_info=True)
        return f"{hello} It's {now}."


def startup_greeting(cfg: dict) -> None:
    """Greet once per boot and read the briefing. Never raises."""
    try:
        boot_time = psutil.boot_time()
        if not first_start_since_boot(boot_time):
            return
        title = cfg["user_title"]
        print("Waiting for the internet...")
        online = wait_for_internet()
        remember_greeting(boot_time)

        if not (online and cfg["briefing_enabled"]):
            speech.speak(greeting_sentence(title, online))
            return   # missed reminders are said by the main loop next

        # Fetching the news and having Claude write the script takes a while,
        # so do it in the background while the greeting is spoken.
        result = {}
        worker = threading.Thread(target=lambda: result.update(parts=news.prepare_briefing(title)),
                                  daemon=True, name="briefing")
        worker.start()
        speech.speak(greeting_sentence(title, online))
        announcements.speak_pending(title)   # e.g. "You missed a reminder at 3:00 PM: ..."
        if worker.is_alive():
            speech.speak(f"Your news briefing is almost ready, {title}.")
        # join() with a timeout in a loop: on Windows, Ctrl+C can't interrupt
        # a join() that has no timeout.
        while worker.is_alive():
            worker.join(timeout=0.2)

        parts = result.get("parts")
        if parts:
            news.read_briefing(parts, title, on_other_command=lambda command: respond(command, title))
        else:
            speech.speak(news.no_news_sentence(title))
    except Exception:
        log.exception("start-up greeting failed")


def main() -> None:
    cfg = load_config()
    title = cfg["user_title"]
    log.info("Jarvis starting on %s", os_name())

    try:
        print("Loading speech model...")
        audio_in.load_model()
        audio_in.start_microphone()
        audio_in.start_wake_word(on_wake=on_wake)
        # Reminders that came due while Jarvis was off: said once, at the first
        # quiet moment, and already removed from reminders.json.
        for message in reminders.take_missed(title):
            announcements.add(message)
        print(f"Jarvis is ready. Say 'hey jarvis'. (Ctrl+C to quit; log: {LOG_FILE})")
        startup_greeting(cfg)

        while True:
            # wait() with a timeout instead of forever: on Windows, Ctrl+C
            # can't interrupt a wait that has no timeout.
            if not audio_in.wake_event.wait(timeout=0.2):
                # Nothing to do: a good moment for reminders and other news.
                announcements.speak_pending(title)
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
        audio_in.stop_wake_word()
        audio_in.stop_microphone()
        log.info("Jarvis stopped")


if __name__ == "__main__":
    main()
