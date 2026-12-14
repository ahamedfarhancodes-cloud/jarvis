"""
notes.py - "take a note ..." and "read my notes".

Notes go into notes_file from config.yaml (default ~/Jarvis/notes.md), one per line:
    - 2026-12-14 10:30 revise DSA linked lists
"""

from datetime import datetime
from pathlib import Path

from jarvis.config import load_config

HOW_MANY_TO_READ = 5


def _notes_file() -> Path:
    return load_config()["notes_file"]


def take_note(text: str, title: str) -> str:
    text = text.strip(" .,:")
    if not text:
        return f"What should the note say, {title}?"
    path = _notes_file()
    new_file = not path.exists()
    with open(path, "a", encoding="utf-8") as f:
        if new_file:
            f.write("# Jarvis notes\n\n")
        f.write(f"- {datetime.now():%Y-%m-%d %H:%M} {text}\n")
    return f"Noted, {title}."


def note_texts() -> list[str]:
    """Every note's text, oldest first, without the "- date time " part ([] if no notes).
    The HUD shows these as its to-do list."""
    path = _notes_file()
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    notes = [line for line in lines if line.startswith("- ")]
    # Each line is "- 2026-12-14 10:30 the note". Keep only "the note".
    return [line.split(" ", 3)[3] for line in notes if len(line.split(" ", 3)) == 4]


def read_notes(title: str) -> str:
    notes = note_texts()
    if not notes:
        return f"You don't have any notes yet, {title}."
    latest = notes[-HOW_MANY_TO_READ:]
    return f"Your last {len(latest)} notes: " + "; ".join(latest) + "."
