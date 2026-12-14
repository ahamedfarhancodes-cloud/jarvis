"""
Tests for claude_bridge.py. Run with:  pytest

The real 'claude' program is never started: subprocess.Popen is replaced by
FakeProcess, which records the command and hands back JSON we choose.
"""

import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jarvis import claude_bridge, confirm, os_helper, router, state


class FakeProcess:
    """Stands in for a running 'claude -p'. Set the class attributes before each test."""
    outputs = []          # what each call prints: a dict (sent as JSON) or a plain string
    slow_calls = 0        # how many communicate() calls should time out first
    launched = []         # (command, cwd, prompt) for every launch

    def __init__(self, command, cwd=None, **kwargs):
        self.command = command
        self.cwd = cwd
        self.returncode = 0
        self.pid = 4242
        self.killed = False
        self.prompt = None

    def communicate(self, input=None, timeout=None):
        if input is not None:
            self.prompt = input
            FakeProcess.launched.append((self.command, self.cwd, input))
        if FakeProcess.slow_calls > 0:
            FakeProcess.slow_calls -= 1
            raise subprocess.TimeoutExpired(self.command, timeout)
        output = FakeProcess.outputs.pop(0) if FakeProcess.outputs else ""
        if isinstance(output, dict):
            return json.dumps(output), ""
        self.returncode = 1
        return "", output          # a plain error goes to stderr, like the real CLI

    def kill(self):
        self.killed = True


def answer(text, session="session-1"):
    """The JSON shape that 'claude -p --output-format json' prints on success."""
    return {"type": "result", "subtype": "success", "is_error": False,
            "result": text, "session_id": session}


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch, tmp_path):
    FakeProcess.outputs = []
    FakeProcess.slow_calls = 0
    FakeProcess.launched = []
    monkeypatch.setattr(claude_bridge, "find_claude", lambda: "/usr/bin/claude")
    monkeypatch.setattr(claude_bridge.subprocess, "Popen", FakeProcess)
    (tmp_path / "projects").mkdir()
    monkeypatch.setattr(claude_bridge, "load_config",
                        lambda: {"user_title": "sir", "research_dir": tmp_path,
                                 "projects_dir": tmp_path / "projects", "build_sandbox": True})
    monkeypatch.setattr(claude_bridge, "_session", {"id": None, "time": 0.0})
    monkeypatch.setattr(claude_bridge, "_jobs", {})
    monkeypatch.setattr(claude_bridge, "_build",
                        {"project": None, "status": None, "started": None, "finished": None,
                         "process": None, "cancelled": False})
    monkeypatch.setattr(state, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(os_helper, "kill_process_tree", lambda process: process.kill())
    # The real check depends on this computer; tests choose it themselves.
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: "none")
    # Windows ("none") has no sandbox at all; follows whatever a test sets above.
    monkeypatch.setattr(os_helper, "claude_sandbox_exists", lambda: os_helper.claude_sandbox() != "none")
    # git init uses Popen too; pretend it ran (test_git_init runs the real one).
    monkeypatch.setattr(claude_bridge, "_git_init", lambda folder: (folder / ".git").mkdir())
    return tmp_path


# ---------- ask ----------

def test_ask_builds_a_safe_command_and_returns_the_answer():
    FakeProcess.outputs = [answer("It's 18 degrees in London, sir.")]
    assert claude_bridge.ask("What's the weather in London?") == "It's 18 degrees in London, sir."

    command, cwd, prompt = FakeProcess.launched[0]
    assert command[:4] == ["/usr/bin/claude", "-p", "--output-format", "json"]
    assert "--permission-mode" in command and "dontAsk" in command
    assert command[command.index("--allowedTools") + 1:][:2] == ["WebSearch", "WebFetch"]
    assert "--max-turns" in command
    # The question goes on stdin, never into the argument list.
    assert "What's the weather in London?" in prompt
    assert not any("London" in part for part in command)


def test_never_bypasses_permissions():
    for args in [claude_bridge.ASK_ARGS, claude_bridge.RESEARCH_ARGS]:
        assert "bypassPermissions" not in args
        assert "--dangerously-skip-permissions" not in args


def test_markdown_is_removed_for_speaking():
    FakeProcess.outputs = [answer("**Yes**, see [the docs](https://x.com). Done.")]
    assert claude_bridge.ask("question") == "Yes, see the docs. Done."


def test_follow_up_within_5_minutes_resumes_the_chat(monkeypatch):
    FakeProcess.outputs = [answer("The iPhone 18 is out.", "abc"), answer("It costs 999 dollars.", "abc")]
    claude_bridge.ask("What's the newest iPhone?")
    claude_bridge.ask("What about its price?")
    second_command = FakeProcess.launched[1][0]
    assert second_command[second_command.index("--resume") + 1] == "abc"


