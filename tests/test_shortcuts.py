"""
Tests for shortcuts.py ("open dsa notes", "list my shortcuts", "read ...").
Run with:  pytest

conftest.py gives every test its own shortcuts.yaml. Nothing is really opened:
the browser, os_helper and speech are replaced with fakes.
"""

import os
from pathlib import Path

import pytest
import yaml

from jarvis import os_helper, router, speech
from jarvis.skills import shortcuts

EXAMPLE = Path(__file__).resolve().parent.parent / "shortcuts.example.yaml"


@pytest.fixture
def opened(monkeypatch):
    """Records what would have been opened: ("url", ...), ("path", ...), ("app", ...)."""
    calls = []
    monkeypatch.setattr(shortcuts.webbrowser, "open", lambda url: calls.append(("url", url)))
    monkeypatch.setattr(os_helper, "open_file", lambda path: calls.append(("path", path)) or True)
    monkeypatch.setattr(os_helper, "run_program", lambda cmd: calls.append(("app", cmd)) or True)
    monkeypatch.setattr(os_helper, "open_app", lambda app: calls.append(("builtin", app)) or True)
    return calls


def write_shortcuts(entries):
    """Save entries as the test's shortcuts.yaml, with a new modified time so it's re-read."""
    path = shortcuts.shortcuts_file()
    path.write_text(yaml.safe_dump({"shortcuts": entries}))
    # Two saves in the same instant could share a modified time: move it on by hand.
    stamp = path.stat().st_mtime + 1 + len(entries)
    os.utime(path, (stamp, stamp))


@pytest.fixture
def mine(tmp_path):
    notes_pdf = tmp_path / "beee.pdf"
    notes_pdf.write_bytes(b"%PDF-1.4")
    project = tmp_path / "mdp"
    project.mkdir()
    write_shortcuts([
        {"name": "dsa notes", "aliases": ["data structures notes", "dsa"], "type": "url",
         "target": "https://claude.ai/public/artifacts/abc"},
        {"name": "basic engineering notes", "aliases": ["engineering notes"], "type": "file",
         "target_linux": str(notes_pdf), "target_windows": "C:/nowhere/beee.pdf"},
        {"name": "mdp project", "type": "folder", "target": str(project)},
        {"name": "vit portal", "aliases": "vtop", "type": "url", "target": "https://example.edu"},
        {"name": "music", "type": "app", "target": "spotify"},
    ])
    return {"pdf": notes_pdf, "project": project}


@pytest.fixture
def on_linux(monkeypatch):
    monkeypatch.setattr(os_helper, "is_windows", lambda: False)


# ---------- the example file ----------

def test_example_file_has_the_four_placeholders(monkeypatch):
    monkeypatch.setattr(shortcuts, "shortcuts_file", lambda: EXAMPLE)
    assert [s["name"] for s in shortcuts.load_shortcuts()] == [
        "dsa notes", "basic engineering notes", "mdp project", "vit portal"]


def test_placeholder_says_not_set_up(monkeypatch, opened):
    monkeypatch.setattr(shortcuts, "shortcuts_file", lambda: EXAMPLE)
    assert router.handle("Open DSA notes.") == (
        "The dsa notes shortcut isn't set up yet, sir. Add its target in shortcuts.yaml.")
    assert opened == []


def test_missing_file_is_made_from_example(tmp_path, monkeypatch):
    path = tmp_path / "new" / "shortcuts.yaml"
    path.parent.mkdir()
    monkeypatch.setattr(shortcuts, "shortcuts_file", lambda: path)
    assert len(shortcuts.load_shortcuts()) == 4
    assert path.read_text() == EXAMPLE.read_text()


# ---------- open ----------

@pytest.mark.parametrize("said", ["Open DSA notes.", "open my dsa notes", "Open DSA note",
                                  "open data structures notes", "open dsa"])
def test_open_url_by_name_alias_or_close_match(said, mine, opened):
    assert router.handle(said) == "Opening dsa notes, sir."
    assert opened == [("url", "https://claude.ai/public/artifacts/abc")]


def test_open_file_uses_linux_target(mine, opened, on_linux):
    assert router.handle("Open engineering notes") == "Opening basic engineering notes, sir."
    assert opened == [("path", mine["pdf"])]


def test_windows_target_is_used_on_windows(mine, opened, monkeypatch):
    monkeypatch.setattr(os_helper, "is_windows", lambda: True)
    assert router.handle("Open basic engineering notes") == (
        "Sorry sir, I can't find the file for basic engineering notes. Check shortcuts.yaml.")


