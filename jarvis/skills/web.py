"""
web.py - opening apps and websites, searching, and playing songs on YouTube.

Opening links uses Python's webbrowser module, which works the same on
Ubuntu and Windows (it opens your default browser), so nothing here is
OS-specific. Apps go through os_helper.open_app().
"""

import re
import webbrowser
from urllib.parse import quote_plus

import requests

from jarvis import os_helper
from jarvis.logger import get_logger

log = get_logger(__name__)

# Everything you might call each app -> the name os_helper.APPS uses.
APP_NAMES = {
    "vs code": "vscode", "vscode": "vscode", "visual studio code": "vscode", "code": "vscode",
    "terminal": "terminal", "the terminal": "terminal", "command prompt": "terminal",
    "file manager": "files", "files": "files", "file explorer": "files", "explorer": "files",
    "my files": "files",
    "browser": "browser", "the browser": "browser", "web browser": "browser",
    "chrome": "browser", "google chrome": "browser", "internet": "browser",
    "calculator": "calculator", "the calculator": "calculator", "calc": "calculator",
    "settings": "settings", "system settings": "settings", "the settings": "settings",
    "control panel": "settings",
}

# How to say each app's name back to you.
NICE_NAMES = {"vscode": "VS Code", "terminal": "the terminal", "files": "the file manager",
              "browser": "your browser", "calculator": "the calculator", "settings": "settings"}

# A normal browser "user agent", so YouTube sends the usual results page.
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"}


def open_app(name: str, title: str):
    """Returns a reply, or None if we don't know this app (so Claude can try)."""
    app = APP_NAMES.get(name.strip())
    if app is None:
        return None
    if os_helper.open_app(app):
        return f"Opening {NICE_NAMES[app]}, {title}."
    return f"Sorry {title}, I couldn't find {NICE_NAMES[app]} on this computer."


def open_site(site: str, title: str) -> str:
    webbrowser.open(f"https://{site}")
    return f"Opening {site}, {title}."


def search_google(query: str, title: str) -> str:
    webbrowser.open(f"https://www.google.com/search?q={quote_plus(query)}")
    return f"Here are the Google results for {query}, {title}."


def search_youtube(query: str, title: str) -> str:
    webbrowser.open(youtube_results_url(query))
    return f"Here are the YouTube results for {query}, {title}."


def youtube_results_url(query: str) -> str:
    return f"https://www.youtube.com/results?search_query={quote_plus(query)}"


def first_video_id(html: str):
    """Find the first video on a YouTube results page. Video ids are 11 characters."""
    match = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
    return match.group(1) if match else None


def play_on_youtube(song: str, title: str) -> str:
    """Open the first YouTube result for the song; fall back to the results page."""
    try:
        page = requests.get("https://www.youtube.com/results",
                            params={"search_query": song}, headers=HEADERS, timeout=8)
        video_id = first_video_id(page.text)
    except requests.RequestException:
        log.exception("YouTube search failed")
        video_id = None

    if video_id:
        webbrowser.open(f"https://www.youtube.com/watch?v={video_id}")
        return f"Playing {song} on YouTube, {title}."
    webbrowser.open(youtube_results_url(song))
    return f"I couldn't pick a video, so here are the results for {song}, {title}."