def test_after_5_minutes_starts_a_new_chat(monkeypatch):
    FakeProcess.outputs = [answer("one", "abc"), answer("two", "def")]
    claude_bridge.ask("first")
    claude_bridge._session["time"] -= 6 * 60      # pretend 6 minutes passed
    claude_bridge.ask("second")
    assert "--resume" not in FakeProcess.launched[1][0]


def test_broken_resume_starts_a_new_chat():
    claude_bridge._remember_session("gone")
    FakeProcess.outputs = ["No conversation found with session ID: gone", answer("fresh answer", "new")]
    assert claude_bridge.ask("hello") == "fresh answer"
    assert "--resume" in FakeProcess.launched[0][0]
    assert "--resume" not in FakeProcess.launched[1][0]
    assert claude_bridge._session["id"] == "new"


def test_slow_answer_says_let_me_check_once():
    said = []
    FakeProcess.slow_calls = 1
    FakeProcess.outputs = [answer("Done.")]
    assert claude_bridge.ask("hard question", on_slow=lambda: said.append("let me check")) == "Done."
    assert said == ["let me check"]
    assert len(FakeProcess.launched) == 1        # the prompt was sent only once


def test_timeout_gives_a_short_sorry_and_kills_claude(monkeypatch):
    killed = []
    original_kill = FakeProcess.kill
    monkeypatch.setattr(FakeProcess, "kill", lambda self: killed.append(True) or original_kill(self))
    FakeProcess.slow_calls = 2                   # the 3 s wait AND the long wait both time out
    FakeProcess.outputs = [answer("too late")]
    assert claude_bridge.ask("question", on_slow=lambda: None) == "Sorry sir, that took too long."
    assert killed == [True]


def test_claude_not_installed(monkeypatch):
    monkeypatch.setattr(claude_bridge, "find_claude", lambda: None)
    assert claude_bridge.ask("anything") == "Sorry sir, I can't find Claude Code on this computer."


def test_error_result_is_a_short_sorry():
    FakeProcess.outputs = [{"type": "result", "subtype": "error_max_turns", "is_error": True,
                            "session_id": "x"}]
    assert claude_bridge.ask("anything") == "Sorry sir, that didn't work."


def test_not_logged_in_is_a_short_sorry():
    FakeProcess.outputs = ["Invalid API key - please run /login"]
    assert claude_bridge.ask("anything") == "Sorry sir, that didn't work."


# ---------- research helpers ----------

def test_report_path(tmp_path):
    day = datetime(2026, 12, 14)
    path = claude_bridge.report_path("Quantum Computing in 2027!", tmp_path, day)
    assert path.name == "2026-12-14-quantum-computing-in-2027.md"
    path.write_text("x")
    # Same topic again the same day: don't overwrite the first report.
    assert claude_bridge.report_path("quantum computing in 2027", tmp_path, day).name == \
        "2026-12-14-quantum-computing-in-2027-2.md"


def test_spoken_summary():
    result = "I wrote the report.\n\n**SPOKEN SUMMARY:** Rust is *fast*. It is safe."
    assert claude_bridge.spoken_summary(result) == "Rust is fast. It is safe."
    assert claude_bridge.spoken_summary("no marker here") == ""


# ---------- research job ----------

def test_research_job_announces_summary(monkeypatch, fake_claude):
    announced = []
    monkeypatch.setattr(claude_bridge, "_announce", announced.append)
    folder = fake_claude

    def claude_writes_report(command, cwd=None, **kwargs):
        # The real claude would write the file; our fake does it on launch.
        (Path(cwd) / "2026-12-14-rust.md").write_text("# Rust\n## Sources\n")
        return FakeProcess(command, cwd)

    monkeypatch.setattr(claude_bridge, "report_path", lambda topic, f: folder / "2026-12-14-rust.md")
    monkeypatch.setattr(claude_bridge.subprocess, "Popen", claude_writes_report)
    FakeProcess.outputs = [answer("Saved.\nSPOKEN SUMMARY: Rust is fast and safe.")]

    claude_bridge._jobs[1] = {"topic": "rust", "started": datetime.now()}
    claude_bridge._research_job(1, "rust", "sir")

    assert announced == ["Sir, your research on rust is done. Rust is fast and safe. "
                         "The report is saved in your research folder."]
    assert claude_bridge._jobs == {}             # job removed when finished
    command, cwd, prompt = FakeProcess.launched[0]
    assert cwd == folder                         # runs inside research_dir
    assert "acceptEdits" in command
    assert "2026-12-14-rust.md" in prompt and "SPOKEN SUMMARY:" in prompt


def test_research_job_without_report(monkeypatch):
    announced = []
    monkeypatch.setattr(claude_bridge, "_announce", announced.append)
    FakeProcess.outputs = [answer("SPOKEN SUMMARY: hi")]
    claude_bridge._research_job(1, "rust", "sir")
    assert announced == ["Sorry sir, the research on rust finished, but the report wasn't saved."]


