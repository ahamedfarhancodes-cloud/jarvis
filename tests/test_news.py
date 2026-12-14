"""
Tests for news.py. Run with:  pytest

No internet, no Claude and no microphone: requests, claude_bridge.run_claude,
speech and audio_in are replaced with fakes.
"""

import json
import time

import pytest

from jarvis import audio_in, claude_bridge, news, router, speech
from jarvis.claude_bridge import ClaudeFailed


class FakeResponse:
    def __init__(self, data=None, content=b""):
        self._data, self.content = data, content

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


@pytest.fixture
def no_override(monkeypatch, tmp_path):
    """No location_override, and the location cache in a temp folder."""
    monkeypatch.setattr(news, "location_override", lambda: "")
    monkeypatch.setattr(news, "LOCATION_CACHE", tmp_path / "location.json")


# ---------- location ----------

def test_override_wins(monkeypatch):
    monkeypatch.setattr(news, "location_override", lambda: "Chennai, Tamil Nadu, India")
    monkeypatch.setattr(news.requests, "get", lambda *a, **k: pytest.fail("no lookup with an override"))
    assert news.get_location() == {"city": "Chennai", "region": "Tamil Nadu", "country": "India"}


def test_override_city_only(monkeypatch):
    monkeypatch.setattr(news, "location_override", lambda: "Vellore")
    assert news.get_location() == {"city": "Vellore", "region": "", "country": ""}


def test_ipinfo_then_cached(no_override, monkeypatch):
    urls = []

    def fake_get(url, **kwargs):
        urls.append(url)
        return FakeResponse({"city": "Chennai", "region": "Tamil Nadu", "country": "IN"})
    monkeypatch.setattr(news.requests, "get", fake_get)

    assert news.get_location() == {"city": "Chennai", "region": "Tamil Nadu", "country": "IN"}
    assert news.get_location()["city"] == "Chennai"
    assert len(urls) == 1                     # the second answer came from the cache


def test_falls_back_to_ip_api(no_override, monkeypatch):
    def fake_get(url, **kwargs):
        if "ipinfo" in url:
            raise ConnectionError("blocked")
        return FakeResponse({"city": "Vellore", "regionName": "Tamil Nadu", "country": "India"})
    monkeypatch.setattr(news.requests, "get", fake_get)
    assert news.get_location() == {"city": "Vellore", "region": "Tamil Nadu", "country": "India"}


def test_old_cache_is_looked_up_again(no_override, monkeypatch):
    # An hour-old cache, and one in the old format (city only), are both ignored.
    for cached in [{"city": "Old", "region": "", "country": "", "saved_at": time.time() - 4000},
                   {"city": "Old", "saved_at": time.time()}]:
        news.LOCATION_CACHE.write_text(json.dumps(cached))
        monkeypatch.setattr(news.requests, "get",
                            lambda url, **k: FakeResponse({"city": "New", "region": "", "country": ""}))
        assert news.get_location()["city"] == "New"


# ---------- headlines ----------

def test_split_title():
    assert news.split_title("Rain lashes Chennai - The Hindu", "The Hindu") == ("Rain lashes Chennai", "The Hindu")
    assert news.split_title("Rain lashes Chennai - The Hindu", "") == ("Rain lashes Chennai", "The Hindu")
    assert news.split_title("No source here", "") == ("No source here", "")


def test_tech_query():
    assert (news.tech_search_query(["artificial intelligence", "programming"])
            == '"artificial intelligence" OR programming when:1d')


