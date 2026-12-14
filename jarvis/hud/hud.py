"""
hud.py - the arc-reactor HUD window (hud.html), shown with pywebview.

The window runs in its OWN process, started with:  python -m jarvis.hud.hud
Why a separate process:
  - pywebview has to own its process's main thread (GTK on Ubuntu needs it),
    and Jarvis's main loop already uses ours.
  - If the window crashes, or you close it, Jarvis keeps working by voice.

The two processes talk through the window process's stdin and stdout,
one JSON message per line:

    Jarvis --stdin-->  window:  {"type": "state", "state": "thinking"}
                                {"type": "level", "level": 0.42}
                                {"type": "transcript", "you": "...", "jarvis": "..."}
                                {"type": "panel", "name": "stats", "data": {...}}
                                {"type": "window", "action": "show" | "hide" | "on_top"}
    window --stdout--> Jarvis:  {"type": "button", "name": "Notes"}

Jarvis side (call these from anywhere; they never raise and never block):
    start()                      open the window (at start-up and on "show HUD")
    stop()                       close it (when Jarvis exits)
    is_running()                 True while the window process is alive
    set_state(state)             idle, listening, thinking, speaking or error
    set_level(x)                 voice loudness 0..1 (speech.py sends it ~30 times a second)
    set_transcript(you, jarvis)  the bottom strip; None leaves that half unchanged
    update_panel(name, data)     "stats", "todo", "weather", "news" or "jobs"
    show(), hide(), on_top()     the voice commands "show HUD", "hide HUD", "HUD on top"
    next_button()                the name of a HUD button that was clicked, or None
Messages are simply dropped while the window is closed.
"""

import json
import logging
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

# A plain logger, not jarvis.logger: this file is also loaded by the window process,
# which writes its own log (~/Jarvis/hud.log) instead of sharing jarvis.log.
log = logging.getLogger(__name__)

HTML_FILE = Path(__file__).resolve().with_name("hud.html")
PROJECT_DIR = Path(__file__).resolve().parent.parent.parent
HUD_LOG = Path.home() / "Jarvis" / "hud.log"
WINDOW_TITLE = "Jarvis HUD"
STATES = ("idle", "listening", "thinking", "speaking", "error")

# Messages waiting to be written to the window. If the window falls behind,
# new messages are dropped instead of piling up (or blocking the voice).
OUTBOX_SIZE = 300
FRAMES_PER_SECOND = 30          # the window process applies updates this often


# =====================================================================
# Jarvis side
# =====================================================================

_lock = threading.Lock()        # guards _process and _outbox (several threads call us)
_process = None                 # the window's subprocess.Popen, or None
_outbox = None                  # queue.Queue of messages for the current window
_clicks = queue.Queue()         # names of clicked buttons, for the main loop

# The latest of everything, so a window opened later ("show HUD") starts up to date.
_state = ["idle"]
_transcript = {"you": "", "jarvis": ""}
_panels = {}


def is_running() -> bool:
    """True while the window process is alive."""
    with _lock:
        return _process is not None and _process.poll() is None


def start(wait_seconds: float = 0) -> bool:
    """
    Open the HUD window in its own process. Safe to call when it's already open.
    wait_seconds: wait this long and check the window didn't fail straight away
    (e.g. pywebview or GTK missing). Returns True if it's running. Never raises.
    """
    global _process, _outbox
    try:
        with _lock:
            if _process is not None and _process.poll() is None:
                return True
            HUD_LOG.parent.mkdir(parents=True, exist_ok=True)
            # The window's error messages go to hud.log ("a" = add to the end).
            log_file = open(HUD_LOG, "a", encoding="utf-8")
            # sys.executable is the same Python Jarvis runs with (pythonw.exe on
            # Windows autostart, so no console window pops up).
            _process = subprocess.Popen(
                [sys.executable, "-m", "jarvis.hud.hud"], cwd=PROJECT_DIR,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log_file,
                text=True, encoding="utf-8", bufsize=1)   # bufsize=1: send each line at once
            log_file.close()   # the child has its own copy of the file handle
            _outbox = queue.Queue(maxsize=OUTBOX_SIZE)
            process, outbox = _process, _outbox
            _send_everything(outbox)
        # One writer and one reader thread per window. They end when it closes.
        threading.Thread(target=_write_loop, args=(process, outbox), daemon=True,
                         name="hud-writer").start()
        threading.Thread(target=_read_loop, args=(process,), daemon=True,
                         name="hud-reader").start()
        log.info("HUD window started (pid %s)", process.pid)
    except Exception:
        log.exception("could not start the HUD window")
        return False

    if wait_seconds:
        time.sleep(wait_seconds)
    if not is_running():
        log.warning("the HUD window closed straight away; see %s", HUD_LOG)
        return False
    return True


