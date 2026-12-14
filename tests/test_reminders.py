"""
Tests for reminders firing (announcements.py), missed reminders, self-hearing,
and "list / cancel / clear my reminders". Run with:  pytest

conftest.py gives every test its own empty reminders.json.
No speakers: speech.speak is replaced with a fake that records what was said.
"""

import json
import queue
from datetime import datetime, timedelta

import numpy as np
import pytest

from jarvis import announcements, audio_in, claude_bridge, news, router, speech
from jarvis.skills import reminders

NOW = datetime(2026, 12, 14, 10, 0)


@pytest.fixture
def voice(monkeypatch):
    """Fake speech. Returns the list of everything 'said'."""
    said = []
    monkeypatch.setattr(speech, "speak", said.append)
    monkeypatch.setattr(reminders, "notify", lambda message: None)
    # Read the file on every call (no 1-second wait) and start with an empty queue.
    monkeypatch.setattr(announcements, "CHECK_REMINDERS_EVERY", 0)
    monkeypatch.setattr(announcements, "_messages", queue.Queue())
    audio_in.wake_event.clear()
    yield said
    audio_in.wake_event.clear()


def saved_items():
    if not reminders.REMINDERS_FILE.exists():
        return []
    return json.loads(reminders.REMINDERS_FILE.read_text())


def add_due_reminder(label, minutes_ago=1):
    reminders._add(datetime.now() - timedelta(minutes=minutes_ago), "reminder", label)


# ---------- a due reminder is said exactly once ----------

def test_due_reminder_fires_once(voice):
    add_due_reminder("build the website")
    announcements.speak_pending("sir")
    announcements.speak_pending("sir")        # the next check finds nothing
    assert voice == ["Reminder, sir: build the website."]
    assert saved_items() == []


def test_removed_from_file_before_it_is_spoken(voice, monkeypatch):
    add_due_reminder("call mom")
    file_when_speaking = []
    monkeypatch.setattr(speech, "speak", lambda text: file_when_speaking.append(saved_items()))
    announcements.speak_pending("sir")
    assert file_when_speaking == [[]]         # already gone while it was being said


def test_said_reminder_does_not_come_back_after_restart(voice):
    add_due_reminder("build the website")
    announcements.speak_pending("sir")
    # A restart starts from reminders.json alone: nothing left to say.
    assert reminders.take_missed("sir") == []
    announcements.speak_pending("sir")
    assert voice == ["Reminder, sir: build the website."]


def test_several_due_reminders_each_said_once(voice):
    add_due_reminder("first", minutes_ago=2)
    add_due_reminder("second", minutes_ago=1)
    reminders._add(datetime.now() + timedelta(hours=1), "reminder", "later")
    announcements.speak_pending("sir")
    assert voice == ["Reminder, sir: first.", "Reminder, sir: second."]
    assert [i["label"] for i in saved_items()] == ["later"]


def test_waits_while_user_is_talking(voice):
    add_due_reminder("stretch")
    audio_in.wake_event.set()                  # "hey jarvis" was just heard
    announcements.speak_pending("sir")
    assert voice == []
    assert len(saved_items()) == 1             # still waiting, not lost
    audio_in.wake_event.clear()
    announcements.speak_pending("sir")
    assert voice == ["Reminder, sir: stretch."]


# ---------- missed while Jarvis was off ----------

def test_missed_reminders_said_once_then_removed():
    reminders._add(datetime(2026, 12, 14, 15, 0), "reminder", "call dad")
    reminders._add(datetime(2026, 12, 13, 9, 30), "timer", "5 minutes")
    reminders._add(datetime(2026, 12, 14, 18, 0), "reminder", "not yet")
    now = datetime(2026, 12, 14, 17, 0)
    assert reminders.take_missed("sir", now=now) == [
        "Your 5 minutes timer went off yesterday at 9:30 AM while I was off, sir.",
        "You missed a reminder at 3:00 PM: call dad.",
    ]
    assert reminders.take_missed("sir", now=now) == []          # only once
    assert [i["label"] for i in saved_items()] == ["not yet"]


