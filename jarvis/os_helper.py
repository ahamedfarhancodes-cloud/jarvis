"""
os_helper.py - the ONLY place where Jarvis checks which operating system it is on.

Rule from CLAUDE.md: every OS-specific call lives here, with both a Windows
and a Linux branch. Other files import these helpers instead of checking the
OS themselves.

Most helpers return True if they worked and False if they couldn't (for
example, an app isn't installed). They only raise for unexpected errors,
which the router catches and logs.
"""

import ctypes
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

from jarvis.logger import get_logger

log = get_logger(__name__)


def is_windows() -> bool:
    """Return True on Windows, False otherwise (Ubuntu/Linux)."""
    # platform.system() returns "Windows", "Linux" or "Darwin" (macOS).
    return platform.system() == "Windows"


def os_name() -> str:
    """A friendly name for logs, e.g. 'Windows' or 'Linux'."""
    if is_windows():
        return "Windows"
    else:
        return "Linux"


def prepare_thread_for_offline_voice() -> None:
    """
    Call this at the start of any background thread that uses pyttsx3.

    Windows: pyttsx3 talks to the SAPI5 voice through "COM", and every thread
    that uses COM must switch it on first, or it fails with
    "CoInitialize has not been called".
    Linux: pyttsx3 uses espeak-ng, which needs no setup, so we do nothing.
    """
    if is_windows():
        ctypes.windll.ole32.CoInitialize(None)
    else:
        pass  # nothing needed for espeak-ng on Linux


# ---------- small helpers for running other programs ----------

def _start(command: list[str]) -> None:
    """Start a program and DON'T wait for it (e.g. opening an app)."""
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run(command: list[str], timeout: float = 10) -> bool:
    """Run a short command, wait for it, and return True if it succeeded."""
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        log.warning("%s failed: %s", command[0], result.stderr.strip() or result.stdout.strip())
    return result.returncode == 0


def _windows_start(target: str) -> None:
    """
    Windows: open an app, file or link the same way typing it into Run (Win+R) would.
    'start' finds programs on the PATH (like "code") and understands links like "ms-settings:".
    """
    # The empty "" is the window title argument that 'start' expects first.
    subprocess.Popen(["cmd", "/c", "start", "", target],
                     creationflags=subprocess.CREATE_NO_WINDOW)


# ---------- opening apps ----------

# How to open each app. On Linux we try each entry in order: a ".desktop" id
# is launched with gtk-launch (the same thing clicking the app icon does);
# anything else is a command name.
APPS = {
    "vscode": {
        "linux": ["code.desktop", "code_code.desktop", "code"],
        "windows": "code",
    },
    "terminal": {
        "linux": ["org.gnome.Ptyxis.desktop", "org.gnome.Terminal.desktop",
                  "ptyxis", "gnome-terminal", "x-terminal-emulator"],
        "windows": "wt",            # Windows Terminal
    },
    "files": {
        "linux": ["org.gnome.Nautilus.desktop", "nautilus"],
        "windows": "explorer",
    },
    "browser": {
        "linux": ["DEFAULT_BROWSER", "firefox_firefox.desktop", "firefox"],
        "windows": "https://www.google.com",   # opens in the default browser
    },
    "calculator": {
        "linux": ["org.gnome.Calculator.desktop", "gnome-calculator"],
        "windows": "calc",
    },
    "settings": {
        "linux": ["org.gnome.Settings.desktop", "gnome-control-center"],
        "windows": "ms-settings:",
    },
}

DESKTOP_DIRS = [
    Path("/usr/share/applications"),
    Path.home() / ".local/share/applications",
    Path("/var/lib/snapd/desktop/applications"),   # apps installed as snaps
]


def _desktop_file_exists(desktop_id: str) -> bool:
    return any((folder / desktop_id).exists() for folder in DESKTOP_DIRS)


def _linux_default_browser() -> str:
    """Ask Ubuntu which browser is the default, e.g. 'google-chrome.desktop'."""
    result = subprocess.run(["xdg-settings", "get", "default-web-browser"],
                            capture_output=True, text=True, timeout=5)
    return result.stdout.strip()


