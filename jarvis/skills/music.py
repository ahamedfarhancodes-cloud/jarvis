"""
music.py - music plays on YouTube by default.

    "play believer"          -> the first YouTube result for "believer"
    "play songs by arijit"   -> the first YouTube result for "arijit songs"
    "play music"             -> default_music from config.yaml ("lofi hip hop mix")
    "play my playlist"       -> music_playlist_url from config.local.yaml

Pause, next and previous are the media keys (system.media), which also
control YouTube playing in Chrome.
"""

import webbrowser

from jarvis.config import load_config
from jarvis.skills import web


def play_song(song: str, title: str) -> str:
    """ "play <song or artist>": same as "play <song> on YouTube"."""
    return web.play_on_youtube(song.strip(), title)


def play_songs_by(artist: str, title: str) -> str:
    """ "play songs by arijit singh": search "arijit singh songs" so we get a mix, not one track."""
    return web.play_on_youtube(f"{artist.strip()} songs", title)


def play_default(title: str) -> str:
    """ "play music" with no song named: play default_music."""
    return web.play_on_youtube(load_config()["default_music"], title)


def play_playlist(title: str) -> str:
    """ "play my playlist": open music_playlist_url, if you've set one."""
    url = str(load_config()["music_playlist_url"]).strip()
    if not url:
        return (f"You haven't set a playlist yet, {title}. "
                "Put its link in config.local.yaml as music_playlist_url.")
    webbrowser.open(url)
    return f"Playing your playlist, {title}."