def test_research_starts_in_background(monkeypatch):
    started = []
    monkeypatch.setattr(claude_bridge, "_research_job", lambda *args: started.append(args))
    reply = claude_bridge.research("black holes", "sir")
    assert reply.startswith("On it, sir.")
    assert claude_bridge.describe_jobs("sir") == "I'm researching black holes, started just now, sir."


def test_no_jobs():
    assert claude_bridge.describe_jobs("sir") == "Nothing in the background right now, sir."


def test_open_last_report(monkeypatch, fake_claude):
    opened = []
    monkeypatch.setattr(os_helper, "open_file", lambda path: opened.append(path) or True)
    assert claude_bridge.open_last_report("sir") == "You don't have any research reports yet, sir."

    old = fake_claude / "2026-12-01-old-topic.md"
    new = fake_claude / "2026-12-14-black-holes.md"
    old.write_text("old")
    new.write_text("new")
    yesterday = (datetime.now() - timedelta(days=1)).timestamp()
    os.utime(old, (yesterday, yesterday))
    assert claude_bridge.open_last_report("sir") == "Opening your report on black holes, sir."
    assert opened == [new]


# ---------- routing ----------

@pytest.mark.parametrize("text, topic", [
    ("Research quantum computing.", "quantum computing"),
    ("Jarvis, do a deep dive on the Rust language", "the rust language"),
    ("Find out everything about black holes.", "black holes"),
    ("Do some research on electric cars", "electric cars"),
])
def test_research_phrases(text, topic, monkeypatch):
    monkeypatch.setattr(claude_bridge, "research", lambda t, title: f"research:{t}")
    assert router.handle(text) == f"research:{topic}"


def test_job_and_report_phrases(monkeypatch):
    monkeypatch.setattr(claude_bridge, "describe_jobs", lambda title: "jobs")
    monkeypatch.setattr(claude_bridge, "open_last_report", lambda title: "report")
    assert router.handle("What are you working on?") == "jobs"
    assert router.handle("Open my last report.") == "report"


# ---------- build mode ----------

def built(text, denials=None):
    data = answer(text)
    data["permission_denials"] = denials or []
    return data


@pytest.fixture
def run_now(monkeypatch):
    """Run the build thread's work straight away (no real thread) and collect announcements."""
    announced = []
    monkeypatch.setattr(claude_bridge, "_announce", announced.append)

    class NowThread:
        def __init__(self, target, args, **kwargs):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(claude_bridge.threading, "Thread", NowThread)
    return announced


@pytest.mark.parametrize("request_text, name", [
    ("build a simple todo app with react", "todo-app"),
    ("build a to-do list website with html, css and javascript", "todo-list-website"),
    ("build a to-do list website with html css and javascript", "todo-list-website"),
    ("build a to do list app", "todo-list-app"),
    ("make a chess game in python and javascript", "chess-game"),
    ("build a python script that renames photos", "python-script-renames-photos"),   # tech at the START stays
    ("make me a website for my portfolio", "website-portfolio"),
    ("create a python script to rename my photos", "python-script-rename-photos"),
    ("build a python script that prints the first 10 fibonacci numbers, then run it",
     "python-script-fibonacci-numbers"),
])
def test_project_name(request_text, name):
    assert claude_bridge.project_name(request_text) == name


def test_new_build(run_now, fake_claude):
    FakeProcess.outputs = [built("Lots of work.\n\nI built a todo app in React. Run it with npm start.")]
    reply = claude_bridge.build_new("build a todo app", "sir")
    assert reply == "On it, sir. I'm building todo app in the background."

    folder = fake_claude / "projects" / "todo-app"
    assert (folder / ".git").is_dir()                        # git init was run
    assert state.read_state()["active_project"] == "todo-app"

    command, cwd, prompt = FakeProcess.launched[0]
    assert cwd == folder and prompt == "build a todo app"
    assert "-c" not in command                               # a new chat
    assert "acceptEdits" in command and "Bash(git *)" in command
    assert run_now == ["The todo app is done, sir. I built a todo app in React."]
    assert claude_bridge.build_status("sir").startswith("The todo app build finished after")


def test_git_init(monkeypatch, tmp_path):
    monkeypatch.undo()   # take away the fixture's fakes: real _git_init, real git
    claude_bridge._git_init(tmp_path)
    assert (tmp_path / ".git" / "HEAD").exists()


def test_follow_up_continues_the_chat(run_now, fake_claude):
    FakeProcess.outputs = [built("Made it."), built("Added dark mode. Refresh the page.")]
    claude_bridge.build_new("build a todo app", "sir")
    assert claude_bridge.build_follow_up("add dark mode to the project", "sir") == "Working on todo app, sir."
    command, cwd, prompt = FakeProcess.launched[1]
    assert command[:3] == ["/usr/bin/claude", "-p", "--output-format"] and "-c" in command
    assert cwd == fake_claude / "projects" / "todo-app"