def open_app(app: str) -> bool:
    """Open one of the apps in APPS. Returns False if it isn't installed."""
    if is_windows():
        # We can't easily tell in advance whether it's installed on Windows;
        # if it isn't, Windows itself shows a "cannot find" message.
        _windows_start(APPS[app]["windows"])
        return True
    else:
        for option in APPS[app]["linux"]:
            if option == "DEFAULT_BROWSER":
                option = _linux_default_browser()
                if not option:
                    continue
            if option.endswith(".desktop"):
                if _desktop_file_exists(option):
                    _start(["gtk-launch", option])
                    return True
            elif shutil.which(option):
                _start([option])
                return True
        return False


def for_this_os(linux, windows):
    """Pick the value meant for this system (e.g. a shortcut's target_linux or target_windows)."""
    if is_windows():
        return windows
    else:
        return linux


def run_program(command: str) -> bool:
    """
    Start a program by name, for "app" shortcuts: "spotify", "obs", "code --new-window".
    Returns False if it isn't installed (Linux; Windows shows its own message).
    """
    if is_windows():
        # Same as typing it into Win+R: finds programs on the PATH and in the Start menu.
        _windows_start(command)
        return True
    else:
        # A .desktop id launches like clicking the app icon; otherwise run the command.
        if command.endswith(".desktop"):
            if not _desktop_file_exists(command):
                return False
            _start(["gtk-launch", command])
            return True
        words = shlex.split(command)
        if not words or not shutil.which(words[0]):
            return False
        _start(words)
        return True


def open_file(path: Path) -> bool:
    """Open a file in its default app (e.g. a .md report in the text editor), or a folder
    in the file manager."""
    if is_windows():
        os.startfile(str(path))   # Windows-only: same as double-clicking the file
        return True
    else:
        # xdg-open asks Ubuntu which app handles this kind of file.
        if not shutil.which("xdg-open"):
            return False
        _start(["xdg-open", str(path)])
        return True


def open_in_vscode(folder: Path) -> bool:
    """Open a folder in VS Code. Returns False if VS Code isn't installed."""
    # 'code' is on the PATH on both systems once VS Code is installed
    # (on Windows it is code.cmd; which() finds that too).
    code = shutil.which("code")
    if code is None:
        return False
    if is_windows():
        # CREATE_NO_WINDOW: don't flash a black console window for code.cmd.
        subprocess.Popen([code, str(folder)], creationflags=subprocess.CREATE_NO_WINDOW)
        return True
    else:
        _start([code, str(folder)])
        return True


def delete_folder(folder: Path) -> None:
    """Delete a folder and everything in it."""
    def make_writable_and_retry(function, path, error):
        # Windows refuses to delete read-only files, and git marks the files
        # in .git/objects read-only. Clear that flag and try again.
        # (On Linux this doesn't come up, but it does no harm.)
        os.chmod(path, 0o700)
        function(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=make_writable_and_retry)
    else:
        shutil.rmtree(folder, onerror=make_writable_and_retry)   # older name for the same thing


# ---------- running and stopping long jobs (Claude builds) ----------

def claude_sandbox_exists() -> bool:
    """Does Claude Code have a sandbox on this system at all? (Quick: runs nothing.)"""
    if is_windows():
        return False   # native Windows has none
    else:
        return True    # Linux has one (whether it can START is claude_sandbox())


def claude_sandbox() -> str:
    """
    Can Claude Code's Bash sandbox run here? Returns:
      "none"    - Windows: Claude Code has no sandbox on native Windows, so
                  builds keep the normal permission rules only.
      "ready"   - Linux, and the sandbox can start.
      "missing" - Linux without bubblewrap or socat (the sandbox needs both).
      "blocked" - Linux, but the system's security settings stop it starting.
    """
    if is_windows():
        return "none"
    else:
        if not (shutil.which("bwrap") and shutil.which("socat")):
            return "missing"
        if not _nested_user_namespace_works():
            return "blocked"
        return "ready"