def stop() -> None:
    """Close the window. Closing its stdin tells it to quit. Never raises."""
    with _lock:
        process = _process
    if process is None or process.poll() is not None:
        return
    try:
        process.stdin.close()
        process.wait(timeout=3)
    except Exception:
        process.kill()   # it didn't quit by itself


def _send_everything(outbox: queue.Queue) -> None:
    """Give a newly opened window the latest state, transcript and panels."""
    outbox.put_nowait({"type": "state", "state": _state[0]})
    outbox.put_nowait({"type": "transcript", **_transcript})
    for name, data in list(_panels.items()):
        outbox.put_nowait({"type": "panel", "name": name, "data": data})


def _send(message: dict) -> None:
    """Queue a message for the window, or drop it if the window is closed or busy."""
    with _lock:
        outbox = _outbox
        running = _process is not None and _process.poll() is None
    if not running:
        return
    try:
        outbox.put_nowait(message)   # put_nowait: never make the caller wait
    except queue.Full:
        pass   # the window is behind; one lost update doesn't matter


def _write_loop(process, outbox: queue.Queue) -> None:
    """Background thread: write queued messages to the window's stdin."""
    while process.poll() is None:
        try:
            message = outbox.get(timeout=0.5)
        except queue.Empty:
            continue
        try:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
        except (OSError, ValueError):
            break   # the window closed (broken pipe) or stop() closed stdin


def _read_loop(process) -> None:
    """Background thread: read button clicks from the window's stdout."""
    try:
        for line in process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue   # not one of our messages
            if message.get("type") == "button":
                _clicks.put(str(message.get("name", "")))
    except Exception:
        log.warning("lost contact with the HUD window", exc_info=True)
    log.info("HUD window closed")


# ---------- what the rest of Jarvis calls ----------

def set_state(state: str) -> None:
    """idle, listening, thinking, speaking or error (a short red flash)."""
    if state not in STATES:
        log.warning("unknown HUD state %r", state)
        return
    # "error" is a flash, not a lasting state, so a reopened window shouldn't show it.
    if state != "error":
        _state[0] = state
    _send({"type": "state", "state": state})


def current_state() -> str:
    return _state[0]


def set_level(level: float) -> None:
    """Voice loudness, 0 (silent) to 1 (loud). Called from the audio thread: must be quick."""
    _send({"type": "level", "level": round(max(0.0, min(1.0, level)), 3)})


def set_transcript(you=None, jarvis=None) -> None:
    """The last thing you said and Jarvis's reply. None keeps what's shown now."""
    if you is not None:
        _transcript["you"] = you
    if jarvis is not None:
        _transcript["jarvis"] = jarvis
    _send({"type": "transcript", **_transcript})


def update_panel(name: str, data) -> None:
    """New data for one panel: stats, todo, weather, news or jobs."""
    _panels[name] = data
    _send({"type": "panel", "name": name, "data": data})


def show() -> bool:
    """Show the window (opening it again if it was closed). True if it's showing."""
    if not start(wait_seconds=2):
        return False
    _send({"type": "window", "action": "show"})
    return True


def hide() -> bool:
    """Hide the window. False if it isn't open."""
    if not is_running():
        return False
    _send({"type": "window", "action": "hide"})
    return True


def on_top() -> bool:
    """Show the window above all others. True if it's showing."""
    if not start(wait_seconds=2):
        return False
    _send({"type": "window", "action": "on_top"})
    return True


def next_button():
    """The name of the next clicked HUD button ("Notes"), or None if none was clicked."""
    try:
        return _clicks.get_nowait()
    except queue.Empty:
        return None


# =====================================================================
# Window side: runs in the separate process (python -m jarvis.hud.hud)
# =====================================================================