def test_follow_up_without_project():
    assert claude_bridge.build_follow_up("add a button", "sir") == \
        "There's no active project, sir. Say build, then what you want."


def test_blocked_command_is_reported(run_now):
    denial = {"tool_name": "Bash", "tool_input": {"command": "cargo build"}}
    FakeProcess.outputs = [built("SPOKEN SUMMARY: Open the folder to see it.", [denial, denial])]
    claude_bridge.build_new("build a rust tool", "sir")
    assert run_now[0] == ("The rust tool is done, sir. Open the folder to see it. "
                          "I wasn't allowed to run cargo build, so please run it yourself.")


def test_many_blocked_commands():
    blocked = claude_bridge.denied_commands({"permission_denials": [
        {"tool_name": "Bash", "tool_input": {"command": "curl x"}},
        {"tool_name": "Write", "tool_input": {"file_path": "/etc/hosts"}},
    ]})
    assert blocked == ["curl x", "Write on /etc/hosts"]
    assert claude_bridge.describe_blocked(blocked).startswith("I wasn't allowed to run 2 commands")


def test_only_one_build_at_a_time(monkeypatch):
    monkeypatch.setattr(claude_bridge, "_start_build",
                        lambda folder, *a, **k: claude_bridge._build.update(project=folder.name, status="running"))
    claude_bridge.build_new("build a todo app", "sir")
    assert claude_bridge.build_new("build a chess game", "sir").startswith("I'm still building todo-app")
    assert claude_bridge.describe_jobs("sir") == "I'm building todo app, sir."


def test_cancel_build(run_now):
    process = FakeProcess(["claude"])
    claude_bridge._build.update(project="todo-app", status="running", started=0, process=process)
    assert claude_bridge.cancel_build("sir") == "Build cancelled, sir."
    assert process.killed
    assert claude_bridge.cancel_build("sir") == "Build cancelled, sir."   # still 'running' until the thread ends


def test_cancelled_build_announces_nothing(run_now, monkeypatch):
    def killed_by_cancel(*args, **kwargs):
        claude_bridge._build["cancelled"] = True
        raise claude_bridge.ClaudeFailed("exit code -9, no JSON", got_json=False)
    monkeypatch.setattr(claude_bridge, "run_claude", killed_by_cancel)
    claude_bridge.build_new("build a todo app", "sir")
    assert run_now == []
    assert claude_bridge._build["status"] == "cancelled"


def test_build_timeout(run_now, monkeypatch):
    def too_slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("claude", 1800)
    monkeypatch.setattr(claude_bridge, "run_claude", too_slow)
    claude_bridge.build_new("build a todo app", "sir")
    assert run_now == ["Sorry sir, the todo app build took over 30 minutes, so I stopped it."]
    assert claude_bridge.build_status("sir").startswith("The todo app build failed after")


def test_switch_and_open_project(monkeypatch, fake_claude):
    (fake_claude / "projects" / "todo-app").mkdir()
    (fake_claude / "projects" / "chess-game").mkdir()
    opened = []
    monkeypatch.setattr(os_helper, "open_in_vscode", lambda folder: opened.append(folder) or True)
    assert claude_bridge.open_project("sir") == "There's no active project, sir."
    assert claude_bridge.switch_project("chess games", "sir") == "Switched to chess game, sir."
    assert claude_bridge.open_project("sir") == "Opening chess game in VS Code, sir."
    assert opened == [fake_claude / "projects" / "chess-game"]
    assert claude_bridge.switch_project("banana", "sir") == "I couldn't find a project called banana, sir."


@pytest.mark.parametrize("text, call", [
    ("Build a todo app with React.", ("new", "build a todo app with react")),
    ("Jarvis, make me a website for my portfolio", ("new", "make me a website for my portfolio")),
    ("Create a Python script that renames photos.", ("new", "create a python script that renames photos")),
    ("In the project, add a dark mode.", ("follow", "add a dark mode")),
    ("Add a login page to the project.", ("follow", "add a login page to the project")),
    ("Continue the project.", ("follow", "Continue where you left off.")),
    ("Open the project.", ("open",)),
    ("Switch to project chess game.", ("switch", "chess game")),
    ("How is the build going?", ("status",)),
    ("Cancel the build.", ("cancel",)),
])
def test_build_phrases(text, call, monkeypatch):
    monkeypatch.setattr(claude_bridge, "build_new", lambda x, t: ("new", x))
    monkeypatch.setattr(claude_bridge, "build_follow_up", lambda x, t: ("follow", x))
    monkeypatch.setattr(claude_bridge, "open_project", lambda t: ("open",))
    monkeypatch.setattr(claude_bridge, "switch_project", lambda x, t: ("switch", x))
    monkeypatch.setattr(claude_bridge, "build_status", lambda t: ("status",))
    monkeypatch.setattr(claude_bridge, "cancel_build", lambda t: ("cancel",))
    assert router.handle(text) == call


