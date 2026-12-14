"""
shortcuts.py - your own named links, files, folders and apps, from shortcuts.yaml.

    "open dsa notes"            -> open_shortcut()      (checked before built-in apps)
    "list my shortcuts"         -> list_shortcuts()
    "read basic engineering notes" -> read_shortcut()   (.txt, .md and .pdf files)
    "continue reading"          -> continue_reading()

shortcuts.yaml sits next to config.yaml and is NOT in git (your links and paths
are personal). If it's missing, it's made from shortcuts.example.yaml.
Each entry:

    - name: dsa notes
      aliases: [data structures notes, dsa]    # other ways you might say it
      type: url                                # url, file, folder or app
      target: https://claude.ai/...            # or target_linux + target_windows

The file is read again whenever it changes (its "modified" time is checked on
every use), so edits work without restarting Jarvis. If an edit breaks the
YAML, the last good version is kept and the problem goes to the log.

Names are matched loosely with difflib (cutoff 0.75), so "dsa note" finds
"dsa notes". If two shortcuts match, Jarvis asks "Did you mean X or Y?" and
listens once for the answer.

Reading aloud: about 2 minutes (READ_WORDS words) at a time. Saying "hey jarvis"
stops it mid-sentence; "continue reading" carries on from the sentence that was
cut off. Where you are is saved in state.json, so it even survives a restart.
"""

import difflib
import re
import shutil
import webbrowser
from pathlib import Path

import yaml

from jarvis import os_helper
from jarvis.config import load_config
from jarvis.logger import get_logger
from jarvis.state import read_state, write_state

log = get_logger(__name__)

PROJECT_DIR = Path(__file__).resolve().parent.parent.parent    # the folder with config.yaml
EXAMPLE_FILE = PROJECT_DIR / "shortcuts.example.yaml"
TYPES = {"url", "file", "folder", "app"}
MATCH_CUTOFF = 0.75
READABLE = {".txt", ".md", ".pdf"}
READ_WORDS = 300          # about 2 minutes of speech (the voice says ~150 words a minute)
PLACEHOLDER = "TODO"      # targets starting with this haven't been filled in yet

# The last good copy of the file: {"mtime": ..., "path": ..., "shortcuts": [...]}.
_cache = {"mtime": None, "path": None, "shortcuts": []}


# ---------- loading shortcuts.yaml ----------

def shortcuts_file() -> Path:
    """config shortcuts_file; a relative path means "next to config.yaml"."""
    path = Path(str(load_config()["shortcuts_file"])).expanduser()
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path


def _make_from_example(path: Path) -> None:
    if not path.exists() and EXAMPLE_FILE.exists():
        shutil.copyfile(EXAMPLE_FILE, path)
        log.info("created %s from %s; fill in your own targets", path, EXAMPLE_FILE.name)


def _check_entry(entry) -> str:
    """'' if the entry is usable, otherwise what's wrong with it (for the log)."""
    if not isinstance(entry, dict) or not str(entry.get("name") or "").strip():
        return "every shortcut needs a name"
    if entry.get("type") not in TYPES:
        return f"type must be one of {sorted(TYPES)}"
    if not any(entry.get(key) for key in ("target", "target_linux", "target_windows")):
        return "it needs a target (or target_linux / target_windows)"
    return ""


def _read_file(path: Path) -> list[dict]:
    """Parse shortcuts.yaml. Raises on broken YAML; skips (and logs) broken entries."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = data.get("shortcuts") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("shortcuts.yaml needs a 'shortcuts:' list")
    good = []
    for entry in entries:
        problem = _check_entry(entry)
        if problem:
            log.warning("skipping shortcut %r: %s", entry, problem)
            continue
        aliases = entry.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]      # "aliases: dsa" works as well as "aliases: [dsa]"
        good.append({**entry, "name": str(entry["name"]).strip(),
                     "aliases": [str(a).strip() for a in aliases if str(a).strip()]})
    return good


def load_shortcuts() -> list[dict]:
    """All shortcuts, read again only if the file changed since last time. Never raises."""
    path = shortcuts_file()
    try:
        _make_from_example(path)
        mtime = path.stat().st_mtime
    except OSError:
        return []          # no file and no example: no shortcuts
    if mtime == _cache["mtime"] and path == _cache["path"]:
        return _cache["shortcuts"]
    try:
        shortcuts = _read_file(path)
    except Exception:
        log.exception("could not read %s; keeping the last good version", path)
        # Remember this mtime anyway, so we don't log the same error on every command.
        _cache.update(mtime=mtime, path=path)
        return _cache["shortcuts"]
    _cache.update(mtime=mtime, path=path, shortcuts=shortcuts)
    log.info("loaded %d shortcuts from %s", len(shortcuts), path)
    return shortcuts


# ---------- finding a shortcut by name ----------

def _simplify(text: str) -> str:
    """'The DSA-Notes!' -> 'dsa notes'."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    if words and words[0] in ("the", "my"):
        words = words[1:]
    return " ".join(words)


