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

The HUD (jarvis/hud): a full-screen arc-reactor window opened at start-up
(hud_enabled in config.yaml). The main loop tells it what Jarvis is doing
(idle, listening, thinking, speaking, error) and runs the HUD's buttons the
same way as the voice commands in hud_buttons. If the HUD can't open, or you
close it, nothing else changes: Jarvis still works by voice.

Controlling Jarvis itself:
    "go to sleep"       ignore everything for sleep_minutes (30), except "hey jarvis, wake up"
    "restart yourself"  start a fresh copy and exit (e.g. after you change the code)
    "quit"              exit (Ctrl+C does the same in a terminal)
Only one Jarvis runs at a time: a second copy finds the lock and exits at once.

When Jarvis starts at login there's no terminal, so its printed output and any
crash before logging starts go to ~/Jarvis/startup.log (see the README).
"""

import sys
from pathlib import Path

STARTUP_LOG = Path.home() / "Jarvis" / "startup.log"


def _send_output_to_startup_log() -> None:
    """
    Started by pythonw.exe (Windows autostart) there's no console, so sys.stdout and
    sys.stderr are None and print() output and crash messages would just vanish.
    Write them to startup.log instead. This runs BEFORE the imports below, so even
    a missing package ("No module named ...") ends up in the file.
    (On Ubuntu, scripts/start_jarvis.sh sends the output to the same file.)
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    STARTUP_LOG.parent.mkdir(parents=True, exist_ok=True)
    # A restart adds to the file; a fresh start begins a new one, so it never grows forever.
    mode = "a" if "--restarted" in sys.argv else "w"
    log_file = open(STARTUP_LOG, mode, encoding="utf-8", buffering=1)   # 1 = write each line now
    sys.stdout = log_file
    sys.stderr = log_file


_send_output_to_startup_log()

import re          # noqa: E402  (the imports come after the function above on purpose)
import socket      # noqa: E402
import threading   # noqa: E402
import time        # noqa: E402
from datetime import datetime   # noqa: E402

import psutil      # noqa: E402

from jarvis import announcements, audio_in, claude_bridge, news, os_helper, router, speech  # noqa: E402
from jarvis.hud import hud, panels                                     # noqa: E402
from jarvis.config import load_config                                  # noqa: E402
from jarvis.logger import LOG_FILE, get_logger                         # noqa: E402
from jarvis.skills import location, reminders, time_date, weather      # noqa: E402
from jarvis.state import read_state, write_state                       # noqa: E402

log = get_logger(__name__)

LOCK_FILE = Path.home() / "Jarvis" / "jarvis.lock"
PROJECT_DIR = Path(__file__).resolve().parent.parent
RESTART_WAIT_SECONDS = 20     # a restarted copy waits this long for the old one to exit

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


# ---------- sleep, restart, quit ----------

class StopJarvis(BaseException):
    """
    Raised by "quit" and "restart yourself" to leave the main loop.
    A BaseException (like KeyboardInterrupt), not an Exception, on purpose: the
    many "except Exception" blocks that keep Jarvis from crashing must not catch it.
    """

    def __init__(self, restart: bool):
        super().__init__("restart" if restart else "quit")
        self.restart = restart


# When "go to sleep" ends (a time.monotonic() value), or None while awake.
# A list so functions can change it without 'global'.
_asleep_until = [None]


def is_asleep() -> bool:
    """True while sleeping. Wakes up by itself when the time is up."""
    until = _asleep_until[0]
    if until is None:
        return False
    if time.monotonic() >= until:
        _asleep_until[0] = None
        log.info("sleep time is over: listening again")
        return False
    return True


def control_jarvis(action: str, title: str) -> None:
    """Run "sleep", "wake", "restart" or "quit" (from router.lifecycle_command)."""
    if action == "sleep":
        minutes = load_config()["sleep_minutes"]
        _asleep_until[0] = time.monotonic() + minutes * 60
        log.info("going to sleep for %s minutes", minutes)
        speech.speak(f"Going to sleep for {minutes} minutes, {title}. "
                     f"Say hey Jarvis, wake up when you need me.")
    elif action == "wake":
        speech.speak(f"I'm already awake, {title}.")
    elif action == "restart":
        speech.speak(f"Restarting, {title}. Back in a moment.")
        raise StopJarvis(restart=True)
    elif action == "quit":
        speech.speak(f"Goodbye, {title}.")
        raise StopJarvis(restart=False)


def handle_while_asleep(title: str) -> None:
    """ "hey jarvis" while asleep: only "wake up" counts; anything else is ignored."""
    hud.set_state("listening")
    text = audio_in.record_command(chime=True)
    audio_in.wake_event.clear()
    hud.set_state("idle")
    if router.lifecycle_command(text) == "wake":
        _asleep_until[0] = None
        log.info("woken up by voice")
        speech.speak(f"I'm awake, {title}.")
    else:
        log.info("asleep: ignored %r", text)