@pytest.mark.parametrize("text", [
    "Make a note to build an app tomorrow.",
    "Remind me at 5 pm to build the website.",
])
def test_notes_and_reminders_are_not_builds(text, monkeypatch):
    monkeypatch.setattr(claude_bridge, "build_new", lambda x, t: "BUILD")
    assert router.handle(text) != "BUILD"


# ---------- build sandbox (Ubuntu) ----------

def test_ubuntu_build_is_sandboxed(run_now, monkeypatch, fake_claude):
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: "ready")
    envs = []
    real_run = claude_bridge.run_claude
    monkeypatch.setattr(claude_bridge, "run_claude",
                        lambda *a, **k: envs.append(k["extra_env"]) or real_run(*a, **k))
    FakeProcess.outputs = [built("Done. Run it.")]
    claude_bridge.build_new("build a todo app", "sir")

    command = FakeProcess.launched[0][0]
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["sandbox"]["enabled"] and settings["sandbox"]["failIfUnavailable"]
    assert settings["sandbox"]["allowUnsandboxedCommands"] is False
    assert "registry.npmjs.org" in settings["sandbox"]["network"]["allowedDomains"]
    assert settings["permissions"]["blockWritesOutsideWorkingDirectories"] is True
    # npm/pip caches are kept inside the project, so nothing is written elsewhere.
    folder = fake_claude / "projects" / "todo-app"
    assert envs[0]["npm_config_cache"].startswith(str(folder))
    assert envs[0]["PIP_CACHE_DIR"].startswith(str(folder))


def test_windows_build_has_no_sandbox(run_now, monkeypatch):
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: "none")
    FakeProcess.outputs = [built("Done.")]
    claude_bridge.build_new("build a todo app", "sir")
    assert "--settings" not in FakeProcess.launched[0][0]


@pytest.fixture
def heard(monkeypatch):
    """Fake the confirm question: set heard.reply to what the user 'says'."""
    class Heard:         # a new class (and list) for every test
        reply = ""
        asked = []
    monkeypatch.setattr(confirm, "speak_fn", Heard.asked.append)
    monkeypatch.setattr(confirm, "listen_fn", lambda: Heard.reply)
    return Heard


def settings_used():
    command = FakeProcess.launched[0][0]
    if "--settings" not in command:
        return None
    return json.loads(command[command.index("--settings") + 1])


@pytest.mark.parametrize("problem, reason", [
    ("blocked", "Ubuntu's security settings stop it from starting"),
    ("missing", "bubblewrap and socat aren't installed"),
])
def test_sandbox_cant_start_and_user_confirms(problem, reason, run_now, heard, monkeypatch, fake_claude):
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: problem)
    heard.reply = "Confirm, build without sandbox."
    FakeProcess.outputs = [built("Done.")]
    reply = claude_bridge.build_new("build a todo app", "sir")

    assert heard.asked == [f"Sir, the sandbox can't start, because {reason}. "
                           "Say confirm build without sandbox to go ahead."]
    assert reply.startswith("On it, sir.")
    # No sandbox, but Claude's Write/Edit are still kept inside the project.
    assert settings_used() == {"permissions": {"blockWritesOutsideWorkingDirectories": True}}


@pytest.mark.parametrize("answer_heard", ["yes", "confirm", "build without sandbox", "", "confirm build"])
def test_sandbox_cant_start_and_user_doesnt_confirm(answer_heard, heard, monkeypatch, fake_claude):
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: "blocked")
    heard.reply = answer_heard
    assert claude_bridge.build_new("build a todo app", "sir") == "Okay sir, I won't build without the sandbox."
    assert FakeProcess.launched == []
    assert not (fake_claude / "projects" / "todo-app").exists()   # nothing created


def test_confirmation_is_only_for_this_build(run_now, heard, monkeypatch):
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: "blocked")
    heard.reply = "confirm build without sandbox"
    FakeProcess.outputs = [built("Done."), built("Added.")]
    claude_bridge.build_new("build a todo app", "sir")
    heard.reply = "no"
    assert claude_bridge.build_follow_up("add a button", "sir") == "Okay sir, I won't build without the sandbox."
    assert len(heard.asked) == 2          # asked again for the follow-up


def test_build_sandbox_off_in_config(run_now, heard, monkeypatch, fake_claude):
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: "blocked")
    monkeypatch.setattr(claude_bridge, "load_config",
                        lambda: {"user_title": "sir", "projects_dir": fake_claude / "projects",
                                 "build_sandbox": False})
    FakeProcess.outputs = [built("Done.")]
    assert claude_bridge.build_new("build a todo app", "sir").startswith("On it")
    assert heard.asked == []              # turned off on purpose: no question
    assert settings_used() == {"permissions": {"blockWritesOutsideWorkingDirectories": True}}