# ---------- nothing talks over anything ----------

def test_research_result_is_queued_not_spoken(voice):
    claude_bridge._announce("Sir, your research is done.")
    assert voice == []                         # a background thread never speaks
    announcements.speak_pending("sir")
    assert voice == ["Sir, your research is done."]


def test_reminder_waits_for_a_pause_in_the_briefing(voice, monkeypatch):
    parts = [("local", "Local."), ("india", "India.")]

    def speak(text):
        voice.append(text)
        if text == "Local.":
            add_due_reminder("stretch")        # comes due in the middle of a section
    monkeypatch.setattr(speech, "speak", speak)
    news.read_briefing(parts, "sir")
    assert voice == ["Local.", "Reminder, sir: stretch.", "India."]


# ---------- hearing its own voice ----------

@pytest.fixture
def fresh_memory(monkeypatch):
    monkeypatch.setattr(speech, "_recent", [])


def test_own_voice_is_recognised(fresh_memory, monkeypatch):
    speech._recent.append([["Reminder, sir: build the website."], None])   # being said now
    assert speech.is_own_voice("Reminder, sir, build the website.")
    assert speech.is_own_voice("reminder sir build the website")


def test_repeating_a_suggested_command_is_not_own_voice(fresh_memory):
    speech._recent.append([["Try saying 'volume up', sir."], None])
    assert not speech.is_own_voice("Volume up.")


def test_own_voice_forgotten_after_10_seconds(fresh_memory, monkeypatch):
    speech._recent.append([["Reminder, sir: stretch."], 1000.0])
    monkeypatch.setattr(speech.time, "monotonic", lambda: 1000.0 + 11)
    assert not speech.is_own_voice("Reminder, sir: stretch.")
    monkeypatch.setattr(speech.time, "monotonic", lambda: 1000.0 + 9)
    speech._recent.append([["Reminder, sir: stretch."], 1000.0])
    assert speech.is_own_voice("Reminder, sir: stretch.")


def test_record_command_ignores_own_voice(fresh_memory, monkeypatch):
    speech._recent.append([["Reminder, sir: build the website."], None])
    monkeypatch.setattr(audio_in, "record_audio", lambda **k: np.zeros(10, dtype=np.float32))
    monkeypatch.setattr(audio_in, "transcribe", lambda audio: "Reminder, sir, build the website.")
    assert audio_in.record_command() == ""
    assert audio_in.last_was_own_voice
    monkeypatch.setattr(audio_in, "transcribe", lambda audio: "What time is it?")
    assert audio_in.record_command() == "What time is it?"
    assert not audio_in.last_was_own_voice


# ---------- list, cancel, clear ----------

def add_at(label, day, hour):
    reminders._add(datetime(2026, 12, day, hour, 0), "reminder", label)


@pytest.fixture
def three_reminders(monkeypatch):
    monkeypatch.setattr(reminders, "datetime", FixedDatetime)
    add_at("call mom", 14, 17)
    add_at("revise dsa", 15, 9)
    add_at("submit the assignment", 14, 18)
    reminders._add(datetime(2026, 12, 14, 10, 30), "timer", "30 minutes")


class FixedDatetime(datetime):
    """datetime, but now() is always NOW (so 'tomorrow' is predictable)."""
    @classmethod
    def now(cls, tz=None):
        return NOW


def test_list_reminders(three_reminders):
    assert router.handle("List my reminders.") == (
        "You have 3 reminders, sir: call mom at 5:00 PM, submit the assignment at 6:00 PM, "
        "and revise dsa tomorrow at 9:00 AM. There's also 1 timer running.")


def test_list_when_empty():
    assert router.handle("What are my reminders?") == "You have no reminders, sir."


@pytest.mark.parametrize("text", ["Cancel the reminder about mom.", "Delete my call mom reminder",
                                  "Remove the reminder to call mom"])
def test_cancel_reminder(three_reminders, text):
    assert router.handle(text) == "Okay sir, I've cancelled the reminder: call mom."
    assert [i["label"] for i in saved_items()] == ["revise dsa", "submit the assignment", "30 minutes"]


