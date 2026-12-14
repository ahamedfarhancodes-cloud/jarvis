"""
config.py - loads config.yaml, fills in defaults, expands "~" and creates folders.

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

# Used when config.yaml is missing a key (or the file is missing entirely).
DEFAULTS = {
    "user_title": "sir",
    "wake_threshold": 0.5,
    "whisper_model": "base.en",
    "whisper_prompt": "Farhan, Jarvis, VIT, DSA, VS Code, YouTube, Ubuntu, Claude, to-do list, todo app.",
    "voice": "en-GB-RyanNeural",
    "projects_dir": "~/JarvisProjects",
    "build_sandbox": True,
    "research_dir": "~/Jarvis/research",
    "notes_file": "~/Jarvis/notes.md",
}

# Which settings are folders (create them) and which are files (create their parent folder).
DIR_KEYS = ["projects_dir", "research_dir"]
FILE_KEYS = ["notes_file"]


def expand_path(text: str) -> Path:
    """Turn '~/Jarvis' into a full path on Ubuntu or Windows."""
    # expanduser() replaces "~" with the home folder on both systems.
    # resolve() makes it absolute and tidies things like "a/../b".
    return Path(text).expanduser().resolve()


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    """Read config.yaml and return a dict of settings. Never raises."""
    cfg = dict(DEFAULTS)  # start with a copy of the defaults

    try:
        with open(path, "r", encoding="utf-8") as f:
            from_file = yaml.safe_load(f) or {}  # empty file -> {}
        cfg.update(from_file)
    except FileNotFoundError:
        log.warning("config file %s not found, using defaults", path)
    except Exception:
        # A typo in config.yaml shouldn't crash Jarvis: log it and use defaults.
        log.exception("could not read %s, using defaults", path)

    # Convert path settings from text to real Path objects and make sure they exist.
    for key in DIR_KEYS:
        cfg[key] = expand_path(cfg[key])
        cfg[key].mkdir(parents=True, exist_ok=True)

    for key in FILE_KEYS:
        cfg[key] = expand_path(cfg[key])
        cfg[key].parent.mkdir(parents=True, exist_ok=True)

    log.info("config loaded from %s", path)
    return cfg
