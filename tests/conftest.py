# Shared test setup. pytest reads this file before any test file.
import sys
import tempfile
from pathlib import Path

import pytest

# Makes "import jarvis" work when pytest is run from the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tests must never write to the real ~/Jarvis/jarvis.log: send the log to a temp
# folder. This has to happen BEFORE any jarvis module calls get_logger().
from jarvis import logger  # noqa: E402

logger.LOG_DIR = Path(tempfile.mkdtemp(prefix="jarvis_test_log_"))
logger.LOG_FILE = logger.LOG_DIR / "jarvis.log"


@pytest.fixture(autouse=True)
def private_files(monkeypatch, tmp_path):
    """
    Every test gets its own empty reminders, notes, state and location files.
    Without this, a test that says "remind me at 5 pm to build the website"
    through the router added a REAL reminder to ~/Jarvis/reminders.json on
    every test run, and Jarvis later read them all out.
    """
    from jarvis import news, state
    from jarvis.skills import notes, reminders, shortcuts

    monkeypatch.setattr(reminders, "REMINDERS_FILE", tmp_path / "reminders.json")
    monkeypatch.setattr(notes, "_notes_file", lambda: tmp_path / "notes.md")
    monkeypatch.setattr(state, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(news, "LOCATION_CACHE", tmp_path / "location.json")
    # An empty shortcuts.yaml, so "open vs code" etc. never finds your real shortcuts
    # (and the real file isn't created from the example during tests).
    shortcut_file = tmp_path / "shortcuts.yaml"
    shortcut_file.write_text("shortcuts: []\n")
    monkeypatch.setattr(shortcuts, "shortcuts_file", lambda: shortcut_file)