def find_matches(said: str) -> list[dict]:
    """
    Shortcuts whose name or an alias is close to what you said, best first.
    An exact name or alias wins on its own.
    """
    said = _simplify(said)
    by_key = {}                    # every name and alias -> its shortcut
    for shortcut in load_shortcuts():
        for key in [shortcut["name"], *shortcut["aliases"]]:
            by_key.setdefault(_simplify(key), shortcut)
    if said in by_key:
        return [by_key[said]]
    matches = []
    for key in difflib.get_close_matches(said, list(by_key), n=10, cutoff=MATCH_CUTOFF):
        if by_key[key] not in matches:     # a name and its alias both matching = one shortcut
            matches.append(by_key[key])
    return matches


def _ask(question: str) -> str:
    """Say the question and listen once (like confirm.py)."""
    from jarvis import audio_in, speech     # imported here so tests don't need speakers
    speech.speak(question)
    return audio_in.record_command(chime=True)


ask_fn = _ask   # tests replace this with a fake


def _answer_score(answer: str, key: str) -> float:
    """
    How well an answer fits a name, 0.0 to 1.0. Saying part of the name counts
    fully ("dsa" for "dsa notes"); otherwise, how alike the two sound to difflib.
    """
    answer_words = answer.split()
    if answer_words and all(word in key.split() for word in answer_words):
        return 1.0
    return difflib.SequenceMatcher(None, answer, key).ratio()


def _pick(said: str, title: str):
    """
    Returns (shortcut, None) when it's clear which one you mean,
    (None, reply) when there's something to say instead,
    or (None, None) when it isn't a shortcut at all.
    """
    matches = find_matches(said)
    if not matches:
        return None, None
    if len(matches) == 1:
        return matches[0], None

    first, second = matches[0], matches[1]
    answer = _simplify(ask_fn(f"Did you mean {first['name']} or {second['name']}, {title}?"))
    if not answer:
        return None, "Okay."
    if answer in ("the first one", "first one", "first", "the first"):
        return first, None
    if answer in ("the second one", "second one", "second", "the second"):
        return second, None
    # Whichever of the two the answer sounds most like.
    best, best_score = None, 0.0
    for shortcut in (first, second):
        for key in [shortcut["name"], *shortcut["aliases"]]:
            score = _answer_score(answer, _simplify(key))
            if score > best_score:
                best, best_score = shortcut, score
    if best_score < 0.6:
        return None, f"Sorry {title}, I didn't catch which one."
    return best, None


def _target(shortcut: dict) -> str:
    """The target for this system: target_linux / target_windows if given, else target."""
    for_os = os_helper.for_this_os(linux=shortcut.get("target_linux"),
                                   windows=shortcut.get("target_windows"))
    return str(for_os or shortcut.get("target") or "").strip()


def _not_set_up(shortcut: dict, title: str) -> str:
    return (f"The {shortcut['name']} shortcut isn't set up yet, {title}. "
            f"Add its target in shortcuts.yaml.")


# ---------- the commands ----------

def open_shortcut(said: str, title: str):
    """ "open <name>". Returns a reply, or None if it isn't a shortcut (try the apps next)."""
    shortcut, reply = _pick(said, title)
    if shortcut is None:
        return reply
    target = _target(shortcut)
    name = shortcut["name"]
    if not target or target.startswith(PLACEHOLDER):
        return _not_set_up(shortcut, title)

    kind = shortcut["type"]
    if kind == "url":
        webbrowser.open(target)
        return f"Opening {name}, {title}."
    if kind == "app":
        if os_helper.run_program(target):
            return f"Opening {name}, {title}."
        return f"Sorry {title}, I couldn't start {name}. Check its target in shortcuts.yaml."

    path = Path(target).expanduser()       # file or folder
    if not path.exists():
        return f"Sorry {title}, I can't find the {kind} for {name}. Check shortcuts.yaml."
    if os_helper.open_file(path):
        return f"Opening {name}, {title}."
    return f"Sorry {title}, I couldn't open {name}."


def list_shortcuts(title: str) -> str:
    names = [shortcut["name"] for shortcut in load_shortcuts()]
    if not names:
        return f"You have no shortcuts yet, {title}. Add them in shortcuts.yaml."
    if len(names) == 1:
        return f"You have one shortcut, {title}: {names[0]}."
    return f"Your shortcuts are {', '.join(names[:-1])} and {names[-1]}, {title}."