def test_feed_urls_use_india_edition():
    assert news.search_feed_url("Chennai when:1d") == (
        "https://news.google.com/rss/search?q=Chennai%20when%3A1d&hl=en-IN&gl=IN&ceid=IN:en")
    assert news.topic_feed_url("WORLD").endswith("/topic/WORLD?hl=en-IN&gl=IN&ceid=IN:en")


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Metro line opens - The Hindu</title><source url="https://thehindu.com">The Hindu</source></item>
<item><title>Exams postponed - NDTV</title><source url="https://ndtv.com">NDTV</source></item>
</channel></rss>"""


def test_read_feed(monkeypatch):
    monkeypatch.setattr(news.requests, "get", lambda url, **k: FakeResponse(content=RSS))
    assert news.read_feed("https://example") == [
        {"title": "Metro line opens", "source": "The Hindu"},
        {"title": "Exams postponed", "source": "NDTV"},
    ]


def test_read_feed_error_gives_empty_list(monkeypatch):
    def broken(url, **k):
        raise ConnectionError("offline")
    monkeypatch.setattr(news.requests, "get", broken)
    assert news.read_feed("https://example") == []


def headline(title, source="NDTV"):
    return {"title": title, "source": source}


def test_pick_drops_duplicates_across_sections_and_caps():
    raw = {
        "local": [headline("Rain in Chennai"), headline("Rain in Chennai!", "The Hindu")],
        "india": [headline("RAIN IN CHENNAI")] + [headline(f"Story {i}") for i in range(12)],
        "world": [],
    }
    picked = news.pick_headlines(raw)
    assert picked["local"] == [headline("Rain in Chennai")]
    assert len(picked["india"]) == news.MAX_PER_SECTION
    assert picked["india"][0] == headline("Story 0")       # the duplicate was dropped
    assert picked["world"] == [] and picked["tech"] == []


def test_interleave():
    assert news._interleave([1, 2, 3], ["a"]) == [1, "a", 2, 3]


# ---------- the script ----------

HEADLINES = {
    "local": [headline("Metro line opens", "The Hindu")],
    "india": [headline("Budget passed"), headline("Monsoon ends", ""), headline("A"), headline("B")],
    "world": [],
    "tech": [headline("New Python release", "The Verge")],
}


def test_split_script_by_markers():
    script = "[LOCAL]\nHere in **Chennai**, the metro opened.\n[INDIA]\nThe budget passed.\n[TECH]\nPython news."
    assert news.split_script(script) == [
        ("local", "Here in Chennai, the metro opened."),
        ("india", "The budget passed."),
        ("tech", "Python news."),
    ]


def test_split_script_without_markers():
    assert news.split_script("Just one block.") == [("all", "Just one block.")]
    assert news.split_script("   ") == []


def test_fallback_reads_top_three():
    parts = news.fallback_briefing(HEADLINES, "Chennai", "sir")
    assert [key for key, _ in parts] == ["local", "india", "tech"]     # empty world skipped
    assert parts[0][1] == "Here are the top headlines, sir. First, Chennai. From The Hindu: Metro line opens."
    assert parts[1][1] == "From around India. From NDTV: Budget passed. Monsoon ends. From NDTV: A."


def test_script_from_claude(monkeypatch):
    seen = {}

    def fake_run(args, prompt, cwd, timeout, **kwargs):
        seen["args"], seen["prompt"] = args, prompt
        return {"result": "[LOCAL] Local bit. [INDIA] India bit."}
    monkeypatch.setattr(claude_bridge, "run_claude", fake_run)

    parts = news.write_script(HEADLINES, "Chennai", "sir")
    assert parts == [("local", "Local bit."), ("india", "India bit.")]
    assert seen["args"] == ["--tools", ""]                 # no tools at all
    assert "Metro line opens (The Hindu)" in seen["prompt"]
    assert "ONLY what the headlines say" in seen["prompt"]


def test_usage_limit_falls_back_to_headlines(monkeypatch):
    def limit_hit(*args, **kwargs):
        raise ClaudeFailed("usage limit reached", got_json=True)
    monkeypatch.setattr(claude_bridge, "run_claude", limit_hit)
    parts = news.write_script(HEADLINES, "Chennai", "sir")
    assert parts == news.fallback_briefing(HEADLINES, "Chennai", "sir")


# ---------- reading it out ----------

@pytest.mark.parametrize("heard, action", [
    ("Skip.", "skip"), ("Next section", "skip"), ("Stop!", "stop"), ("Never mind.", "stop"),
    ("", ""), ("What time is it?", "other"),
])
def test_interruption_action(heard, action):
    assert news.interruption_action(heard) == action


@pytest.fixture
def fake_voice(monkeypatch):
    """
    speech.speak records what was said. Saying a text listed in `interrupt_on`
    acts as if "hey jarvis" was heard during it; record_command then returns
    the next reply from `replies`.
    """
    said, interrupt_on, replies = [], set(), []

    def fake_speak(text):
        said.append(text)
        if text in interrupt_on:
            audio_in.wake_event.set()
    monkeypatch.setattr(speech, "speak", fake_speak)
    monkeypatch.setattr(audio_in, "record_command", lambda chime=False: replies.pop(0))
    audio_in.wake_event.clear()
    yield said, interrupt_on, replies
    audio_in.wake_event.clear()


PARTS = [("local", "Local."), ("india", "India."), ("world", "World."), ("tech", "Tech.")]


def test_reads_every_section(fake_voice):
    said, _, _ = fake_voice
    news.read_briefing(PARTS, "sir")
    assert said == ["Local.", "India.", "World.", "Tech."]


def test_skip_goes_to_next_section(fake_voice):
    said, interrupt_on, replies = fake_voice
    interrupt_on.add("India.")
    replies.append("Skip.")
    news.read_briefing(PARTS, "sir")
    assert said == ["Local.", "India.", "World.", "Tech."]
    assert replies == []                          # we did listen once


def test_stop_ends_briefing(fake_voice):
    said, interrupt_on, replies = fake_voice
    interrupt_on.add("Local.")
    replies.append("stop")
    news.read_briefing(PARTS, "sir")
    assert said == ["Local.", "Okay."]


def test_other_command_runs_and_ends_briefing(fake_voice):
    said, interrupt_on, replies = fake_voice
    interrupt_on.add("Local.")
    replies.append("What time is it?")
    handled = []
    news.read_briefing(PARTS, "sir", on_other_command=handled.append)
    assert handled == ["What time is it?"]
    assert said == ["Local."]


def test_brief_with_no_news(fake_voice, monkeypatch):
    said, _, _ = fake_voice
    monkeypatch.setattr(news, "prepare_briefing", lambda title: [])
    news.brief("sir")
    assert said == ["Getting the news, sir.", "Sorry sir, I couldn't get the news right now."]


# ---------- "brief me" ----------

@pytest.mark.parametrize("text", ["Brief me.", "What's the news?", "Jarvis, what is the news today?",
                                  "Give me the news briefing please", "Read me the news.", "News."])
def test_briefing_phrases(text):
    assert router.is_briefing(text)


@pytest.mark.parametrize("text", ["What's the news on SpaceX?", "Skip", "What time is it?"])
def test_not_briefing(text):
    assert not router.is_briefing(text)
