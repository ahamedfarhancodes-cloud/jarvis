"""Tests for main.py helpers. Run with:  pytest"""

from jarvis.main import is_cancel


def test_cancel_phrases():
    for text in ["Stop.", "cancel", "Never mind.", "Nevermind!", "  STOP  "]:
        assert is_cancel(text), text


def test_not_cancel():
    # Only a command that is JUST the cancel word counts.
    for text in ["", "Stop the music.", "Cancel my alarm", "What time is it?"]:
        assert not is_cancel(text), text
