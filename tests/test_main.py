"""Tests for main.py helpers. Run with:  pytest"""

from datetime import datetime

import pytest

from jarvis import main, state
from jarvis.main import is_cancel
from jarvis.skills import location, time_date, weather


def test_cancel_phrases():
    for text in ["Stop.", "cancel", "Never mind.", "Nevermind!", "  STOP  "]:
        assert is_cancel(text), text


def test_not_cancel():
    # Only a command that is JUST the cancel word counts.
    for text in ["", "Stop the music.", "Cancel my alarm", "What time is it?"]:
        assert not is_cancel(text), text


# ---------- start-up greeting ----------


@pytest.fixture
def temp_state(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "STATE_FILE", tmp_path / "state.json")


def test_first_start_since_boot(temp_state):
    assert main.first_start_since_boot(1000.0)           # never greeted
    main.remember_greeting(1000.0)
    assert not main.first_start_since_boot(1000.0)       # same boot
    assert not main.first_start_since_boot(1001.5)       # Windows boot_time() wobble
    assert main.first_start_since_boot(5000.0)           # rebooted since


def test_greeting_sentence(monkeypatch):
    monkeypatch.setattr(time_date, "part_of_day", lambda: "morning")
    monkeypatch.setattr(time_date, "spoken_time", lambda: "7:05 AM")
    monkeypatch.setattr(location, "current_city", lambda: ("Chennai", "internet"))
    monkeypatch.setattr(weather, "conditions", lambda city: "sunny and 24 degrees")
    assert main.greeting_sentence("sir", online=True) == (
        "Good morning, sir. It's 7:05 AM, sunny and 24 degrees in Chennai.")
    assert main.greeting_sentence("sir", online=False) == (
        "Good morning, sir. It's 7:05 AM. I can't reach the internet yet.")


def test_greeting_without_weather(monkeypatch):
    monkeypatch.setattr(time_date, "part_of_day", lambda: "evening")
    monkeypatch.setattr(time_date, "spoken_time", lambda: "7:05 PM")
    monkeypatch.setattr(location, "current_city", lambda: ("Chennai", "internet"))

    def broken(city):
        raise ConnectionError("wttr.in is down")
    monkeypatch.setattr(weather, "conditions", broken)
    assert main.greeting_sentence("sir", online=True) == "Good evening, sir. It's 7:05 PM."


@pytest.mark.parametrize("hour, part", [(0, "morning"), (11, "morning"), (12, "afternoon"),
                                        (16, "afternoon"), (17, "evening"), (23, "evening")])
def test_part_of_day(monkeypatch, hour, part):
    monkeypatch.setattr(time_date, "_now", lambda: datetime(2026, 12, 14, hour, 5))
    assert time_date.part_of_day() == part