def test_windows_ignores_build_sandbox(run_now, heard, monkeypatch):
    FakeProcess.outputs = [built("Done.")]
    claude_bridge.build_new("build a todo app", "sir")    # fixture: claude_sandbox() == "none"
    assert heard.asked == [] and settings_used() is None


def test_git_init_ignores_the_cache(monkeypatch, tmp_path):
    monkeypatch.undo()
    claude_bridge._git_init(tmp_path)
    assert (tmp_path / ".gitignore").read_text() == ".jarvis-cache/\n"


# ---------- live-test fixes: ask prompt, rename, delete, natural follow-ups ----------

def test_ask_prompt_explains_voice_mode():
    FakeProcess.outputs = [answer("ok")]
    claude_bridge.ask("add dark mode to my website")
    prompt = FakeProcess.launched[0][2]
    assert "voice question-and-answer mode" in prompt
    assert "can't open, create or change" in prompt
    # No active project: point to "build", and never send ROUTE_TO_BUILD.
    assert 'Say "build", then what you want, and I\'ll make it in build mode, sir.' in prompt
    assert "reply with only: ROUTE_TO_BUILD" not in prompt
    assert "Never talk about permissions" in prompt
    assert "Never say that you or Jarvis\n  can't control the computer" in prompt
    assert "Try saying 'volume up', sir." in prompt


def make_project(fake_claude, name="todo-list-website"):
    folder = fake_claude / "projects" / name
    folder.mkdir()
    (folder / "index.html").write_text("<h1>hi</h1>")
    state.write_state({"active_project": name, "location": {"city": "Vellore"}})
    return folder


def test_rename_project(fake_claude):
    old = make_project(fake_claude)
    reply = claude_bridge.rename_project("my tasks", "sir")
    assert reply == "Renaming the project to my tasks, sir. If I misheard, say undo rename."
    new = fake_claude / "projects" / "my-tasks"
    assert not old.exists() and (new / "index.html").exists()
    assert state.read_state() == {"active_project": "my-tasks", "location": {"city": "Vellore"}}


def test_rename_refusals(fake_claude):
    assert claude_bridge.rename_project("x", "sir") == "There's no active project, sir."
    make_project(fake_claude)
    (fake_claude / "projects" / "taken").mkdir()
    assert claude_bridge.rename_project("Taken", "sir") == "There's already a project called taken, sir."
    claude_bridge._build.update(project="todo-list-website", status="running")
    assert claude_bridge.rename_project("new name", "sir").startswith("I can't rename it while it's building")
    assert (fake_claude / "projects" / "todo-list-website").exists()


def test_delete_project_needs_the_exact_phrase(fake_claude, heard):
    folder = make_project(fake_claude)
    for wrong in ["yes", "delete", "confirm", "confirm delete"]:
        heard.reply = wrong
        assert claude_bridge.delete_project("sir") == "Okay sir, I kept it."
        assert folder.exists()
    assert heard.asked[0] == "This deletes todo list website and all its files. Say confirm delete project to go ahead."

    heard.reply = "Confirm, delete project."
    assert claude_bridge.delete_project("sir") == "Deleted todo list website, sir."
    assert not folder.exists()
    assert state.read_state() == {"location": {"city": "Vellore"}}   # other settings kept


def test_delete_project_with_git_folder(fake_claude, heard, monkeypatch):
    folder = make_project(fake_claude)
    monkeypatch.undo()   # real git, real delete
    monkeypatch.setattr(claude_bridge, "load_config",
                        lambda: {"user_title": "sir", "projects_dir": fake_claude / "projects"})
    monkeypatch.setattr(state, "STATE_FILE", fake_claude / "state.json")
    monkeypatch.setattr(confirm, "speak_fn", lambda text: None)
    monkeypatch.setattr(confirm, "listen_fn", lambda: "confirm delete project")
    claude_bridge._git_init(folder)
    assert claude_bridge.delete_project("sir") == "Deleted todo list website, sir."
    assert not folder.exists()


def test_delete_refused_while_building(fake_claude, heard):
    make_project(fake_claude)
    claude_bridge._build.update(project="todo-list-website", status="running")
    assert claude_bridge.delete_project("sir") == "I can't delete it while it's building, sir. Cancel the build first."
    assert heard.asked == []


def test_change_follow_up_needs_an_active_project(fake_claude, monkeypatch):
    started = []
    monkeypatch.setattr(claude_bridge, "build_follow_up", lambda text, title: started.append(text) or "following up")
    assert claude_bridge.change_follow_up("make it dark", "sir") is None      # no project: not mine
    make_project(fake_claude)
    assert claude_bridge.change_follow_up("make it dark", "sir") == "following up"
    assert started == ["make it dark"]


# ---------- routing for the new phrases ----------