class _Api:
    """
    pywebview lets the page call these methods:  window.pywebview.api.button("Notes")
    Names starting with "_" are hidden from the page.
    """

    def __init__(self, out, window_holder: list):
        self._out = out                    # the real stdout: our line to Jarvis
        self._out_lock = threading.Lock()
        self._window_holder = window_holder

    def button(self, name: str) -> None:
        with self._out_lock:
            self._out.write(json.dumps({"type": "button", "name": name}) + "\n")
            self._out.flush()

    def close(self) -> None:
        """The page's close button."""
        self._window_holder[0].destroy()


def _read_stdin(inbox: queue.Queue) -> None:
    """Thread: put each message from Jarvis on the inbox. None = Jarvis has gone."""
    for line in sys.stdin:
        try:
            inbox.put(json.loads(line))
        except ValueError:
            log.warning("ignored a bad message: %r", line)
    inbox.put(None)


def _take_batch(inbox: queue.Queue):
    """
    Everything waiting in the inbox, with only the LATEST level kept (the voice
    sends ~30 a second; older ones are already out of date).
    Returns (messages, jarvis_has_gone).
    """
    messages = []
    level = None
    while True:
        try:
            message = inbox.get_nowait()
        except queue.Empty:
            break
        if message is None:
            return messages, True
        if message.get("type") == "level":
            level = message
        else:
            messages.append(message)
    if level is not None:
        messages.append(level)
    return messages, False


def _apply_window_action(window, action: str, mode: list) -> None:
    """show / hide / on_top. mode[0] is "behind" (wallpaper on Windows) or "on_top"."""
    if action == "hide":
        window.hide()
    elif action == "show":
        window.on_top = False
        window.show()
        mode[0] = "behind"
    elif action == "on_top":
        window.show()
        window.on_top = True
        mode[0] = "on_top"


def _pump(window, closed: threading.Event) -> None:
    """
    Runs in a pywebview thread once the window exists: about 30 times a second,
    hand everything Jarvis sent to the page in ONE evaluate_js call.
    """
    from jarvis import os_helper

    inbox = queue.Queue()
    threading.Thread(target=_read_stdin, args=(inbox,), daemon=True).start()
    window.events.loaded.wait(15)
    mode = ["behind"]
    last_push_back = 0.0

    while not closed.is_set():
        messages, jarvis_has_gone = _take_batch(inbox)
        if jarvis_has_gone:
            window.destroy()   # Jarvis quit, so the HUD goes too
            return
        page_messages = []
        for message in messages:
            if message.get("type") == "window":
                _apply_window_action(window, message.get("action"), mode)
            else:
                page_messages.append(message)
        try:
            if page_messages:
                window.evaluate_js(f"hud.receive({json.dumps(page_messages)})")
            # Windows "live wallpaper": keep pushing the HUD behind other windows,
            # because clicking it brings it to the front. Does nothing on Ubuntu.
            if mode[0] == "behind" and time.monotonic() - last_push_back > 1:
                os_helper.hud_send_to_back(WINDOW_TITLE)
                last_push_back = time.monotonic()
        except Exception:
            if closed.is_set():
                return
            log.exception("could not update the HUD page")
        time.sleep(1 / FRAMES_PER_SECOND)


def _window_main() -> None:
    """The window process: show hud.html full screen until it's closed."""
    # stdout carries our messages to Jarvis, so anything a library prints must
    # go somewhere else: send print() output to stderr (which is hud.log).
    jarvis_line = sys.stdout
    sys.stdout = sys.stderr
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Stop jarvis.logger from also opening jarvis.log in this process: two processes
    # rotating the same log file fails on Windows. This process logs to hud.log only.
    from jarvis import logger
    logger._configured = True

    import webview
    from jarvis import os_helper

    window_holder = [None]
    closed = threading.Event()
    window = webview.create_window(
        WINDOW_TITLE, url=str(HTML_FILE), js_api=_Api(jarvis_line, window_holder),
        frameless=True, fullscreen=True, easy_drag=False, background_color="#000000",
        **os_helper.hud_window_options())
    window_holder[0] = window
    window.events.closed += lambda: closed.set()
    log.info("opening the HUD with pywebview (%s)", os_helper.hud_gui())
    webview.start(_pump, (window, closed), gui=os_helper.hud_gui())
    log.info("HUD window closed")


if __name__ == "__main__":
    _window_main()
