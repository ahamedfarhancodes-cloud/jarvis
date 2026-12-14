"""
Tests for starting and stopping Jarvis: the single-instance lock, "go to sleep",
"wake up", "restart yourself", "quit", claude_path and the startup log.
Run with:  pytest
"""

import subprocess
import sys
from pathlib import Path

import pytest

from jarvis import audio_in, claude_bridge, main, os_helper, router, speech

PROJECT = Path(__file__).resolve().parent.parent


@pytest.fixture
def said(monkeypatch):
    spoken = []
    monkeypatch.setattr(speech, "speak", spoken.append)
    monkeypatch.setattr(main, "_asleep_until", [None])
    # A fixed sleep length, whatever your config.local.yaml says.
    monkeypatch.setattr(main, "load_config", lambda: {"sleep_minutes": 30})
    return spoken


# ---------- recognising the commands ----------

@pytest.mark.parametrize("text, action", [
    ("Go to sleep.", "sleep"), ("Jarvis, go to sleep for a while", "sleep"), ("Stop listening", "sleep"),
    ("Hey Jarvis, wake up.", "wake"), ("Wake up!", "wake"),
    ("Restart yourself.", "restart"), ("Restart Jarvis", "restart"),
    ("Quit.", "quit"), ("Quit Jarvis please", "quit"), ("Shut yourself down", "quit"),
    # Not about Jarvis itself:
    ("Restart", None),                 # the computer (asks "confirm restart")
    ("Shut down", None), ("Stop", None), ("What time is it?", None),
])
def test_lifecycle_phrases(text, action):
    assert router.lifecycle_command(text) == action


# ---------- sleep and wake ----------

def test_sleep_ignores_everything_but_wake_up(said, monkeypatch):
    heard = iter(["What time is it?", "Hey Jarvis, wake up."])
    monkeypatch.setattr(audio_in, "record_command", lambda chime=False: next(heard))

    main.respond("Go to sleep", "sir")
    assert main.is_asleep()
    assert said == ["Going to sleep for 30 minutes, sir. Say hey Jarvis, wake up when you need me."]

    main.handle_while_asleep("sir")             # "what time is it": ignored, silent
    assert main.is_asleep() and len(said) == 1
    main.handle_while_asleep("sir")             # "wake up"
    assert not main.is_asleep()
    assert said[-1] == "I'm awake, sir."