@pytest.fixture
def routes(monkeypatch):
    """Replace every project function with one that just says which was called."""
    for name in ["rename_project", "switch_project", "build_follow_up", "build_new"]:
        monkeypatch.setattr(claude_bridge, name, lambda text, title, name=name: (name, text))
    monkeypatch.setattr(claude_bridge, "delete_project", lambda title: ("delete_project",))
    monkeypatch.setattr(claude_bridge, "ask", lambda *a, **k: pytest.fail("router must not call ask"))


@pytest.mark.parametrize("text, call", [
    ("Rename the project to my tasks.", ("rename_project", "my tasks")),
    ("Jarvis, rename this project as task tracker", ("rename_project", "task tracker")),
    ("Call the project weekend planner.", ("rename_project", "weekend planner")),
    ("Rename it to To-Do List Website.", ("rename_project", "to-do list website")),
    ("Delete the project.", ("delete_project",)),
    ("Delete my current project", ("delete_project",)),
    ("Build a to-do list website with HTML, CSS and JavaScript.",
     ("build_new", "build a to-do list website with html css and javascript")),
])
def test_rename_delete_build_phrases(text, call, routes):
    assert router.handle(text) == call


@pytest.mark.parametrize("text", [
    "Make it dark mode.",
    "Add a search bar to it.",
    "Change the background of the website to blue.",
    "Fix the app, the button doesn't work.",
    "Remove the footer from the website.",
    "Make the project load faster.",
    "Can you change the title of the page to My Tasks?",
    "Rename the main heading of the site to Today.",
    "Add a dark mode button to my to-do website.",
    "Fix this broken app.",
])
def test_change_sentences_go_to_the_active_project(text, routes, fake_claude):
    make_project(fake_claude)
    name, instruction = router.handle(text)
    assert name == "build_follow_up"
    assert instruction == router.clean(text)


@pytest.mark.parametrize("text", [
    "Make it dark mode.",
    "Fix the website.",
])
def test_change_sentences_without_a_project_go_to_claude(text, routes, monkeypatch):
    monkeypatch.setattr(claude_bridge, "ask", lambda *a, **k: "asked")
    assert router.handle(text) is None       # main.py then calls ask()


@pytest.mark.parametrize("text", [
    "What time is it?",                    # "it" but no change verb
    "How is it going?",
    "Who made the website Wikipedia?",     # "made" isn't "make"
    "Make a note to fix the website.",     # notes still win
])
def test_not_project_changes(text, routes, fake_claude, monkeypatch, calls_safe):
    make_project(fake_claude)
    result = router.handle(text)
    assert not (isinstance(result, tuple) and result[0] == "build_follow_up")


@pytest.fixture
def calls_safe(monkeypatch, tmp_path):
    """Notes and the clock are real local commands here; keep them off the real files."""
    from jarvis.skills import notes
    monkeypatch.setattr(notes, "_notes_file", lambda: tmp_path / "notes.md")


@pytest.mark.parametrize("text", [
    "Make it louder.",
    "Make it quieter please.",
    "Make it softer.",
    "Make it brighter.",
    "Make the screen dimmer.",
    "Change the volume to 30.",
    "Fix the brightness.",
    "Mute it.",
    "Unmute it.",
])
def test_volume_and_brightness_are_never_project_changes(text, routes, fake_claude, monkeypatch):
    from jarvis import os_helper as helper
    for name in ["change_volume", "set_volume", "set_mute", "set_brightness"]:
        monkeypatch.setattr(helper, name, lambda *a: True)
    monkeypatch.setattr(helper, "get_brightness", lambda: 50)
    make_project(fake_claude)
    result = router.handle(text)
    assert not (isinstance(result, tuple) and result[0] == "build_follow_up")



# ---------- second live test: build summaries ----------

@pytest.mark.parametrize("result, spoken", [
    # The SPOKEN SUMMARY line wins.
    ("Lots of detail.\n\nSPOKEN SUMMARY: Open index.html to see it.", "Open index.html to see it."),
    ("**SPOKEN SUMMARY:** Open index.html to see it.", "Open index.html to see it."),
    # From the live log: links, commands, shortcuts and offers are never spoken.
    ("To run it, open index.html in your browser, or run `python3 -m http.server` and go to "
     "http://localhost:8000.", ""),
    ("If you don't see it, refresh with Ctrl+Shift+R. Click the moon button to switch. "
     "If you wanted something different, tell me and I'll change it.",
     "Click the moon button to switch."),
    ("SPOKEN SUMMARY: Run python3 app.py to start it.", ""),
])
def test_build_summary(result, spoken):
    assert claude_bridge.build_summary(result) == spoken


def test_build_prompt_forbids_links_commands_and_offers():
    prompt = claude_bridge.BUILD_SYSTEM_PROMPT
    for words in ["SPOKEN SUMMARY:", "no URLs", "no shell commands", "if you meant something else"]:
        assert words in prompt