def respond(text: str, title: str) -> None:
    """Carry out one command that has already been turned into text."""
    action = router.lifecycle_command(text)
    if action is not None:
        control_jarvis(action, title)
        return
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
    hud.set_state("listening")
    text = audio_in.record_command(chime=True)   # plays the chime, then records
    # If "hey jarvis" was heard while we were recording, that was part of
    # the command (or the tail of the first one), not a new request.
    audio_in.wake_event.clear()

    if not text and audio_in.last_was_own_voice:
        return   # the microphone heard Jarvis itself: nothing to answer
    hud.set_state("thinking")
    hud.set_transcript(you=text or "(didn't catch that)", jarvis="")
    if not text:
        speech.speak(f"Sorry {title}, I didn't catch that.")
    elif is_cancel(text):
        speech.speak("Okay.")
    else:
        respond(text, title)


def handle_button(name: str, cfg: dict) -> None:
    """A HUD button was clicked: run the voice command it stands for (hud_buttons)."""
    title = cfg["user_title"]
    command = cfg["hud_buttons"].get(name)
    if not command:
        log.warning("HUD button %r has no command in hud_buttons", name)
        return
    log.info("HUD button %s: %r", name, command)
    hud.set_state("thinking")
    hud.set_transcript(you=f"[{name}] {command}", jarvis="")
    respond(command, title)


def start_hud(cfg: dict) -> None:
    """Open the HUD window and start feeding its panels. Never raises."""
    if not cfg["hud_enabled"]:
        return
    if hud.start():
        panels.start()
    else:
        print("The HUD window couldn't open; Jarvis works by voice anyway (see ~/Jarvis/hud.log).")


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


def run_safely(action, title: str) -> None:
    """Run one command. Never crash: flash the HUD red, say one short sentence,
    and put the details in the log. Back to idle afterwards."""
    try:
        action()
    except Exception:
        log.exception("command failed")
        hud.set_state("error")
        speech.speak(f"Sorry {title}, something went wrong.")
    finally:
        hud.set_state("idle")


def restart_command() -> list[str]:
    """How to start a fresh copy: the same Python (python or pythonw), told it's a restart."""
    return [sys.executable, "-m", "jarvis.main", "--restarted"]


def main() -> None:
    restarted = "--restarted" in sys.argv
    print(f"=== Jarvis starting {datetime.now():%Y-%m-%d %H:%M:%S} ===")
    # One Jarvis at a time. A restarted copy waits for the old one to let go.
    wait = RESTART_WAIT_SECONDS if restarted else 0
    if not os_helper.lock_single_instance(LOCK_FILE, wait_seconds=wait):
        print("Jarvis is already running, so this copy is exiting.")
        log.warning("another Jarvis is already running (lock: %s); exiting", LOCK_FILE)
        return

    cfg = load_config()
    title = cfg["user_title"]
    log.info("Jarvis starting on %s%s", os_helper.os_name(), " (restarted)" if restarted else "")
    restart = False

    try:
        start_hud(cfg)   # first, so the window is up while the models load
        print("Loading speech model...")
        audio_in.load_model()
        audio_in.start_microphone()
        audio_in.start_wake_word(on_wake=on_wake)
        # Reminders that came due while Jarvis was off: said once, at the first
        # quiet moment, and already removed from reminders.json.
        for message in reminders.take_missed(title):
            announcements.add(message)
        print(f"Jarvis is ready. Say 'hey jarvis'. (Ctrl+C or say 'quit' to stop; log: {LOG_FILE})")
        if restarted:
            speech.speak(f"I'm back, {title}.")
        else:
            startup_greeting(cfg)

        while True:
            # wait() with a timeout instead of forever: on Windows, Ctrl+C
            # can't interrupt a wait that has no timeout.
            if not audio_in.wake_event.wait(timeout=0.2):
                # Nothing to do: a good moment for reminders and other news.
                # Asleep: they wait (they stay in reminders.json until said).
                if not is_asleep():
                    announcements.speak_pending(title)
                    button = hud.next_button()
                    if button:
                        run_safely(lambda: handle_button(button, cfg), title)
                continue
            audio_in.wake_event.clear()
            if is_asleep():
                run_safely(lambda: handle_while_asleep(title), title)
            else:
                run_safely(lambda: handle_command(title), title)

    except StopJarvis as stop:
        restart = stop.restart
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        # Runs on quit, restart, Ctrl+C and any unexpected error: release the microphone.
        speech.stop_speaking()
        hud.stop()
        audio_in.stop_wake_word()
        audio_in.stop_microphone()
        os_helper.release_single_instance()
        log.info("Jarvis stopped")

    if restart:
        # Started after the microphone and the lock are released, so the new copy gets both.
        try:
            os_helper.start_detached(restart_command(), PROJECT_DIR, STARTUP_LOG)
            log.info("started a new Jarvis: %s", restart_command())
        except Exception:
            log.exception("restart failed")


if __name__ == "__main__":
    main()
