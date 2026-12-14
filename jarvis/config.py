"""
config.py - loads config.yaml, fills in defaults, expands "~" and creates folders.

Two files, read in this order (later ones win, setting by setting):
    1. config.yaml        shared settings, kept in git
    2. config.local.yaml  YOUR settings (title, Whisper words, ...), not in git.
                          Optional: copy config.local.example.yaml to start one.

Usage:
    from jarvis.config import load_config
    cfg = load_config()
    print(cfg["user_title"])        # "sir"
    print(cfg["projects_dir"])      # a pathlib.Path, already created
"""

from pathlib import Path

import yaml

from jarvis.logger import get_logger

log = get_logger(__name__)

# config.yaml sits in the project root, one folder above this file's folder.
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
LOCAL_CONFIG_NAME = "config.local.yaml"   # looked for next to config.yaml

# Used when config.yaml is missing a key (or the file is missing entirely).
DEFAULTS = {
    "user_title": "sir",
    "wake_threshold": 0.5,
    "whisper_model": "base.en",
    "whisper_prompt": ("Jarvis, VS Code, YouTube, Ubuntu, Claude, HUD, to-do list, todo app, reminder, "
                       "play, song, playlist, lo-fi."),
    "voice": "en-GB-RyanNeural",
    "projects_dir": "~/JarvisProjects",
    "build_sandbox": True,
    "research_dir": "~/Jarvis/research",
    "notes_file": "~/Jarvis/notes.md",
    "location_override": "",
    "shortcuts_file": "shortcuts.yaml",   # a relative path means next to config.yaml
    "claude_path": "",          # full path to claude; "" = find it on the PATH
    "sleep_minutes": 30,        # "go to sleep" lasts this long (or until "wake up")
    "briefing_enabled": True,
    "briefing_words": 700,
    "tech_topics": ["artificial intelligence", "programming", "open source", "developer tools"],
    "default_music": "lofi hip hop mix",   # "play music" with no song named plays this on YouTube
    "music_playlist_url": "",              # "play my playlist" opens this link (set it in config.local.yaml)
    "hud_enabled": True,        # open the arc-reactor HUD window at start-up
    # Each HUD button runs the voice command written next to it.
    "hud_buttons": {
        "Apps": "list my shortcuts",
        "Docs": "open my last report",
        "Code": "open vs code",
        "News": "brief me",
        "Notes": "read my notes",
        "Music": "play music",
    },
}

# Which settings are folders (create them) and which are files (create their parent folder).
DIR_KEYS = ["projects_dir", "research_dir"]
FILE_KEYS = ["notes_file"]


def expand_path(text: str) -> Path:
    """Turn '~/Jarvis' into a full path on Ubuntu or Windows."""
    # expanduser() replaces "~" with the home folder on both systems.
    # resolve() makes it absolute and tidies things like "a/../b".
    return Path(text).expanduser().resolve()


def _read_yaml(path: Path, missing_is_ok: bool) -> dict:
    """Settings from one YAML file, or {} if it's missing or broken. Never raises."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            settings = yaml.safe_load(f) or {}   # empty file -> {}
    except FileNotFoundError:
        if not missing_is_ok:
            log.warning("config file %s not found, using defaults", path)
        return {}
    except Exception:
        # A typo in a config file shouldn't crash Jarvis: log it and skip the file.
        log.exception("could not read %s, ignoring it", path)
        return {}
    if not isinstance(settings, dict):
        log.error("%s should be 'name: value' lines; ignoring it", path)
        return {}
    return settings


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    """Read config.yaml, then config.local.yaml on top. Returns a dict. Never raises."""
    cfg = dict(DEFAULTS)  # start with a copy of the defaults
    cfg.update(_read_yaml(path, missing_is_ok=False))
    # Your own settings win over the shared ones. The local file is optional.
    local_path = path.with_name(LOCAL_CONFIG_NAME)
    local = _read_yaml(local_path, missing_is_ok=True)
    if local:
        log.info("personal settings from %s: %s", local_path, ", ".join(local))
    cfg.update(local)

    # Convert path settings from text to real Path objects and make sure they exist.
    for key in DIR_KEYS:
        cfg[key] = expand_path(cfg[key])
        cfg[key].mkdir(parents=True, exist_ok=True)

    for key in FILE_KEYS:
        cfg[key] = expand_path(cfg[key])
        cfg[key].parent.mkdir(parents=True, exist_ok=True)

    log.info("config loaded from %s", path)
    return cfg