def test_cancel_removes_exact_copies():
    for _ in range(3):
        add_at("build the website", 15, 17)
    add_at("call dad", 15, 18)
    assert router.handle("Cancel the reminder about the website") == (
        "Okay sir, I've cancelled 3 reminders: build the website.")
    assert [i["label"] for i in saved_items()] == ["call dad"]


# ---------- what Whisper mishears: "remainder", "remind her", plurals ----------

def test_live_bug_cancel_the_remainder():
    add_at("call home tonight", 15, 20)
    add_at("call mom", 15, 17)
    assert router.handle("Cancel the remainder about call home.") == (
        "Okay sir, I've cancelled the reminder: call home tonight.")
    assert [i["label"] for i in saved_items()] == ["call mom"]


@pytest.mark.parametrize("text", ["Cancel the remind her about mom.", "Delete my call mom remainder",
                                  "Remove the reminders about calling mom"])
def test_cancel_with_misheard_word(three_reminders, text):
    assert router.handle(text) == "Okay sir, I've cancelled the reminder: call mom."


@pytest.mark.parametrize("text", ["List my remainders.", "What are my remainders?",
                                  "Do I have any reminder?", "Read my remind her"])
def test_list_with_misheard_word(text):
    assert router.handle(text) == "You have no reminders, sir."


@pytest.mark.parametrize("text", ["Clear all remainders.", "Delete all my remainder", "Cancel my remainders"])
def test_clear_with_misheard_word(three_reminders, text):
    assert router.handle(text) == "Done, sir. I've cleared 3 reminders."


def test_cancel_one_remainder_never_clears_all(three_reminders):
    # Singular "remainder" with nothing after it means ONE reminder: ask which.
    assert router.handle("Cancel the remainder.") == "Which reminder should I cancel, sir?"
    assert len(saved_items()) == 4


@pytest.mark.parametrize("text", ["Set a remainder at 5 pm to call mom.", "Remainder at 5 pm to call mom",
                                  "Set a remind her at 5 pm to call mom"])
def test_set_with_misheard_word(text):
    assert router.handle(text).startswith("Okay sir, I'll remind you")
    assert saved_items()[0]["label"] == "call mom"


# ---------- loose matching ----------

@pytest.mark.parametrize("said, label, matches", [
    ("call home", "call home tonight", True),        # extra words in the reminder are fine
    ("calling home", "call home", True),             # word endings differ
    ("the assignmnt", "submit the assignment", True),  # small spelling slip
    ("call dad", "call mom", False),                 # only half the words: not the same reminder
    ("cricket", "call mom", False),
])
def test_loose_match(said, label, matches):
    assert (reminders._match_score(said, label) >= 0.6) == matches


def test_closest_reminder_wins_a_tie():
    add_at("call home tonight", 15, 20)
    add_at("call home", 15, 18)
    assert router.handle("Cancel the reminder about call home") == (
        "Okay sir, I've cancelled the reminder: call home.")


def test_ask_prompt_lists_reminder_commands():
    for command in ["'list my reminders'", "'cancel the reminder about ...'", "'clear all reminders'"]:
        assert command in claude_bridge.ASK_PROMPT


def test_cancel_unknown(three_reminders):
    assert router.handle("Cancel the reminder about cricket") == (
        "I couldn't find a reminder about cricket, sir.")
    assert len(saved_items()) == 4


def test_cancel_which_one(three_reminders):
    assert router.handle("Cancel the reminder") == "Which reminder should I cancel, sir?"


def test_clear_all_keeps_timers(three_reminders):
    assert router.handle("Clear all reminders.") == "Done, sir. I've cleared 3 reminders."
    assert [i["kind"] for i in saved_items()] == ["timer"]


# ---------- tests never touch the real files ----------

def test_tests_use_a_temporary_reminders_file(tmp_path):
    router.handle("Remind me at 5 pm to build the website.")
    assert reminders.REMINDERS_FILE == tmp_path / "reminders.json"
    assert len(saved_items()) == 1