# ---------- reading files aloud ----------

def _text_lines_to_sentences(text: str) -> str:
    """
    .txt and .md: each line is its own thought (headings, bullet points), so end
    each with a full stop if it has none. That gives the voice a pause there.
    """
    from jarvis.claude_bridge import clean_for_speech   # removes # * ` and links
    sentences = []
    for line in text.splitlines():
        line = clean_for_speech(line)
        if not re.search(r"[A-Za-z0-9]", line):
            continue
        if line[-1] not in ".!?:;":
            line += "."
        sentences.append(line)
    return " ".join(sentences)


def _pdf_text(path: Path) -> str:
    """
    All the text in a PDF. PDF lines break in the middle of sentences,
    so lines are joined back together (and "exam-\\nple" becomes "example").
    """
    from pypdf import PdfReader      # imported here: only needed for PDFs
    pages = [page.extract_text() or "" for page in PdfReader(str(path)).pages]
    text = "\n".join(pages)
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)        # undo hyphenation
    return re.sub(r"\s+", " ", text).strip()


def document_sentences(path: Path) -> list[str]:
    """The file's text as a list of sentences, the same way speech.speak() splits them."""
    from jarvis.speech import split_sentences
    if path.suffix.lower() == ".pdf":
        text = _pdf_text(path)
    else:
        text = _text_lines_to_sentences(path.read_text(encoding="utf-8", errors="replace"))
    return split_sentences(text)


def next_chunk(sentences: list[str], start: int, words: int = READ_WORDS) -> list[str]:
    """Sentences from `start` adding up to about `words` words (always at least one)."""
    chunk, count = [], 0
    for sentence in sentences[start:]:
        if chunk and count + len(sentence.split()) > words:
            break
        chunk.append(sentence)
        count += len(sentence.split())
    return chunk


def _readable_path(shortcut: dict, title: str):
    """(path, None) if this shortcut is a file we can read aloud, else (None, reply)."""
    target = _target(shortcut)
    if not target or target.startswith(PLACEHOLDER):
        return None, _not_set_up(shortcut, title)
    if shortcut["type"] != "file":
        return None, f"I can only read files, {title}, and {shortcut['name']} is a {shortcut['type']}."
    path = Path(target).expanduser()
    if path.suffix.lower() not in READABLE:
        return None, f"Sorry {title}, I can only read text, markdown and PDF files."
    if not path.exists():
        return None, f"Sorry {title}, I can't find the file for {shortcut['name']}. Check shortcuts.yaml."
    return path, None


def _read_from(shortcut: dict, path: Path, start: int, title: str) -> str:
    """Read about 2 minutes from sentence `start`, save where we got to, return what to say next."""
    from jarvis import speech        # imported here so tests don't need speakers
    sentences = document_sentences(path)
    if start >= len(sentences):
        _forget_position()
        return f"That's the end of {shortcut['name']}, {title}."

    chunk = next_chunk(sentences, start)
    played = speech.speak(" ".join(chunk))
    position = start + played
    _save_position(shortcut["name"], position)

    if played < len(chunk):
        # Cut off by "hey jarvis": say nothing, the main loop listens for the command.
        return ""
    if position >= len(sentences):
        _forget_position()
        return f"That's the end of {shortcut['name']}, {title}."
    return f"Say continue reading for more, {title}."


def _save_position(name: str, position: int) -> None:
    state = read_state()
    state["reading"] = {"shortcut": name, "position": position}
    write_state(state)


def _forget_position() -> None:
    state = read_state()
    state.pop("reading", None)
    write_state(state)


def read_shortcut(said: str, title: str):
    """ "read <name>": from the start. Returns a reply, or None if it isn't a shortcut."""
    shortcut, reply = _pick(said, title)
    if shortcut is None:
        return reply
    path, problem = _readable_path(shortcut, title)
    if problem:
        return problem
    return _read_from(shortcut, path, 0, title)


def continue_reading(title: str) -> str:
    """ "continue reading": carry on where the last reading stopped."""
    saved = read_state().get("reading")
    if not saved:
        return f"I'm not reading anything right now, {title}."
    matches = [s for s in load_shortcuts() if s["name"] == saved["shortcut"]]
    if not matches:
        _forget_position()
        return f"I can't find the {saved['shortcut']} shortcut any more, {title}."
    path, problem = _readable_path(matches[0], title)
    if problem:
        return problem
    return _read_from(matches[0], path, saved["position"], title)