def _nested_user_namespace_works() -> bool:
    """
    Claude Code's sandbox starts bubblewrap, then makes a second "user
    namespace" inside it. Ubuntu's AppArmor profile for bubblewrap
    (bwrap-userns-restrict) can forbid that second step, and then every
    sandboxed command fails. This tries the same two steps with a harmless
    'true' command, which takes a few milliseconds.
    """
    if not shutil.which("unshare"):
        return True   # can't test; Claude Code refuses commands itself if it fails
    command = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
               "--unshare-pid", "--", "unshare", "--user", "--map-root-user", "true"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        log.exception("sandbox check failed to run")
        return False
    if result.returncode != 0:
        log.warning("sandbox can't start here: %s", result.stderr.strip())
    return result.returncode == 0


def new_process_group() -> dict:
    """
    Extra Popen options that start a program in its own process group.
    Claude may start npm, node or python itself; putting them all in one
    group lets kill_process_tree() stop every one of them, not just Claude.
    """
    if is_windows():
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        return {"start_new_session": True}   # the new group's id = the program's pid


# ---------- one Jarvis at a time, and restarting ----------

# The open lock file. Kept here so it isn't closed (which would release the lock)
# while Jarvis runs. The system releases the lock by itself when Jarvis exits,
# even after a crash, so a stale lock file can never block the next start.
_lock_file = None


def _try_lock(handle) -> bool:
    """Lock the open file without waiting. True if we got it."""
    if is_windows():
        import msvcrt                     # Windows-only module
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)   # lock the first byte
            return True
        except OSError:
            return False
    else:
        import fcntl                      # Linux-only module
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def lock_single_instance(path: Path, wait_seconds: float = 0) -> bool:
    """
    Take the "Jarvis is running" lock. Returns False if another Jarvis holds it.
    wait_seconds: keep trying this long (a restart waits for the old copy to exit).
    """
    global _lock_file
    path.parent.mkdir(parents=True, exist_ok=True)
    # "a+": open without emptying the file, so we never wipe the running copy's pid.
    handle = open(path, "a+", encoding="utf-8")
    deadline = time.monotonic() + wait_seconds
    while not _try_lock(handle):
        if time.monotonic() >= deadline:
            handle.close()
            return False
        time.sleep(0.5)
    # We hold the lock: note our process id in it (handy when checking by hand).
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _lock_file = handle
    return True


