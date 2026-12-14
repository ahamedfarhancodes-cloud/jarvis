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


# ---------- config.local.yaml (personal settings, not in git) ----------

def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_local_file_overrides_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config = write(tmp_path / "config.yaml",
                   'user_title: "sir"\nbuild_sandbox: true\nwake_threshold: 0.7\n')
    write(tmp_path / "config.local.yaml", 'user_title: "boss"\nbuild_sandbox: false\n')
    cfg = load_config(config)
    assert cfg["user_title"] == "boss"          # from config.local.yaml
    assert cfg["build_sandbox"] is False        # from config.local.yaml
    assert cfg["wake_threshold"] == 0.7         # only in config.yaml: kept
    assert cfg["voice"] == "en-GB-RyanNeural"   # in neither: default


def test_local_file_is_optional(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config = write(tmp_path / "config.yaml", 'user_title: "sir"\n')
    assert load_config(config)["user_title"] == "sir"


def test_local_paths_are_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config = write(tmp_path / "config.yaml", 'projects_dir: "~/JarvisProjects"\n')
    write(tmp_path / "config.local.yaml", 'projects_dir: "~/code"\n')
    cfg = load_config(config)
    assert cfg["projects_dir"] == (tmp_path / "code").resolve() and cfg["projects_dir"].is_dir()


def test_broken_local_file_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config = write(tmp_path / "config.yaml", 'user_title: "sir"\n')
    write(tmp_path / "config.local.yaml", 'user_title: "boss\n  : : oops [\n')   # bad YAML
    assert load_config(config)["user_title"] == "sir"                           # no crash
    write(tmp_path / "config.local.yaml", '- just\n- a list\n')                 # not name: value
    assert load_config(config)["user_title"] == "sir"


def test_example_file_only_uses_real_settings():
    from jarvis.config import DEFAULTS
    import yaml
    root = Path(__file__).resolve().parent.parent
    example = yaml.safe_load((root / "config.local.example.yaml").read_text(encoding="utf-8"))
    assert example and set(example) <= set(DEFAULTS)     # no typos in setting names


def test_local_file_is_gitignored():
    root = Path(__file__).resolve().parent.parent
    assert "config.local.yaml" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
