"""Tests for the HUD bridge and its data, without opening a window. Run with:  pytest"""

import json
import queue
from pathlib import Path

from jarvis import os_helper, router
from jarvis.hud import hud, panels


# ---------- the bridge drops updates while the window is closed ----------

def test_updates_are_dropped_when_window_is_closed(monkeypatch):
    monkeypatch.setattr(hud, "_process", None)
    outbox = queue.Queue()
    monkeypatch.setattr(hud, "_outbox", outbox)
    hud.set_level(0.5)
    hud.update_panel("todo", ["a"])
    assert outbox.empty()


class FakeProcess:
    """Looks like a running subprocess.Popen to hud.py."""
    def poll(self):
        return None


def test_updates_are_queued_while_window_is_open(monkeypatch):
    monkeypatch.setattr(hud, "_process", FakeProcess())
    outbox = queue.Queue(maxsize=2)
    monkeypatch.setattr(hud, "_outbox", outbox)
    hud.set_state("thinking")
    hud.set_level(1.7)                     # clamped to 1
    hud.set_level(0.2)                     # queue full: dropped, not blocking
    assert outbox.get_nowait() == {"type": "state", "state": "thinking"}
    assert outbox.get_nowait() == {"type": "level", "level": 1.0}
    assert outbox.empty()


def test_transcript_none_keeps_the_other_half(monkeypatch):
    monkeypatch.setattr(hud, "_process", None)
    monkeypatch.setattr(hud, "_transcript", {"you": "", "jarvis": ""})
    hud.set_transcript("what time is it", "")
    hud.set_transcript(jarvis="It's 5 PM, sir.")
    assert hud._transcript == {"you": "what time is it", "jarvis": "It's 5 PM, sir."}


def test_error_is_a_flash_not_a_lasting_state(monkeypatch):
    monkeypatch.setattr(hud, "_process", None)
    monkeypatch.setattr(hud, "_state", ["thinking"])
    hud.set_state("error")
    assert hud.current_state() == "thinking"


def test_window_side_keeps_only_the_latest_level():
    inbox = queue.Queue()
    for message in [{"type": "level", "level": 0.1}, {"type": "state", "state": "speaking"},
                    {"type": "level", "level": 0.9}]:
        inbox.put(message)
    messages, gone = hud._take_batch(inbox)
    assert not gone
    assert messages == [{"type": "state", "state": "speaking"}, {"type": "level", "level": 0.9}]


def test_window_side_notices_jarvis_has_gone():
    inbox = queue.Queue()
    inbox.put(None)
    assert hud._take_batch(inbox) == ([], True)


def test_button_click_reaches_the_main_loop(monkeypatch):
    clicks = queue.Queue()
    monkeypatch.setattr(hud, "_clicks", clicks)

    class Lines(FakeProcess):
        stdout = [json.dumps({"type": "button", "name": "Notes"}) + "\n", "not json\n"]
    hud._read_loop(Lines())
    assert hud.next_button() == "Notes"
    assert hud.next_button() is None


def test_html_file_is_there():
    assert hud.HTML_FILE.exists()
    assert "hud.receive" in hud.HTML_FILE.read_text(encoding="utf-8")


# ---------- voice commands ----------

def test_hud_voice_commands(monkeypatch):
    monkeypatch.setattr(hud, "show", lambda: True)
    monkeypatch.setattr(hud, "hide", lambda: True)
    monkeypatch.setattr(hud, "on_top", lambda: True)
    assert router.handle("Show HUD.") == "HUD is up, sir."
    assert router.handle("hide the hud") == "HUD hidden, sir."
    assert router.handle("HUD on top") == "HUD on top, sir."
    assert router.handle("open the heads up display") == "HUD is up, sir."


def test_hide_when_closed(monkeypatch):
    monkeypatch.setattr(hud, "hide", lambda: False)
    assert router.handle("hide hud") == "The HUD isn't open, sir."


# ---------- panel data ----------

def test_stats_have_every_field():
    stats = panels.system_stats(("HomeWifi", 70))
    assert set(stats) == {"cpu", "ram", "disk", "battery", "wifi"}
    assert stats["wifi"] == {"name": "HomeWifi", "signal": 70}
    assert panels.system_stats(None)["wifi"] is None


def test_todo_list_is_newest_first():
    from jarvis.skills import notes
    notes.take_note("first", "sir")
    notes.take_note("second", "sir")
    assert panels.todo_list() == ["second", "first"]


def test_nmcli_wifi():
    out = "no:Neighbour:40\nyes:My\\:Wifi:72\n"
    assert os_helper.parse_nmcli_wifi(out) == ("My:Wifi", 72)
    assert os_helper.parse_nmcli_wifi("no:Other:30\n") is None


def test_netsh_wifi():
    out = ("    Name                   : Wi-Fi\n"
           "    SSID                   : HomeWifi\n"
           "    BSSID                  : aa:bb:cc:dd:ee:ff\n"
           "    Signal                 : 88%\n")
    assert os_helper.parse_netsh_wifi(out) == ("HomeWifi", 88)
    assert os_helper.parse_netsh_wifi("    State : disconnected\n") is None