def test_open_folder_and_app(mine, opened):
    assert router.handle("Open the MDP project.") == "Opening mdp project, sir."
    assert router.handle("Open music") == "Opening music, sir."
    assert opened == [("path", mine["project"]), ("app", "spotify")]


def test_shortcuts_come_before_apps(opened):
    write_shortcuts([{"name": "code", "type": "url", "target": "https://my.code"}])
    assert router.handle("Open code") == "Opening code, sir."
    assert opened == [("url", "https://my.code")]


def test_not_a_shortcut_falls_through_to_apps(mine, opened):
    assert router.handle("Open VS Code") == "Opening VS Code, sir."
    assert opened == [("builtin", "vscode")]


# ---------- two close matches: "Did you mean X or Y?" ----------

@pytest.fixture
def two_notes(opened):
    write_shortcuts([
        {"name": "dsa notes", "type": "url", "target": "https://a"},
        {"name": "dbms notes", "type": "url", "target": "https://b"},
    ])


URLS = {"dsa notes": "https://a", "dbms notes": "https://b"}


@pytest.mark.parametrize("answer", ["DBMS notes.", "dsa", "The first one.", "second"])
def test_ambiguous_asks_which(two_notes, opened, monkeypatch, answer):
    asked = []
    monkeypatch.setattr(shortcuts, "ask_fn", lambda q: asked.append(q) or answer)
    router.handle("Open dbs notes")
    # Both names are offered; which comes first is difflib's choice (the closer one).
    first, second = asked[0].removeprefix("Did you mean ").removesuffix(", sir?").split(" or ")
    assert {first, second} == set(URLS)
    expected = {"DBMS notes.": "dbms notes", "dsa": "dsa notes",
                "The first one.": first, "second": second}[answer]
    assert opened == [("url", URLS[expected])]


def test_ambiguous_no_answer(two_notes, opened, monkeypatch):
    monkeypatch.setattr(shortcuts, "ask_fn", lambda q: "")
    assert router.handle("Open dbs notes") == "Okay."
    assert opened == []


def test_exact_name_never_asks(two_notes, opened, monkeypatch):
    monkeypatch.setattr(shortcuts, "ask_fn", lambda q: pytest.fail("should not ask"))
    assert router.handle("Open dsa notes") == "Opening dsa notes, sir."


# ---------- list ----------

def test_list_shortcuts(mine):
    assert router.handle("List my shortcuts.") == (
        "Your shortcuts are dsa notes, basic engineering notes, mdp project, vit portal and music, sir.")


def test_list_when_empty():
    assert router.handle("What are my shortcuts?") == (
        "You have no shortcuts yet, sir. Add them in shortcuts.yaml.")


# ---------- reloading when the file changes ----------

def test_edits_are_picked_up_without_restart(opened):
    write_shortcuts([{"name": "old", "type": "url", "target": "https://old"}])
    assert router.handle("open old") == "Opening old, sir."
    write_shortcuts([{"name": "new", "type": "url", "target": "https://new"}, {"name": "x", "type": "url", "target": "y"}])
    assert router.handle("list my shortcuts") == "Your shortcuts are new and x, sir."


def test_broken_yaml_keeps_last_good_version(opened):
    write_shortcuts([{"name": "good", "type": "url", "target": "https://good"}])
    assert shortcuts.load_shortcuts()[0]["name"] == "good"
    path = shortcuts.shortcuts_file()
    path.write_text("shortcuts: [this is: not: valid")
    os.utime(path, (path.stat().st_mtime + 50,) * 2)
    assert [s["name"] for s in shortcuts.load_shortcuts()] == ["good"]


def test_bad_entries_are_skipped():
    write_shortcuts([
        {"name": "ok", "type": "url", "target": "https://ok"},
        {"name": "no type", "target": "x"},
        {"type": "url", "target": "no name"},
        {"name": "no target", "type": "file"},
        {"name": "wrong type", "type": "website", "target": "x"},
    ])
    assert [s["name"] for s in shortcuts.load_shortcuts()] == ["ok"]


# ---------- reading aloud ----------

def make_pdf(path: Path, lines: list[str]) -> None:
    """Write a tiny real PDF with one line of text per entry (no extra libraries needed)."""
    text_ops = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({line}) '" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(text_ops)} >>\nstream\n{text_ops}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


