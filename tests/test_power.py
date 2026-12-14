"""
Tests for shutdown / restart / log out in os_helper.py. Run with:  pytest

Nothing real is shut down: subprocess.run is replaced with a fake that
records each command and answers the way gdbus / systemctl would.
"""

import time
from types import SimpleNamespace

import pytest

from jarvis import os_helper

INHIBITORS = "([objectpath '/org/gnome/SessionManager/Inhibitor95', '/org/gnome/SessionManager/Inhibitor23'],)"
# What gdbus prints for each question, copied from the real system.
GNOME_ANSWERS = {
    "IsSessionRunning": "(true,)",
    "GetInhibitors": INHIBITORS,
    ("Inhibitor95", "GetFlags"): "(uint32 4,)",          # suspend only: irrelevant
    ("Inhibitor95", "GetAppId"): "('/usr/bin/claude-desktop',)",
    ("Inhibitor95", "GetReason"): "('Electron',)",
    ("Inhibitor23", "GetFlags"): "(uint32 1,)",          # log out: blocks shutdown
    ("Inhibitor23", "GetAppId"): "('',)",
    ("Inhibitor23", "GetReason"): "('A foreground process is running',)",
}


@pytest.fixture
def system(monkeypatch):
    """A fake Ubuntu. Returns (commands_run, settings you can change)."""
    commands = []
    settings = {"gnome": True, "inhibitors": INHIBITORS, "refuse": None}
    monkeypatch.setattr(os_helper, "is_windows", lambda: False)
    monkeypatch.setattr(os_helper.shutil, "which", lambda name: "/usr/bin/" + name)

    def fake_run(command, **kwargs):
        commands.append(command)
        method = command[-1] if "--method" in command[-2:] else None
        if command[0] == "gdbus" and method:
            name = method.rsplit(".", 1)[-1]
            path = command[command.index("--object-path") + 1].rsplit("/", 1)[-1]
            if name == "IsSessionRunning":
                answer = "(true,)" if settings["gnome"] else ""
            elif name == "GetInhibitors":
                answer = settings["inhibitors"]
            else:
                answer = GNOME_ANSWERS.get((path, name), "()")
            return SimpleNamespace(returncode=0 if answer else 1, stdout=answer, stderr="")
        if settings["refuse"]:
            return SimpleNamespace(returncode=1, stdout="", stderr=settings["refuse"])
        return SimpleNamespace(returncode=0, stdout="()", stderr="")

    monkeypatch.setattr(os_helper.subprocess, "run", fake_run)
    return commands, settings


def acted(commands):
    """The commands that would actually shut down / reboot / log out."""
    words = ("RequestShutdown", "RequestReboot", "Shutdown", "Reboot", "Logout",
             "poweroff", "reboot", "terminate-session")
    return [c for c in commands if any(w in " ".join(c).split(".")[-1].split() or w in c for w in words)]


def test_only_a_busy_terminal_blocks(system):
    commands, _ = system
    assert os_helper.power_now("restart") == os_helper.TERMINAL_BUSY
    assert acted(commands) == []          # never forced


def test_blocked_by_other_app_says_who_and_does_nothing(system, monkeypatch):
    commands, _ = system
    # monkeypatch puts the real answers back after the test.
    monkeypatch.setitem(GNOME_ANSWERS, ("Inhibitor23", "GetAppId"), "('org.gnome.TextEditor',)")
    monkeypatch.setitem(GNOME_ANSWERS, ("Inhibitor23", "GetReason"), "('There are unsaved changes',)")
    problem = os_helper.power_now("restart")
    assert problem == "TextEditor is blocking it: There are unsaved changes."
    assert acted(commands) == []


def test_terminal_plus_another_blocker_names_the_first(system):
    commands, settings = system
    settings["inhibitors"] = "([objectpath '/org/gnome/SessionManager/Inhibitor23', '/org/gnome/SessionManager/Inhibitor23'],)"
    assert os_helper.power_now("shutdown") == "An app is blocking it: A foreground process is running."