def test_build_announcement_is_two_sentences(run_now):
    FakeProcess.outputs = [built("Made it.\nSPOKEN SUMMARY: Open index.html to see it.")]
    claude_bridge.build_new("build a todo list website", "sir")
    assert run_now == ["The todo list website is done, sir. Open index.html to see it."]


# ---------- undo rename ----------

@pytest.fixture(autouse=True)
def no_old_rename(monkeypatch):
    monkeypatch.setattr(claude_bridge, "_last_rename", {"old": None, "new": None, "time": 0.0})


def test_undo_rename_within_2_minutes(fake_claude):
    make_project(fake_claude, "todo-app")
    claude_bridge.rename_project("progress app", "sir")          # Whisper misheard
    assert claude_bridge.undo_rename("sir") == "Undone. It's called todo app again, sir."
    assert (fake_claude / "projects" / "todo-app" / "index.html").exists()
    assert not (fake_claude / "projects" / "progress-app").exists()
    assert state.read_state()["active_project"] == "todo-app"
    assert claude_bridge.undo_rename("sir") == "There's no rename to undo, sir."   # only once


def test_undo_rename_too_late(fake_claude):
    make_project(fake_claude, "todo-app")
    claude_bridge.rename_project("progress app", "sir")
    claude_bridge._last_rename["time"] -= 121
    assert claude_bridge.undo_rename("sir") == "There's no rename to undo, sir."
    assert (fake_claude / "projects" / "progress-app").exists()


# ---------- ask(): ROUTE_TO_BUILD and laptop control ----------

def test_ask_routes_project_changes_to_build(fake_claude, monkeypatch):
    make_project(fake_claude, "todo-list-website")
    sent = []
    monkeypatch.setattr(claude_bridge, "build_follow_up",
                        lambda text, title: sent.append(text) or "Working on todo list website, sir.")
    FakeProcess.outputs = [answer("ROUTE_TO_BUILD")]
    reply = claude_bridge.ask("Could the done tasks look faded out?")
    assert reply == "Working on todo list website, sir."
    assert sent == ["Could the done tasks look faded out?"]     # the user's own words
    prompt = FakeProcess.launched[0][2]
    assert 'active project called "todo list website"' in prompt and "only: ROUTE_TO_BUILD" in prompt


def test_ask_without_project_answers_normally(monkeypatch):
    monkeypatch.setattr(claude_bridge, "build_follow_up", lambda *a: pytest.fail("no project: no build"))
    FakeProcess.outputs = [answer("Canberra is the capital, sir.")]
    assert claude_bridge.ask("What's the capital of Australia?") == "Canberra is the capital, sir."
    FakeProcess.outputs = [answer("ROUTE_TO_BUILD")]                 # shouldn't happen, but safe
    assert claude_bridge.ask("make it blue") == "Say build, then what you want, sir."


# ---------- skipping the sandbox check ----------

def test_sandbox_off_skips_the_check(run_now, monkeypatch, fake_claude):
    monkeypatch.setattr(os_helper, "claude_sandbox_exists", lambda: True)          # Ubuntu
    monkeypatch.setattr(os_helper, "claude_sandbox", lambda: pytest.fail("check must not run"))
    monkeypatch.setattr(claude_bridge, "load_config",
                        lambda: {"user_title": "sir", "projects_dir": fake_claude / "projects",
                                 "build_sandbox": False})
    FakeProcess.outputs = [built("Done.")]
    assert claude_bridge.build_new("build a todo app", "sir").startswith("On it")


# ---------- routing: volume, brightness, undo rename ----------

@pytest.mark.parametrize("text, action", [
    ("Make it louder.", "volume_up"), ("Make it a bit louder", "volume_up"),
    ("Turn it up.", "volume_up"), ("Turn up the volume.", "volume_up"),
    ("Increase the volume.", "volume_up"), ("Turn the sound up", "volume_up"),
    ("Make it quieter.", "volume_down"), ("Make it softer", "volume_down"),
    ("Turn it down.", "volume_down"), ("Turn down the volume", "volume_down"),
    ("Decrease the volume.", "volume_down"),
    ("Make it brighter.", "brightness_up"), ("Make the screen brighter", "brightness_up"),
    ("Turn up the brightness.", "brightness_up"),
    ("Make it dimmer.", "brightness_down"), ("Turn down the brightness", "brightness_down"),
])
def test_volume_and_brightness_phrases_are_local(text, action, routes, fake_claude, monkeypatch):
    from jarvis.skills import system
    make_project(fake_claude)                    # even with a project, these are device commands
    monkeypatch.setattr(system, action, lambda title: action)
    assert router.handle(text) == action


@pytest.mark.parametrize("text", ["Undo rename.", "Undo the rename", "Rename it back.",
                                  "Undo that rename"])
def test_undo_rename_phrases(text, monkeypatch):
    monkeypatch.setattr(claude_bridge, "undo_rename", lambda title: "undo")
    assert router.handle(text) == "undo"