@pytest.fixture
def voice(monkeypatch):
    """Fake speech: records the text and plays every sentence (unless told to stop early)."""
    said = []
    stop_after = {"sentences": None}

    def fake_speak(text):
        said.append(text)
        count = len(speech.split_sentences(text))
        if stop_after["sentences"] is not None:
            count, stop_after["sentences"] = min(count, stop_after["sentences"]), None
        return count
    monkeypatch.setattr(speech, "speak", fake_speak)
    return said, stop_after


def test_pdf_text_joins_broken_lines(tmp_path):
    pdf = tmp_path / "notes.pdf"
    # (No apostrophes: this hand-made PDF's font turns ' into a curly quote.)
    make_pdf(pdf, ["Ohm law links voltage and cur-", "rent. Power is voltage times", "current."])
    assert shortcuts.document_sentences(pdf) == [
        "Ohm law links voltage and current.", "Power is voltage times current."]


def test_markdown_lines_become_sentences(tmp_path):
    md = tmp_path / "trees.md"
    md.write_text("# Trees\n\n- A **binary tree** has two children\n- Height of a leaf is 0\n")
    assert shortcuts.document_sentences(md) == [
        "Trees.", "A binary tree has two children.", "Height of a leaf is 0."]


def test_chunks_are_about_two_minutes():
    sentences = ["word " * 99 + "end."] * 7      # 100 words each
    assert len(shortcuts.next_chunk(sentences, 0)) == 3     # 300 words
    assert len(shortcuts.next_chunk(sentences, 6)) == 1     # the last one
    assert shortcuts.next_chunk(["x " * 500 + "y."], 0) != []   # one long sentence still goes


@pytest.fixture
def long_notes(tmp_path):
    text = tmp_path / "notes.txt"
    # 8 sentences of 100 words: three reads (300 + 300 + 200 words).
    text.write_text("\n".join(f"Sentence {i} " + "word " * 97 + "end." for i in range(8)))
    write_shortcuts([{"name": "dsa text", "type": "file", "target": str(text)}])
    return text


def test_read_two_minutes_then_continue(long_notes, voice):
    said, _ = voice
    assert router.handle("Read DSA text.") == "Say continue reading for more, sir."
    assert said[0].startswith("Sentence 0 ") and "Sentence 3 " not in said[0]
    assert router.handle("Continue reading") == "Say continue reading for more, sir."
    assert said[1].startswith("Sentence 3 ")
    assert router.handle("Keep reading.") == "That's the end of dsa text, sir."
    assert said[2].startswith("Sentence 6 ")
    assert router.handle("Continue reading") == "I'm not reading anything right now, sir."


def test_interrupted_reading_resumes_at_the_cut_off_sentence(long_notes, voice):
    said, stop_after = voice
    stop_after["sentences"] = 1               # "hey jarvis" during the 2nd sentence
    assert router.handle("Read dsa text") == ""    # silent: the main loop listens now
    router.handle("continue reading")
    assert said[1].startswith("Sentence 1 ")


def test_read_a_pdf_shortcut(tmp_path, voice):
    said, _ = voice
    pdf = tmp_path / "beee.pdf"
    make_pdf(pdf, ["Kirchhoff current law. Kirchhoff voltage law."])
    write_shortcuts([{"name": "beee notes", "type": "file", "target": str(pdf)}])
    assert router.handle("Read me BEEE notes out loud") == "That's the end of beee notes, sir."
    assert said == ["Kirchhoff current law. Kirchhoff voltage law."]


def test_cannot_read_a_url_or_other_files(mine, tmp_path, voice):
    assert router.handle("read dsa notes") == "I can only read files, sir, and dsa notes is a url."
    doc = tmp_path / "a.docx"
    doc.write_text("x")
    write_shortcuts([{"name": "word file", "type": "file", "target": str(doc)}])
    assert router.handle("read word file") == "Sorry sir, I can only read text, markdown and PDF files."


def test_read_unknown_is_not_ours():
    assert shortcuts.read_shortcut("a story about dragons", "sir") is None


# ---------- os_helper.run_program (Linux) ----------

def test_run_program_linux(monkeypatch, on_linux):
    started = []
    monkeypatch.setattr(os_helper, "_start", started.append)
    monkeypatch.setattr(os_helper.shutil, "which", lambda name: "/usr/bin/" + name if name == "spotify" else None)
    assert os_helper.run_program("spotify --minimized")
    assert started == [["spotify", "--minimized"]]
    assert not os_helper.run_program("not-installed")
