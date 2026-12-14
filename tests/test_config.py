"""Tests for the config loader and OS helper. Run with:  pytest"""

from pathlib import Path

from jarvis.config import load_config
from jarvis.os_helper import is_windows


def test_defaults_used_when_file_missing(tmp_path, monkeypatch):
    # Pretend the home folder is a temporary folder so the test doesn't touch your real files.
    monkeypatch.setenv("HOME", str(tmp_path))         # Ubuntu
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    cfg = load_config(tmp_path / "does_not_exist.yaml")
    assert cfg["user_title"] == "sir"
    assert cfg["projects_dir"] == (tmp_path / "JarvisProjects").resolve()
    assert cfg["projects_dir"].is_dir()                # folder was created
    assert cfg["notes_file"].parent.is_dir()           # notes folder was created


def test_values_from_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text('user_title: "boss"\nprojects_dir: "~/code"\n', encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg["user_title"] == "boss"
    assert cfg["projects_dir"] == (tmp_path / "code").resolve()
    assert cfg["wake_threshold"] == 0.5               # default still filled in


def test_is_windows_returns_bool():
    assert isinstance(is_windows(), bool)


def test_build_sandbox_is_on_by_default(tmp_path):
    from jarvis.config import load_config
    cfg = load_config(tmp_path / "missing.yaml")
    assert cfg["build_sandbox"] is True
