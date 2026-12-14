"""
Tests for router.py and the skills. Run with:  pytest

Nothing real happens: os_helper (apps, volume, shutdown...), the web browser,
the internet and the notes/reminders files are all replaced with fakes that
just record what they were asked to do.
"""

import json
from datetime import datetime

import pytest

from jarvis import confirm, news, os_helper, router, state
from jarvis.skills import location, notes, reminders, system, time_date, weather, web


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Replace every side effect with a fake. Returns a list of what was 'done'."""
    done = []

    def fake(name, result=True):
        def record(*args):
            done.append((name, *args))
            return result
        return record

    for name in ["open_app", "change_volume", "set_volume", "set_mute", "set_brightness",
                 "media", "lock_screen", "cancel_power"]:
        monkeypatch.setattr(os_helper, name, fake(name))
    monkeypatch.setattr(os_helper, "schedule_power",
                        lambda action, seconds, on_fail=None: done.append(("schedule_power", action, seconds)) or True)
    monkeypatch.setattr(os_helper, "get_brightness", lambda: 50)
    monkeypatch.setattr(os_helper, "take_screenshot", fake("screenshot", "saved"))
    monkeypatch.setattr(web.webbrowser, "open", fake("browser"))
    monkeypatch.setattr(system, "SCREENSHOT_DIR", tmp_path / "shots")
    monkeypatch.setattr(notes, "_notes_file", lambda: tmp_path / "notes.md")
    monkeypatch.setattr(reminders, "REMINDERS_FILE", tmp_path / "reminders.json")
    monkeypatch.setattr(news, "LOCATION_CACHE", tmp_path / "location.json")
    monkeypatch.setattr(news, "location_override", lambda: "")   # ignore config.local.yaml
    monkeypatch.setattr(state, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(location, "_today", lambda: "2026-12-14")
    return done


# ---------- cleaning up what Whisper wrote ----------

@pytest.mark.parametrize("heard, cleaned", [
    ("What time is it?", "what time is it"),
    ("Jarvis, can you please open VS Code?", "open vs code"),
    ("Hey Jarvis, open the terminal please.", "open the terminal"),
    ("Open github dot com.", "open github.com"),
    ("Remind me at 5 p.m. to call mom.", "remind me at 5 pm to call mom"),
    ("Take a note: please buy milk.", "take a note: please buy milk"),   # middle "please" kept
])
def test_clean(heard, cleaned):
    assert router.clean(heard) == cleaned


# ---------- commands that should NOT be handled locally (-> Claude later) ----------

@pytest.mark.parametrize("text", [
    "What time is it in Tokyo?",
    "Who is the prime minister of India?",
    "Explain linked lists.",
    "Turn off the lights.",
    "Cancel the timer.",
    "Open a new Python project.",
    "",
])
def test_not_local(text, calls):
    assert router.handle(text) is None
    assert calls == []      # and nothing was done


# ---------- time, date, help ----------

def test_time_date_day(monkeypatch):
    monkeypatch.setattr(time_date, "_now", lambda: datetime(2026, 12, 14, 17, 7))
    assert router.handle("What time is it?") == "It's 5:07 PM, sir."
    assert router.handle("What's the date today?") == "Today is Monday, 14 December 2026, sir."
    assert router.handle("What day is it?") == "It's Monday, sir."


def test_midnight_is_12_not_0(monkeypatch):
    monkeypatch.setattr(time_date, "_now", lambda: datetime(2026, 12, 14, 0, 30))
    assert router.handle("time") == "It's 12:30 AM, sir."


def test_what_can_you_do_is_two_sentences():
    reply = router.handle("What can you do?")
    assert reply.count(".") == 2


# ---------- apps, sites, search, YouTube ----------

@pytest.mark.parametrize("text, app", [
    ("Open VS Code.", "vscode"), ("Open Visual Studio Code", "vscode"),
    ("Open the terminal.", "terminal"), ("Launch file manager", "files"),
    ("Open the browser.", "browser"), ("Open calculator", "calculator"),
    ("Open settings.", "settings"),
])
def test_open_app(text, app, calls):
    assert router.handle(text).startswith("Opening")
    assert calls == [("open_app", app)]


def test_open_app_not_installed(calls, monkeypatch):
    monkeypatch.setattr(os_helper, "open_app", lambda app: False)
    assert router.handle("Open VS Code") == "Sorry sir, I couldn't find VS Code on this computer."


def test_open_site(calls):
    assert router.handle("Open github.com.") == "Opening github.com, sir."
    assert router.handle("Go to youtube dot com") == "Opening youtube.com, sir."
    assert calls == [("browser", "https://github.com"), ("browser", "https://youtube.com")]


@pytest.mark.parametrize("text, url", [
    ("Search Google for linked lists", "https://www.google.com/search?q=linked+lists"),
    ("Google DSA roadmap", "https://www.google.com/search?q=dsa+roadmap"),
    ("Search for VIT Vellore on Google", "https://www.google.com/search?q=vit+vellore"),
    ("Search YouTube for lo-fi music", "https://www.youtube.com/results?search_query=lo-fi+music"),
    ("Search lo-fi music on YouTube", "https://www.youtube.com/results?search_query=lo-fi+music"),
])
def test_search(text, url, calls):
    router.handle(text)
    assert calls == [("browser", url)]


class FakePage:
    def __init__(self, text):
        self.text = text


def test_play_on_youtube_opens_first_video(calls, monkeypatch):
    page = 'junk "videoId":"dQw4w9WgXcQ" more "videoId":"aaaaaaaaaaa"'
    monkeypatch.setattr(web.requests, "get", lambda *a, **k: FakePage(page))
    assert router.handle("Play Believer on YouTube.") == "Playing believer on YouTube, sir."
    assert calls == [("browser", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")]


def test_play_on_youtube_falls_back_to_results(calls, monkeypatch):
    def offline(*args, **kwargs):
        raise web.requests.ConnectionError("no internet")
    monkeypatch.setattr(web.requests, "get", offline)
    assert "here are the results" in router.handle("play believer on youtube")
    assert calls == [("browser", "https://www.youtube.com/results?search_query=believer")]


# ---------- volume, brightness, music, screenshot, lock ----------

@pytest.mark.parametrize("text, expected", [
    ("Volume up", ("change_volume", 10)),
    ("Turn the volume down.", ("change_volume", -10)),
    ("Set volume to 40 percent", ("set_volume", 40)),
    ("Volume 75%", ("set_volume", 75)),
    ("Mute", ("set_mute", True)),
    ("Unmute the sound", ("set_mute", False)),
    ("Brightness up", ("set_brightness", 60)),          # fake brightness is 50
    ("Dim the screen", ("set_brightness", 40)),
    ("Set brightness to 30 percent", ("set_brightness", 30)),
    ("Play", ("media", "play")),
    ("Resume.", ("media", "play")),
    ("Stop the music", ("media", "pause")),
    ("Skip this song", ("media", "next")),
    ("Pause.", ("media", "pause")),
    ("Next song", ("media", "next")),
    ("Previous track", ("media", "previous")),
    ("Lock the screen", ("lock_screen",)),
])
def test_system_commands(text, expected, calls):
    assert router.handle(text) is not None
    assert calls == [expected]


def test_volume_never_above_100(calls):
    router.handle("set volume to 150")
    assert calls == [("set_volume", 100)]


def test_nothing_playing(calls, monkeypatch):
    monkeypatch.setattr(os_helper, "media", lambda action: False)
    assert router.handle("next song") == "Nothing is playing right now, sir."


def test_screenshot(calls):
    assert router.handle("Take a screenshot.").startswith("Screenshot saved")
    name, path = calls[0]
    assert name == "screenshot" and path.suffix == ".png"


@pytest.mark.parametrize("status, reply", [
    ("waiting", "Please allow screenshots on the screen, sir."),
    ("denied", "The screenshot was cancelled, sir."),
    ("timeout", "Sorry sir, the screenshot tool got stuck."),
    ("unavailable", "Sorry sir, I can't take screenshots on this computer."),
])
def test_screenshot_other_outcomes(calls, monkeypatch, status, reply):
    monkeypatch.setattr(os_helper, "take_screenshot", lambda path: status)
    assert router.handle("screenshot") == reply


# ---------- power: needs "confirm <action>" ----------

def fake_reply(monkeypatch, reply):
    """Pretend the user answers the confirm question with `reply`."""
    asked = []
    monkeypatch.setattr(confirm, "speak_fn", asked.append)
    monkeypatch.setattr(confirm, "listen_fn", lambda: reply)
    return asked


@pytest.mark.parametrize("command, answer, action", [
    ("Shut down the computer.", "Confirm shutdown.", "shutdown"),
    ("Shutdown", "Confirm, shut down.", "shutdown"),
    ("Restart", "confirm restart", "restart"),
    ("Log out.", "Confirm log out.", "logout"),
])
def test_power_confirmed(command, answer, action, calls, monkeypatch):
    asked = fake_reply(monkeypatch, answer)
    reply = router.handle(command)
    assert asked[0].startswith("Say confirm")
    assert calls == [("schedule_power", action, 60)]
    assert "60 seconds" in reply and "cancel" in reply


@pytest.mark.parametrize("answer", ["Yes.", "Confirm.", "Shutdown.", "", "Confirm restart."])
def test_power_not_confirmed(answer, calls, monkeypatch):
    fake_reply(monkeypatch, answer)
    assert router.handle("shut down") == "Okay sir, I won't shut down."
    assert calls == []      # nothing scheduled


def test_cancel_shutdown(calls):
    assert router.handle("Cancel shutdown.").startswith("Cancelled")
    assert calls == [("cancel_power",)]


# ---------- notes ----------

def test_notes(calls, tmp_path):
    for i in range(1, 8):
        assert router.handle(f"Take a note: item {i}.") == "Noted, sir."
    text = (tmp_path / "notes.md").read_text()
    assert text.startswith("# Jarvis notes") and text.count("\n- ") == 7
    assert router.handle("Read my notes.") == (
        "Your last 5 notes: item 3; item 4; item 5; item 6; item 7.")


def test_no_notes_yet(calls):
    assert router.handle("read my notes") == "You don't have any notes yet, sir."


# ---------- timers and reminders ----------

NOW = datetime(2026, 12, 14, 10, 0, 0)


def saved(tmp_path):
    return json.loads((tmp_path / "reminders.json").read_text())


@pytest.mark.parametrize("text, seconds, label", [
    ("set a timer for 20 minutes", 1200, "20 minutes"),
    ("twenty five minute timer", 1500, "25 minutes"),
    ("timer for 1 hour and 30 minutes", 5400, "1 hour 30 minutes"),
    ("set a timer for half an hour", 1800, "30 minutes"),
    ("set a timer for 90 seconds", 90, "1 minute 30 seconds"),
])
def test_timers(text, seconds, label, calls, tmp_path):
    assert reminders.add_timer(text, "sir", now=NOW) == f"Timer set for {label}, sir."
    item = saved(tmp_path)[0]
    assert item["kind"] == "timer" and item["label"] == label
    assert (datetime.fromisoformat(item["due"]) - NOW).total_seconds() == seconds


def test_timer_routes(calls, tmp_path):
    assert router.handle("Set a timer for 5 minutes.") == "Timer set for 5 minutes, sir."
    assert router.handle("Start a 10 minute timer") == "Timer set for 10 minutes, sir."
    assert router.handle("Set a timer.") == "How long should the timer be, sir?"
    assert len(saved(tmp_path)) == 2


@pytest.mark.parametrize("text, due, task, spoken", [
    ("to call mom at 5 pm", "2026-12-14T17:00:00", "call mom", "at 5:00 PM"),
    ("at 5:30 p.m. to submit the assignment", "2026-12-14T17:30:00", "submit the assignment", "at 5:30 PM"),
    ("in 20 minutes to stretch", "2026-12-14T10:20:00", "stretch", "in 20 minutes"),
    ("to drink water in an hour", "2026-12-14T11:00:00", "drink water", "in 1 hour"),
    ("at 9 am to revise DSA", "2026-12-15T09:00:00", "revise dsa", "tomorrow at 9:00 AM"),  # 9 am passed
    ("tomorrow at 8 to go to the gym", "2026-12-15T08:00:00", "go to the gym", "tomorrow at 8:00 AM"),
    ("at 3 to call dad", "2026-12-14T15:00:00", "call dad", "at 3:00 PM"),   # no am/pm: next 3 o'clock
    # "for <time>" works like "at <time>"
    ("for 5 pm to call mom", "2026-12-14T17:00:00", "call mom", "at 5:00 PM"),
    ("for 5:30 to stretch", "2026-12-14T17:30:00", "stretch", "at 5:30 PM"),
    ("for noon to eat lunch", "2026-12-14T12:00:00", "eat lunch", "at 12:00 PM"),
    ("for tomorrow at 9 am to call mom", "2026-12-15T09:00:00", "call mom", "tomorrow at 9:00 AM"),
    # "for" that isn't a time stays part of the task
    ("to book a table for 2 at 7 pm", "2026-12-14T19:00:00", "book a table for 2", "at 7:00 PM"),
])
def test_reminders(text, due, task, spoken, calls, tmp_path):
    assert reminders.add_reminder(text, "sir", now=NOW) == f"Okay sir, I'll remind you {spoken}."
    item = saved(tmp_path)[0]
    assert item == {**item, "kind": "reminder", "due": due, "label": task}


def test_reminder_needs_a_time(calls):
    assert router.handle("remind me to call mom") == "When should I remind you, sir?"
    # "for 5 minutes" is a length of time, not a clock time ("in 5 minutes" is the way).
    assert router.handle("remind me for 5 minutes") == "When should I remind you, sir?"


class FixedNow(datetime):
    """datetime whose now() is NOW (10 AM), so 5 pm is still later today."""
    @classmethod
    def now(cls, tz=None):
        return NOW


@pytest.mark.parametrize("text", ["Set a reminder for 5 pm to call mom.", "Remind me for 5 pm to call mom.",
                                  "Set a remainder for 5 p.m. to call mom"])
def test_for_time_through_router(text, calls, tmp_path, monkeypatch):
    monkeypatch.setattr(reminders, "datetime", FixedNow)
    assert router.handle(text) == "Okay sir, I'll remind you at 5:00 PM."
    item = saved(tmp_path)[0]
    assert (item["due"], item["label"]) == ("2026-12-14T17:00:00", "call mom")



def test_due_items_are_removed_and_announced(calls, tmp_path):
    reminders.add_timer("timer for 1 minute", "sir", now=NOW)
    reminders.add_reminder("in 1 hour to stretch", "sir", now=NOW)
    assert reminders.take_due(now=NOW) == []                          # nothing due yet
    due = reminders.take_due(now=datetime(2026, 12, 14, 10, 5))       # 5 minutes later
    assert [reminders.due_message(d, "sir") for d in due] == ["Sir, your 1 minute timer is done."]
    assert len(saved(tmp_path)) == 1                                  # the reminder is still waiting
    due = reminders.take_due(now=datetime(2026, 12, 14, 11, 0))
    assert reminders.due_message(due[0], "sir") == "Reminder, sir: stretch."
    assert saved(tmp_path) == []


# ---------- weather ----------

class FakeResponse:
    def __init__(self, text="", data=None):
        self.text, self._data = text, data

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


def fake_internet(monkeypatch, city="Chennai", weather_text="Partly cloudy|+31°C|+35°C"):
    """Fake ipinfo.io (says `city`) and wttr.in. Returns the list of URLs asked for."""
    urls = []

    def fake_get(url, **kwargs):
        urls.append(url)
        if "ipinfo" in url:
            return FakeResponse(data={"city": city})
        return FakeResponse(weather_text)
    monkeypatch.setattr(news.requests, "get", fake_get)
    monkeypatch.setattr(weather.requests, "get", fake_get)
    return urls


def test_weather_uses_internet_city(calls, monkeypatch):
    urls = fake_internet(monkeypatch, city="Chennai")
    assert router.handle("What's the weather like today?") == (
        "It's partly cloudy and 31 degrees in Chennai, sir. It feels like 35.")
    assert urls[-1].startswith("https://wttr.in/Chennai")


def test_weather_for_named_city(calls, monkeypatch):
    fake_internet(monkeypatch, weather_text="Sunny|+28°C|+29°C")
    assert router.handle("What's the weather in Vellore?") == "It's sunny and 28 degrees in Vellore, sir."


def test_city_lookup_is_cached(calls, monkeypatch):
    urls = fake_internet(monkeypatch)
    router.handle("weather")
    router.handle("how's the weather")
    assert sum("ipinfo" in u for u in urls) == 1      # second time came from the 1-hour cache


# ---------- location: "I'm in <city>" lasts until midnight ----------

@pytest.mark.parametrize("text, city", [
    ("I'm in Vellore.", "Vellore"),
    ("I am in new delhi", "New Delhi"),
    ("Set my location to Chennai.", "Chennai"),
    ("Jarvis, change my city to Bangalore please", "Bangalore"),
    ("My location is Coimbatore", "Coimbatore"),
])
def test_set_location(text, city, calls, tmp_path):
    assert router.handle(text) == f"Got it, sir. You're in {city} until midnight."
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["location"] == {"city": city, "date": "2026-12-14"}


def test_spoken_city_used_for_weather_and_where_am_i(calls, monkeypatch):
    urls = fake_internet(monkeypatch, city="Chennai")
    router.handle("I'm in Vellore")
    assert router.handle("Where am I?") == "You're in Vellore, sir. You told me that today."
    assert router.handle("weather").startswith("It's partly cloudy and 31 degrees in Vellore")
    assert not any("ipinfo" in u for u in urls)        # never asked the internet


def test_spoken_city_expires_at_midnight(calls, monkeypatch):
    fake_internet(monkeypatch, city="Chennai")
    router.handle("I'm in Vellore")                     # said on the 14th
    monkeypatch.setattr(location, "_today", lambda: "2026-12-15")   # next day
    assert router.handle("Where am I?") == (
        "You're in Chennai, sir, going by your internet connection.")


@pytest.mark.parametrize("text", ["I'm in a meeting", "I am in the library", "I'm in trouble"])
def test_not_a_city(text, calls, tmp_path):
    assert router.handle(text) is None                   # goes to Claude, location unchanged
    assert not (tmp_path / "state.json").exists()


def test_state_file_keeps_other_settings(calls, tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"something_else": 1}))
    router.handle("I'm in Vellore")
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["something_else"] == 1 and state["location"]["city"] == "Vellore"


# ---------- errors never crash ----------

def test_skill_error_gives_short_sorry(calls, monkeypatch):
    def broken(*args):
        raise RuntimeError("pactl exploded")
    monkeypatch.setattr(os_helper, "change_volume", broken)
    assert router.handle("volume up") == "Sorry sir, that didn't work."


# ---------- confirm.py on its own ----------

@pytest.mark.parametrize("reply, action, ok", [
    ("Confirm shutdown.", "shutdown", True),
    ("I confirm, shut down", "shutdown", True),
    ("confirm reboot", "restart", True),
    ("Confirm sign out.", "logout", True),
    ("shutdown", "shutdown", False),
    ("confirmed shutdown", "shutdown", False),     # must be the word "confirm"
    ("confirm shutdown", "restart", False),        # wrong action
])
def test_is_confirmation(reply, action, ok):
    assert confirm.is_confirmation(reply, action) is ok


# ---------- music: YouTube by default ----------

@pytest.fixture
def youtube(calls, monkeypatch):
    """Fake YouTube: every search finds the same video. Returns the list of searches."""
    searched = []

    def fake_play(song, title):
        searched.append(song)
        return f"Playing {song} on YouTube, {title}."
    monkeypatch.setattr(web, "play_on_youtube", fake_play)
    return searched


@pytest.mark.parametrize("text, searched", [
    ("Play Believer.", "believer"),
    ("Play believer by imagine dragons", "believer by imagine dragons"),
    ("play me some arijit singh", "some arijit singh"),
    ("Play songs by Arijit Singh", "arijit singh songs"),
    ("Jarvis, play shape of you please", "shape of you"),
])
def test_play_song_uses_youtube(text, searched, youtube, calls):
    assert router.handle(text).startswith("Playing")
    assert youtube == [searched]
    assert calls == []                      # no media key pressed


@pytest.mark.parametrize("text", ["Play music", "play some music", "Play a song", "play something"])
def test_play_music_plays_default(text, youtube, monkeypatch):
    monkeypatch.setattr(router, "load_config", lambda: {"user_title": "sir"})
    from jarvis.skills import music
    monkeypatch.setattr(music, "load_config", lambda: {"default_music": "lofi hip hop mix"})
    router.handle(text)
    assert youtube == ["lofi hip hop mix"]


def test_play_on_youtube_still_works(youtube):
    router.handle("play believer on youtube")
    assert youtube == ["believer"]


def test_playlist_not_set(calls, monkeypatch):
    from jarvis.skills import music
    monkeypatch.setattr(music, "load_config", lambda: {"music_playlist_url": ""})
    reply = router.handle("Play my playlist.")
    assert "music_playlist_url" in reply
    assert calls == []


def test_playlist_opens_link(calls, monkeypatch):
    from jarvis.skills import music
    url = "https://www.youtube.com/playlist?list=PL123"
    monkeypatch.setattr(music, "load_config", lambda: {"music_playlist_url": url})
    monkeypatch.setattr(music.webbrowser, "open", lambda link: calls.append(("browser", link)))
    assert router.handle("play my playlist") == "Playing your playlist, sir."
    assert calls == [("browser", url)]


@pytest.mark.parametrize("text, action", [
    ("Next song", "next"),
    ("skip this song", "next"),
    ("Skip", "next"),
    ("play the next song", "next"),
    ("Previous song", "previous"),
    ("Pause", "pause"),
    ("pause the music", "pause"),
    ("stop the music", "pause"),
    ("stop this song", "pause"),
])
def test_media_keys(text, action, calls, youtube):
    router.handle(text)
    assert calls == [("media", action)]
    assert youtube == []


def test_hud_music_button_plays_music():
    from jarvis.config import DEFAULTS
    assert DEFAULTS["hud_buttons"]["Music"] == "play music"