@pytest.mark.parametrize("problem, spoken", [
    (os_helper.TERMINAL_BUSY,
     "Sir, a terminal is still running a program, maybe me. "
     "Close it or run me from autostart, then try again."),
    ("TextEditor is blocking it: There are unsaved changes.",
     "Sir, I couldn't shut down. TextEditor is blocking it: There are unsaved changes."),
])
def test_power_skill_speaks_the_problem(monkeypatch, problem, spoken):
    from jarvis import confirm
    from jarvis.skills import power
    said = []
    monkeypatch.setattr(confirm, "confirmed", lambda action: True)
    monkeypatch.setattr(power, "_say", said.append)
    # Pretend the 60 seconds are up and the shutdown was refused.
    monkeypatch.setattr(os_helper, "schedule_power",
                        lambda action, seconds, on_fail: on_fail(problem) or True)
    reply = power.power("shutdown", "sir")
    assert reply == "Shutting down in 60 seconds, sir. Say cancel shut down to stop it."
    assert said == [spoken]


def test_suspend_only_inhibitors_dont_block(system):
    commands, settings = system
    settings["inhibitors"] = "([objectpath '/org/gnome/SessionManager/Inhibitor95'],)"
    assert os_helper.power_now("restart") is None
    assert commands[-1][-1] == "org.gnome.SessionManager.RequestReboot"


@pytest.mark.parametrize("action, method", [
    ("shutdown", ["org.gnome.SessionManager.RequestShutdown"]),
    ("restart", ["org.gnome.SessionManager.RequestReboot"]),
    ("logout", ["org.gnome.SessionManager.Logout", "1"]),     # 1 = no dialog, respect inhibitors
])
def test_gnome_methods(action, method, system):
    commands, settings = system
    settings["inhibitors"] = "(@ao [],)"   # nothing blocking
    assert os_helper.power_now(action) is None
    assert commands[-1][-len(method):] == method


def test_never_forces_logout(system):
    commands, settings = system
    settings["inhibitors"] = "(@ao [],)"
    os_helper.power_now("logout")
    assert "2" not in commands[-1][-1:]    # mode 2 would ignore inhibitors


def test_gnome_refusal_is_reported(system, monkeypatch):
    commands, settings = system
    settings["inhibitors"] = "(@ao [],)"
    real_fake = os_helper.subprocess.run

    def refuse_reboot(command, **kwargs):
        if command[-1].endswith("RequestReboot"):
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="GDBus.Error:org.gnome.SessionManager.NotInRunning: Reboot interface is only available during the Running phase")
        return real_fake(command, **kwargs)
    monkeypatch.setattr(os_helper.subprocess, "run", refuse_reboot)
    assert os_helper.power_now("restart").startswith("GNOME refused:")


@pytest.mark.parametrize("action, command", [
    ("shutdown", ["systemctl", "poweroff", "--check-inhibitors=yes"]),
    ("restart", ["systemctl", "reboot", "--check-inhibitors=yes"]),
])
def test_other_desktops_use_systemctl(action, command, system):
    commands, settings = system
    settings["gnome"] = False
    assert os_helper.power_now(action) is None
    assert commands[-1] == command


def test_systemctl_refusal_names_the_blocker(system):
    commands, settings = system
    settings["gnome"] = False
    settings["refuse"] = ('Operation inhibited by "gnome-session" (PID 3234 "gnome-session-s", '
                          'user farhan), reason is "user session inhibited".\n')
    assert os_helper.power_now("shutdown") == "gnome-session is blocking it: user session inhibited."


def test_timer_reports_problem_after_delay(system):
    problems = []
    os_helper.schedule_power("restart", 0.05, on_fail=problems.append)
    time.sleep(0.3)
    assert problems == [os_helper.TERMINAL_BUSY]


def test_cancel_stops_the_timer(system):
    commands, settings = system
    settings["inhibitors"] = "(@ao [],)"
    os_helper.schedule_power("shutdown", 0.2)
    os_helper.cancel_power()
    time.sleep(0.4)
    assert acted(commands) == []          # the timer never fired


@pytest.mark.parametrize("app_id, name", [
    ("", "An app"),
    ("/usr/bin/claude-desktop", "claude-desktop"),
    ("org.gnome.TextEditor", "TextEditor"),
    ("firefox.desktop", "firefox"),
])
def test_friendly_app_name(app_id, name):
    assert os_helper.friendly_app_name(app_id) == name