def test_sleep_ends_by_itself(said, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    main.respond("go to sleep", "sir")
    clock[0] += 29 * 60
    assert main.is_asleep()
    clock[0] += 2 * 60                          # 31 minutes in total
    assert not main.is_asleep()


def test_wake_up_when_awake(said):
    main.respond("wake up", "sir")
    assert said == ["I'm already awake, sir."]


# ---------- restart and quit ----------

def test_quit_and_restart_stop_the_main_loop(said):
    with pytest.raises(main.StopJarvis) as stop:
        main.respond("Quit", "sir")
    assert stop.value.restart is False and said == ["Goodbye, sir."]
    with pytest.raises(main.StopJarvis) as stop:
        main.respond("Restart yourself", "sir")
    assert stop.value.restart is True


def test_stop_is_not_swallowed_by_error_handlers(said):
    # The "never crash" handlers use 'except Exception': StopJarvis must get past them.
    with pytest.raises(main.StopJarvis):
        try:
            main.respond("quit", "sir")
        except Exception:
            pytest.fail("StopJarvis was caught as an ordinary error")


def test_restart_command_runs_the_same_python():
    assert main.restart_command() == [sys.executable, "-m", "jarvis.main", "--restarted"]


# ---------- one Jarvis at a time ----------

HOLD_LOCK = """
import sys, time
from pathlib import Path
from jarvis import os_helper
ok = os_helper.lock_single_instance(Path(sys.argv[1]))
print("locked" if ok else "busy", flush=True)
time.sleep(float(sys.argv[2]))
"""


def run_copy(lock: Path, seconds: float):
    """Another Python process that tries to take the lock (a second Jarvis)."""
    return subprocess.Popen([sys.executable, "-c", HOLD_LOCK, str(lock), str(seconds)],
                            cwd=PROJECT, stdout=subprocess.PIPE, text=True)


def test_second_copy_is_refused(tmp_path):
    lock = tmp_path / "jarvis.lock"
    first = run_copy(lock, 3)
    assert first.stdout.readline().strip() == "locked"
    second = run_copy(lock, 0)
    assert second.stdout.readline().strip() == "busy"
    second.wait()
    first.kill()
    first.wait()


def test_lock_is_free_after_a_crash(tmp_path):
    lock = tmp_path / "jarvis.lock"
    crashed = run_copy(lock, 30)
    assert crashed.stdout.readline().strip() == "locked"
    crashed.kill()                              # no clean exit at all
    crashed.wait()
    assert os_helper.lock_single_instance(lock)
    assert lock.read_text() == str(__import__("os").getpid())
    os_helper.release_single_instance()


def test_restarted_copy_waits_for_the_old_one(tmp_path):
    lock = tmp_path / "jarvis.lock"
    old = run_copy(lock, 1.5)                   # the old Jarvis exits after 1.5 s
    assert old.stdout.readline().strip() == "locked"
    assert not os_helper.lock_single_instance(lock, wait_seconds=0)
    assert os_helper.lock_single_instance(lock, wait_seconds=10)
    os_helper.release_single_instance()
    old.wait()


def test_main_exits_if_already_running(monkeypatch, capsys):
    monkeypatch.setattr(os_helper, "lock_single_instance", lambda path, wait_seconds=0: False)
    monkeypatch.setattr(main, "load_config", lambda: pytest.fail("should exit before loading anything"))
    main.main()
    assert "already running" in capsys.readouterr().out


# ---------- claude_path ----------

def test_claude_path_from_config(monkeypatch, tmp_path):
    claude = tmp_path / "claude"
    claude.write_text("")
    monkeypatch.setattr(claude_bridge, "load_config", lambda: {"claude_path": str(claude)})
    assert claude_bridge.find_claude() == str(claude)


def test_missing_claude_path_falls_back_to_path(monkeypatch, tmp_path):
    monkeypatch.setattr(claude_bridge, "load_config", lambda: {"claude_path": str(tmp_path / "gone")})
    monkeypatch.setattr(claude_bridge.shutil, "which", lambda name: "/usr/bin/claude")
    assert claude_bridge.find_claude() == "/usr/bin/claude"


# ---------- the startup log (no console at login) ----------

def test_output_goes_to_startup_log_without_a_console(monkeypatch, tmp_path):
    log = tmp_path / "startup.log"
    monkeypatch.setattr(main, "STARTUP_LOG", log)
    monkeypatch.setattr(sys, "stdout", None)     # what pythonw.exe gives us
    monkeypatch.setattr(sys, "stderr", None)
    main._send_output_to_startup_log()
    print("hello from pythonw")
    sys.stdout.close()
    assert log.read_text() == "hello from pythonw\n"


def test_console_output_is_left_alone(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "STARTUP_LOG", tmp_path / "startup.log")
    before = sys.stdout
    main._send_output_to_startup_log()
    assert sys.stdout is before
    assert not (tmp_path / "startup.log").exists()


def test_import_error_lands_in_startup_log(tmp_path):
    """Run main.py as pythonw would (no stdout/stderr) with a package missing."""
    home = tmp_path / "home"
    code = ("import sys, builtins; sys.stdout = None; sys.stderr = None\n"
            "real = builtins.__import__\n"
            "def fake(name, *a, **k):\n"
            "    if name == 'psutil': raise ImportError('No module named psutil')\n"
            "    return real(name, *a, **k)\n"
            "builtins.__import__ = fake\n"
            "import runpy; runpy.run_module('jarvis.main', run_name='__main__')\n")
    env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, "-c", code], cwd=PROJECT, env=env, capture_output=True)
    assert "No module named psutil" in (home / "Jarvis" / "startup.log").read_text()


# ---------- the Ubuntu launcher ----------

def test_start_script_logs_a_missing_venv(tmp_path):
    """Copy the launcher into a project with no .venv: it must say so in startup.log."""
    fake_project = tmp_path / "project"
    (fake_project / "scripts").mkdir(parents=True)
    script = fake_project / "scripts" / "start_jarvis.sh"
    script.write_text((PROJECT / "scripts" / "start_jarvis.sh").read_text())
    home = tmp_path / "home"
    env = {"HOME": str(home), "JARVIS_START_DELAY": "0", "PATH": "/usr/bin:/bin"}
    result = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 1
    log = (home / "Jarvis" / "startup.log").read_text()
    assert "=== start_jarvis.sh at" in log and "No .venv found" in log