def release_single_instance() -> None:
    """Let go of the lock now (a restarted Jarvis is waiting for it)."""
    global _lock_file
    if _lock_file is None:
        return
    if is_windows():
        # Windows doesn't promise to release a lock the moment the file closes,
        # so unlock the byte first.
        import msvcrt
        try:
            _lock_file.seek(0)
            msvcrt.locking(_lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        pass                              # Linux: closing the file releases the flock
    _lock_file.close()
    _lock_file = None


def start_detached(command: list[str], cwd: Path, log_path: Path) -> None:
    """
    Start a program that keeps running after Jarvis exits (for "restart yourself"),
    with its output appended to log_path.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_file:
        if is_windows():
            # DETACHED_PROCESS: no console window, not tied to ours.
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log_file,
                             stderr=subprocess.STDOUT, creationflags=flags)
        else:
            # start_new_session: closing the terminal Jarvis ran in won't stop the new one.
            subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log_file,
                             stderr=subprocess.STDOUT, start_new_session=True)


def kill_process_tree(process) -> None:
    """Stop a program started with new_process_group() and everything it started."""
    if is_windows():
        # /T = the whole tree of programs it started, /F = force.
        _run(["taskkill", "/T", "/F", "/PID", str(process.pid)])
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass   # it had already finished


# ---------- volume ----------

def _windows_volume():
    """Windows: get the speakers' volume control from pycaw."""
    from pycaw.pycaw import AudioUtilities  # Windows-only package
    speakers = AudioUtilities.GetSpeakers()
    # Newer pycaw versions offer .EndpointVolume directly; older ones need Activate().
    endpoint = getattr(speakers, "EndpointVolume", None)
    if endpoint is None:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioEndpointVolume
        interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        endpoint = ctypes.cast(interface, ctypes.POINTER(IAudioEndpointVolume))
    return endpoint


def change_volume(step_percent: int) -> bool:
    """Turn the volume up (positive step) or down (negative step)."""
    if is_windows():
        volume = _windows_volume()
        level = volume.GetMasterVolumeLevelScalar() + step_percent / 100  # 0.0 .. 1.0
        volume.SetMasterVolumeLevelScalar(min(1.0, max(0.0, level)), None)
        return True
    else:
        sign = "+" if step_percent >= 0 else "-"
        return _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{abs(step_percent)}%"])


def set_volume(percent: int) -> bool:
    """Set the volume to an exact percentage (0-100)."""
    percent = min(100, max(0, percent))
    if is_windows():
        _windows_volume().SetMasterVolumeLevelScalar(percent / 100, None)
        return True
    else:
        return _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"])


def set_mute(muted: bool) -> bool:
    """Mute (True) or unmute (False) the speakers."""
    if is_windows():
        _windows_volume().SetMute(1 if muted else 0, None)
        return True
    else:
        return _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"])


# ---------- brightness ----------

def get_brightness() -> int:
    """Current screen brightness in percent."""
    import screen_brightness_control as sbc   # works the same on both systems
    return int(sbc.get_brightness()[0])


def set_brightness(percent: int) -> bool:
    """Set the screen brightness (0-100)."""
    percent = min(100, max(0, percent))
    import screen_brightness_control as sbc
    if is_windows():
        sbc.set_brightness(percent)
        return True
    else:
        # On Ubuntu, screen_brightness_control writes the brightness file in
        # /sys/class/backlight, which only root (or the "video" group) may do;
        # without permission it fails silently. Ubuntu's login service
        # (logind) is allowed to set it for whoever is sitting at the screen,
        # so laptop screens go through logind. Other screens use sbc.
        backlights = list(Path("/sys/class/backlight").glob("*"))
        if not backlights:
            sbc.set_brightness(percent)
            return True
        for device in backlights:
            maximum = int((device / "max_brightness").read_text())
            value = round(maximum * percent / 100)
            _run(["busctl", "call", "org.freedesktop.login1",
                  "/org/freedesktop/login1/session/auto",
                  "org.freedesktop.login1.Session", "SetBrightness",
                  "ssu", "backlight", device.name, str(value)])
        return True


# ---------- media keys ----------

# Windows "virtual key" codes for the media keys on a keyboard.
_WINDOWS_MEDIA_KEYS = {"play": 0xB3, "pause": 0xB3, "next": 0xB0, "previous": 0xB1}


def media(action: str) -> bool:
    """action: "play", "pause", "next" or "previous". False if no music player is running."""
    if is_windows():
        key = _WINDOWS_MEDIA_KEYS[action]   # play and pause are the same key (it toggles)
        user32 = ctypes.windll.user32
        user32.keybd_event(key, 0, 0, 0)        # press
        user32.keybd_event(key, 0, 2, 0)        # release (2 = KEYEVENTF_KEYUP)
        return True
    else:
        # playerctl talks to any music player (Spotify, browser tabs, VLC...).
        return _run(["playerctl", action])


# ---------- screenshot ----------
#
# take_screenshot() returns one of these words, and system.py turns it into a reply:
#   "saved"       - the picture is at path
#   "waiting"     - GNOME is showing its "Allow screenshots?" question and the
#                   user hasn't answered yet (the picture is saved once they do)
#   "denied"      - the user said no, or the desktop cancelled it
#   "timeout"     - the screenshot program got stuck
#   "unavailable" - this computer has no way to take one

# How long to wait for the screenshot before telling the user to look at the
# "Allow screenshots?" question. Only the first screenshot ever asks.
PORTAL_WAIT_SECONDS = 30
# After that we keep listening in the background this long, so the picture is
# still saved if the user clicks Allow a little later.
PORTAL_GIVE_UP_SECONDS = 120
# gnome-screenshot is only a fallback; if it hasn't finished by now it is stuck.
GNOME_SCREENSHOT_TIMEOUT = 5


def take_screenshot(path: Path) -> str:
    """Save a screenshot of the whole screen to path. Returns a status word (see above)."""
    if is_windows():
        _mss_screenshot(path)
        return "saved"
    else:
        return _linux_screenshot(path)


def _linux_screenshot(path: Path) -> str:
    # The "desktop portal" is the official way for apps to take screenshots on
    # modern Ubuntu. It works on Wayland, where programs like mss only get a
    # black picture and gnome-screenshot can hang.
    status = _portal_screenshot(path)
    if status != "unavailable":
        return status

    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        if not shutil.which("gnome-screenshot"):
            return "unavailable"
        try:
            ok = _run(["gnome-screenshot", "-f", str(path)], timeout=GNOME_SCREENSHOT_TIMEOUT)
        except subprocess.TimeoutExpired:
            log.warning("gnome-screenshot did not finish in %s s", GNOME_SCREENSHOT_TIMEOUT)
            return "timeout"
        if ok:
            return "saved"
        return "unavailable"

    # Old-style X11 session with no portal: mss can read the screen directly.
    _mss_screenshot(path)
    return "saved"


class PortalUnavailable(Exception):
    """The desktop portal isn't running or doesn't offer screenshots."""


def _portal_screenshot(path: Path) -> str:
    """
    Ask the portal for a screenshot, waiting at most PORTAL_WAIT_SECONDS.

    The asking happens in a background thread. If the user hasn't answered
    GNOME's permission question in time we return "waiting" so Jarvis can
    tell them, and the thread carries on and saves the picture once they do.
    """
    outcome = {}
    finished = threading.Event()

    def worker():
        outcome["status"] = _portal_worker(path)
        finished.set()

    threading.Thread(target=worker, daemon=True).start()
    if finished.wait(PORTAL_WAIT_SECONDS):
        return outcome["status"]
    return "waiting"


def _portal_worker(path: Path) -> str:
    """Runs in the background thread. Never raises: a thread's error would be lost."""
    try:
        uri = _ask_portal_for_screenshot(PORTAL_GIVE_UP_SECONDS)
    except PortalUnavailable as error:
        log.info("Screenshot portal unavailable: %s", error)
        return "unavailable"
    except TimeoutError:
        log.warning("Nobody answered the screenshot permission question")
        return "timeout"
    except Exception:
        log.exception("Screenshot through the portal failed")
        return "unavailable"

    if uri is None:
        log.info("Screenshot was denied or cancelled")
        return "denied"

    # The portal saves the picture where it likes (usually ~/Pictures) and
    # tells us where with a "file://..." link. Move it to our folder and name.
    portal_file = Path(unquote(urlparse(uri).path))
    shutil.move(portal_file, path)
    log.info("Screenshot saved to %s", path)
    return "saved"


def _ask_portal_for_screenshot(timeout: float):
    """
    Talk to org.freedesktop.portal.Screenshot over D-Bus.
    Returns the picture's file:// link, or None if the user said no.

    How the portal works: we call Screenshot(), it answers straight away with
    a "request" object, and later that request sends a Response signal with
    the result. We must start listening for the signal BEFORE calling, or a
    quick answer could arrive before we are listening and be missed.
    """
    # Imported here because jeepney only exists on Linux (see requirements.txt).
    from jeepney import DBusAddress, DBusErrorResponse, MatchRule, new_method_call
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import unwrap_msg

    try:
        connection = open_dbus_connection(bus="SESSION")
    except Exception as error:
        raise PortalUnavailable(f"no D-Bus session: {error}") from error

    with connection:
        # The request object's path is predictable: our connection name
        # (":1.42" becomes "1_42") plus a token we choose.
        token = f"jarvis{uuid.uuid4().hex[:8]}"
        sender = connection.unique_name.lstrip(":").replace(".", "_")
        request_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

        rule = MatchRule(type="signal", interface="org.freedesktop.portal.Request",
                         member="Response", path=request_path)
        unwrap_msg(connection.send_and_get_reply(message_bus.AddMatch(rule)))

        with connection.filter(rule) as responses:
            portal = DBusAddress("/org/freedesktop/portal/desktop",
                                 bus_name="org.freedesktop.portal.Desktop",
                                 interface="org.freedesktop.portal.Screenshot")
            # interactive=False: take the whole screen without showing GNOME's
            # "choose an area" window. The first argument "" is a parent window id.
            options = {"handle_token": ("s", token), "interactive": ("b", False)}
            call = new_method_call(portal, "Screenshot", "sa{sv}", ("", options))
            try:
                unwrap_msg(connection.send_and_get_reply(call, timeout=5))
            except (DBusErrorResponse, TimeoutError) as error:
                raise PortalUnavailable(str(error)) from error

            # Wait for the answer. This raises TimeoutError if nobody answers.
            signal = connection.recv_until_filtered(responses, timeout=timeout)

    response_code, results = signal.body
    if response_code != 0:   # 0 = success, 1 = user said no, 2 = other failure
        return None
    return results["uri"][1]   # each result is (type, value); the URI is a string


def _mss_screenshot(path: Path) -> bool:
    import mss
    with mss.MSS() as screen:
        # mon=-1 means "all screens in one picture"; shot() saves it as a PNG.
        screen.shot(mon=-1, output=str(path))
    return True


# ---------- lock ----------

def lock_screen() -> bool:
    if is_windows():
        return _run(["rundll32.exe", "user32.dll,LockWorkStation"])
    else:
        return _run(["loginctl", "lock-session"])


# ---------- shutdown / restart / log out ----------
#
# Windows: "shutdown /s /t 60" schedules it and "shutdown /a" cancels it.
#
# Ubuntu: we can't just run "shutdown": on GNOME the session manager holds a
# "block" inhibitor so that IT handles power actions (asking apps to save,
# etc.), and systemd refuses with "Operation denied due to active block
# inhibitor". So on Linux, Jarvis waits 60 s with its own timer, then asks
# GNOME's session manager over D-Bus. On other desktops it asks systemd.
# Inhibitors are never ignored: if an app is blocking, we say which.

_power_timer = None    # the pending 60 s timer, so "cancel shutdown" can stop it

GNOME = ["gdbus", "call", "--session", "--dest", "org.gnome.SessionManager"]
GNOME_PATH = "/org/gnome/SessionManager"
GNOME_LOGOUT_FLAG = 1          # inhibitor flag meaning "don't log out" (shutdown needs log out too)
# RequestShutdown/RequestReboot act without showing GNOME's own "Power off?" dialog
# (you already said "confirm" and waited 60 s). They still respect inhibitors.
# Logout mode 1 = no dialog but respect inhibitors (mode 2 would ignore them: never used).
GNOME_METHODS = {"shutdown": ["RequestShutdown"], "restart": ["RequestReboot"],
                 "logout": ["Logout", "1"]}
SYSTEMCTL = {"shutdown": "poweroff", "restart": "reboot"}


def schedule_power(action: str, seconds: int = 60, on_fail=None) -> bool:
    """
    Do action ("shutdown", "restart" or "logout") after `seconds`.
    on_fail(message) is called later, from the timer thread, if it gets blocked.
    """
    global _power_timer
    cancel_power()                      # only ever one pending power action
    if is_windows() and action != "logout":
        flag = "/s" if action == "shutdown" else "/r"
        return _run(["shutdown", flag, "/t", str(seconds)])

    # Linux (all actions), and log out on Windows (which can't be scheduled).
    def when_time_is_up():
        problem = power_now(action)
        if problem and on_fail:
            on_fail(problem)

    _power_timer = threading.Timer(seconds, when_time_is_up)
    _power_timer.daemon = True
    _power_timer.start()
    return True


def cancel_power() -> bool:
    """Cancel a pending shutdown, restart or log out."""
    global _power_timer
    if _power_timer is not None:
        _power_timer.cancel()
        _power_timer = None
    if is_windows():
        _run(["shutdown", "/a"])       # fails harmlessly if nothing was scheduled
    return True


def power_now(action: str):
    """
    Shut down / restart / log out right now.
    Returns None if the request was accepted, or a sentence saying what went wrong.
    """
    log.info("power action now: %s", action)
    if is_windows():
        # Only log out comes here on Windows; shutdown/restart are scheduled by Windows itself.
        ok = _run(["shutdown", "/l"])
        return None if ok else "Windows refused to log out."

    if _gnome_session_running():
        inhibitors = gnome_inhibitors()
        if len(inhibitors) == 1 and inhibitors[0][1] == TERMINAL_REASON:
            return TERMINAL_BUSY
        if inhibitors:
            return blocker_sentence(*inhibitors[0]) + "."
        result = subprocess.run(GNOME + ["--object-path", GNOME_PATH, "--method",
                                         f"org.gnome.SessionManager.{GNOME_METHODS[action][0]}",
                                         *GNOME_METHODS[action][1:]],
                                capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            log.warning("GNOME refused %s: %s", action, result.stderr.strip())
            return "GNOME refused: " + result.stderr.strip().split(":")[-1].strip() + "."
        return None

    # Not GNOME: ask systemd directly. --check-inhibitors=yes makes systemctl
    # refuse (and say who's blocking) instead of overriding anything.
    if action == "logout":
        command = ["loginctl", "terminate-session", os.environ.get("XDG_SESSION_ID", "")]
    else:
        command = ["systemctl", SYSTEMCTL[action], "--check-inhibitors=yes"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        log.warning("%s refused: %s", command[0], result.stderr.strip())
        return describe_systemd_refusal(result.stderr)
    return None


def _gnome_call(path: str, method: str) -> str:
    """Call a no-argument GNOME session method and return gdbus's printed answer."""
    result = subprocess.run(GNOME + ["--object-path", path, "--method", method],
                            capture_output=True, text=True, timeout=5)
    return result.stdout.strip() if result.returncode == 0 else ""


def _gnome_session_running() -> bool:
    if not shutil.which("gdbus"):
        return False
    return _gnome_call(GNOME_PATH, "org.gnome.SessionManager.IsSessionRunning") == "(true,)"


# GNOME Terminal gives this reason while a program runs inside it. Very often
# that program is Jarvis itself, so power.py has a special message for it.
TERMINAL_REASON = "A foreground process is running"
TERMINAL_BUSY = "terminal busy"   # what power_now returns when that's the only blocker


def gnome_blockers() -> list[str]:
    """Apps blocking log out / shut down, as sentences like
    "TextEditor is blocking it: there are unsaved changes"."""
    return [blocker_sentence(app, reason) for app, reason in gnome_inhibitors()]


def blocker_sentence(app: str, reason: str) -> str:
    return f"{friendly_app_name(app)} is blocking it: {reason or 'no reason given'}"


def gnome_inhibitors() -> list[tuple[str, str]]:
    """
    Apps telling GNOME "don't log out / shut down now", as (app id, reason) pairs.
    gdbus prints answers like  ('org.gnome.TextEditor',)  or  (uint32 1,)  so we pick them apart.
    """
    answer = _gnome_call(GNOME_PATH, "org.gnome.SessionManager.GetInhibitors")
    inhibitors = []
    for path in re.findall(r"'(/org/gnome/SessionManager/Inhibitor\d+)'", answer):
        # The answer looks like "(uint32 1,)": take the number AFTER "uint32 "
        # (a plain "first number" would wrongly grab the 32 in "uint32").
        flags = re.search(r"uint32 (\d+)", _gnome_call(path, "org.gnome.SessionManager.Inhibitor.GetFlags"))
        if not flags or not int(flags.group(1)) & GNOME_LOGOUT_FLAG:
            continue        # e.g. only blocks suspend: doesn't matter for shutdown
        app = _first_string(_gnome_call(path, "org.gnome.SessionManager.Inhibitor.GetAppId"))
        reason = _first_string(_gnome_call(path, "org.gnome.SessionManager.Inhibitor.GetReason"))
        inhibitors.append((app, reason))
    return inhibitors


def _first_string(gdbus_answer: str) -> str:
    match = re.search(r"'(.*)'", gdbus_answer)
    return match.group(1) if match else ""


def friendly_app_name(app_id: str) -> str:
    """'/usr/bin/claude-desktop' -> 'claude-desktop'; 'org.gnome.TextEditor' -> 'TextEditor'."""
    if not app_id:
        return "An app"
    name = app_id.rsplit("/", 1)[-1].removesuffix(".desktop")
    return name.rsplit(".", 1)[-1] if name.count(".") >= 2 else name


def describe_systemd_refusal(stderr: str) -> str:
    """Turn systemctl's refusal into a short sentence naming the blocker."""
    # e.g.: Operation inhibited by "gnome-session" (PID 3234 "gnome-session-s", user farhan),
    #       reason is "user session inhibited".
    match = re.search(r'inhibited by "([^"]+)".*?reason is "([^"]+)"', stderr, re.S)
    if match:
        return f"{match.group(1)} is blocking it: {match.group(2)}."
    return "The system refused: " + (stderr.strip().splitlines() or ["no reason given"])[-1]


# ---------- the HUD window (jarvis/hud/hud.py) ----------

def hud_gui() -> str:
    """Which pywebview backend draws the HUD: Edge WebView2 on Windows, GTK + WebKit on Ubuntu."""
    if is_windows():
        return "edgechromium"
    else:
        return "gtk"


def hud_window_options() -> dict:
    """
    Extra pywebview create_window() settings for the HUD.
    Windows: focus=False, so clicking a HUD button doesn't bring the window in front
    of your other windows (it's a live wallpaper there).
    Ubuntu: a normal window you can show and hide; nothing extra.
    """
    if is_windows():
        return {"focus": False}
    else:
        return {}


def hud_send_to_back(window_title: str) -> None:
    """
    Windows: put the HUD behind every other window, like a wallpaper
    (SetWindowPos with HWND_BOTTOM, without moving, resizing or focusing it).
    Ubuntu: nothing (GNOME has no "always at the bottom" for normal windows).
    """
    if is_windows():
        import win32con   # pywin32, installed on Windows only
        import win32gui
        hwnd = win32gui.FindWindow(None, window_title)
        if hwnd:
            flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
            win32gui.SetWindowPos(hwnd, win32con.HWND_BOTTOM, 0, 0, 0, 0, flags)
    else:
        pass


def _split_nmcli_line(line: str) -> list[str]:
    """nmcli -t separates fields with ':' and writes a ':' inside a name as '\\:'."""
    fields = re.split(r"(?<!\\):", line)
    return [field.replace("\\:", ":") for field in fields]


def parse_nmcli_wifi(output: str):
    """From 'nmcli -t -f ACTIVE,SSID,SIGNAL device wifi list': (name, signal %) of the
    connected network, or None."""
    for line in output.splitlines():
        fields = _split_nmcli_line(line)
        if len(fields) == 3 and fields[0] == "yes":
            return fields[1], int(fields[2] or 0)
    return None


def parse_netsh_wifi(output: str):
    """From 'netsh wlan show interfaces': (name, signal %) or None if not connected."""
    # "BSSID" lines also contain "SSID", so the line must START with SSID.
    name = re.search(r"^\s*SSID\s*:\s*(.+?)\s*$", output, re.M)
    signal_match = re.search(r"^\s*Signal\s*:\s*(\d+)\s*%", output, re.M)
    if not name:
        return None
    return name.group(1), int(signal_match.group(1)) if signal_match else 0


def wifi_status():
    """The Wi-Fi network you're on and its signal: ("HomeWifi", 72), or None. Never raises."""
    try:
        if is_windows():
            result = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                                    text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
            return parse_netsh_wifi(result.stdout)
        else:
            # --rescan no: just report, don't make the Wi-Fi card scan every time.
            result = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi",
                                     "list", "--rescan", "no"], capture_output=True, text=True,
                                    timeout=5)
            return parse_nmcli_wifi(result.stdout)
    except Exception:
        log.debug("could not read the Wi-Fi status", exc_info=True)
        return None
