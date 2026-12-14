"""
claude_bridge.py - sends what the router doesn't understand to Claude Code ('claude -p').

    ask(question, on_slow)   short spoken answer (web search allowed); returns the reply
    research(topic, title)   starts a background research job; returns "On it" at once
    describe_jobs(title)     "what are you working on" -> lists running background jobs
    open_last_report(title)  opens the newest report in research_dir
    build_new / build_follow_up / build_status / cancel_build / open_project /
    switch_project           build mode: see the "build mode" section at the bottom

Safety rules (CLAUDE.md):
  - Never --dangerously-skip-permissions or bypassPermissions.
  - Each mode gets only the tools it needs with --allowedTools.
    ask:      dontAsk mode + WebSearch/WebFetch -> anything else is refused.
    research: acceptEdits mode + WebSearch/WebFetch, run INSIDE research_dir,
              so it can only write files in that folder.
    build:    acceptEdits mode + a few Bash commands (npm, python, git...),
              run INSIDE projects_dir/<project>.

How we call the CLI:
  - shutil.which("claude") finds it on both systems (on Windows it may be
    claude.exe or claude.cmd; which() checks those endings for us).
  - subprocess gets a LIST of arguments, never a shell string.
  - The prompt goes in through stdin, not as an argument. On Windows, a
    claude.cmd file is run through cmd.exe, which treats characters like
    & | % " in arguments specially; whatever the user says could break the
    command. Text sent on stdin is never read by cmd.exe.
  - --output-format json gives one JSON object with "result" (the answer),
    "session_id" (to continue the chat) and "is_error".

Note: --max-turns works in our installed claude (2.1.x) but is no longer listed
in 'claude --help'. If a future version drops it, remove it from ASK_ARGS.
"""

import difflib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from jarvis import announcements, confirm, os_helper
from jarvis.config import load_config
from jarvis.logger import get_logger
from jarvis.state import read_state, write_state

log = get_logger(__name__)

ASK_TIMEOUT = 120             # seconds before we give up on an answer
LET_ME_CHECK_AFTER = 3        # seconds of silence before saying "Let me check"
FOLLOW_UP_WINDOW = 5 * 60     # a question within 5 minutes continues the same chat
RESEARCH_TIMEOUT = 30 * 60    # stop a research job that runs longer than 30 minutes

WEB_TOOLS = ["WebSearch", "WebFetch"]
ASK_ARGS = ["--permission-mode", "dontAsk", "--max-turns", "8", "--allowedTools", *WEB_TOOLS]
RESEARCH_ARGS = ["--permission-mode", "acceptEdits", "--allowedTools", *WEB_TOOLS]

ASK_PROMPT = """You are Jarvis, a voice assistant. Your answer will be read aloud by a text-to-speech voice.
Rules:
- Answer in at most 3 short sentences.
- Plain spoken English only: no markdown, no lists, no headings, no links or URLs, no emojis.
- Address the user as "{title}" where it sounds natural.
- If the answer could have changed recently (news, prices, scores, weather, releases,
  who holds a job), search the web before answering.
- If this sounds like a follow-up, use the earlier conversation to understand it.
- This is Jarvis's voice question-and-answer mode: here you can't open, create or change
  files, folders or projects.
{project_rule}
- Jarvis CAN control this laptop with its own voice commands. Never say that you or Jarvis
  can't control the computer. If the user wants one of these things, reply with only one
  sentence naming the command to say, like: Try saying 'volume up', {title}.
  The commands are: 'volume up', 'volume down', 'set volume to 50', 'mute', 'unmute',
  'brightness up', 'brightness down', 'set brightness to 70', 'play music', 'pause',
  'next song', 'open VS Code', 'open the terminal', 'open github.com', 'take a screenshot',
  'lock the screen', 'set a timer for 10 minutes', 'remind me at 5 pm to ...',
  'take a note ...', 'what's the weather', 'brief me' (the news briefing),
  'list my reminders', 'cancel the reminder about ...', 'clear all reminders',
  'open <shortcut name>', 'list my shortcuts', 'read <shortcut name>', 'continue reading'.
- Never talk about permissions, tools, settings or modes, even if something is refused.

The user said: {question}"""

# Said back by Claude when a question is really a change to the active project.
ROUTE_TOKEN = "ROUTE_TO_BUILD"

PROJECT_RULE_ACTIVE = """- The user has an active project called "{project}" that Jarvis changes in build mode.
  If the request asks to add, change, fix, remove or rename anything in that project
  (or in "the website", "the app", "it" and so on), reply with only: ROUTE_TO_BUILD"""

PROJECT_RULE_NONE = """- If the user asks you to make or change files, code or a project, reply with exactly
  this one sentence and nothing else:
  Say "build", then what you want, and I'll make it in build mode, {title}."""

RESEARCH_PROMPT = """Research this topic thoroughly: {topic}

- Use several different, reliable sources from the web (at least 5 where possible)
  and cross-check the important facts between them.
- Save the report as a markdown file in the current folder, named exactly: {filename}
- The report needs a title, a short summary at the top, clear sections, and at the end
  a "## Sources" list with the title and URL of every source you used.
- Only create that one file. Do not create or change anything else.
- Your final message must end with one line that starts with "SPOKEN SUMMARY:" followed
  by at most 3 short plain sentences (no markdown, no links) that will be read aloud.
  The summary is about what you found. Don't mention the report, the file or your sources:
  Jarvis says where the report is saved by itself."""

SUMMARY_MARKER = "SPOKEN SUMMARY:"


class ClaudeNotFound(Exception):
    """The 'claude' program isn't installed or isn't on the PATH."""


class ClaudeFailed(Exception):
    """claude ran but didn't give a usable answer (not logged in, error, ...)."""

    def __init__(self, message: str, got_json: bool):
        super().__init__(message)
        # False when claude printed a plain error instead of JSON,
        # e.g. "No conversation found with session ID: ...".
        self.got_json = got_json


# ---------- running the CLI ----------

def find_claude():
    """Full path to the claude program, or None if it isn't installed."""
    # config claude_path first: at login Jarvis may start with a shorter PATH
    # than your terminal has, so "claude" alone might not be found.
    configured = str(load_config().get("claude_path") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        if path.exists():
            return str(path)
        log.warning("claude_path %s doesn't exist; looking on the PATH instead", path)
    return shutil.which("claude")


def run_claude(args: list[str], prompt: str, cwd: Path, timeout: float,
               on_slow=None, on_start=None, extra_env=None) -> dict:
    """
    Run 'claude -p' with the prompt on stdin and return its parsed JSON.
    on_slow() is called once if there's no answer after LET_ME_CHECK_AFTER seconds.
    on_start(process) is called as soon as claude starts (build mode keeps it,
    so "cancel the build" can stop it).
    extra_env: environment variables to add for claude and the commands it runs.
    Raises ClaudeNotFound, ClaudeFailed or subprocess.TimeoutExpired.
    """
    claude = find_claude()
    if claude is None:
        raise ClaudeNotFound()

    command = [claude, "-p", "--output-format", "json", *args]
    log.info("running claude in %s: %s", cwd, command[1:])
    env = None                       # None = the same environment as Jarvis
    if extra_env:
        env = {**os.environ, **extra_env}
    # encoding="utf-8": Windows would otherwise read the output as cp1252
    # and garble any non-English character in the answer.
    process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace", env=env,
                               **os_helper.new_process_group())
    if on_start is not None:
        on_start(process)
    started = time.monotonic()
    try:
        out, err = _wait_for(process, prompt, timeout, on_slow, started)
    except subprocess.TimeoutExpired:
        # Don't leave claude (or an npm/node it started) running in the background.
        os_helper.kill_process_tree(process)
        process.communicate()   # collect it so it doesn't become a "zombie" process
        raise
    return parse_output(out, err, process.returncode)


def _wait_for(process, prompt: str, timeout: float, on_slow, started: float):
    """Send the prompt and wait for claude to finish; say "Let me check" if it's slow."""
    if on_slow is None:
        return process.communicate(prompt, timeout=timeout)
    try:
        return process.communicate(prompt, timeout=LET_ME_CHECK_AFTER)
    except subprocess.TimeoutExpired:
        on_slow()
    # Keep waiting for the rest of the time. The prompt has already been
    # sent, so this second communicate() must not send it again.
    time_left = max(1, timeout - (time.monotonic() - started))
    return process.communicate(timeout=time_left)


def parse_output(out: str, err: str, returncode: int) -> dict:
    """Turn claude's JSON output into a dict, or raise ClaudeFailed."""
    try:
        data = json.loads(out)
    except ValueError:
        problem = (err or out).strip()[-500:]
        raise ClaudeFailed(f"exit code {returncode}, no JSON: {problem}", got_json=False)

    if data.get("is_error") or data.get("subtype") != "success":
        raise ClaudeFailed(f"{data.get('subtype')}: {str(data.get('result'))[:500]}", got_json=True)
    return data


def clean_for_speech(text: str) -> str:
    """Remove markdown and links that the voice would read out as symbols."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)   # [words](url) -> words
    text = re.sub(r"https?://\S+", "", text)               # bare links
    text = re.sub(r"[*_`#>]+", "", text)                    # bold, code, headings, quotes
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)     # list bullets
    return re.sub(r"\s+", " ", text).strip()


# ---------- ask mode ----------

# The last chat, so a follow-up like "what about its price?" knows what "it" is.
_session = {"id": None, "time": 0.0}


def _recent_session_id():
    """The last chat's id if it was used less than FOLLOW_UP_WINDOW seconds ago."""
    if _session["id"] and time.monotonic() - _session["time"] < FOLLOW_UP_WINDOW:
        return _session["id"]
    return None


def _remember_session(session_id) -> None:
    _session["id"] = session_id
    _session["time"] = time.monotonic()


def _ask_cwd() -> Path:
    # Claude stores chats per folder, so --resume only finds a chat if we
    # always start from the same folder. research_dir is a fixed folder of
    # our own (not the Jarvis code folder, whose CLAUDE.md is for coding).
    return load_config()["research_dir"]


def _ask_once(question: str, title: str, session_id, on_slow) -> dict:
    args = list(ASK_ARGS)
    if session_id:
        args += ["--resume", session_id]
    prompt = ASK_PROMPT.format(title=title, question=question,
                               project_rule=_project_rule(title))
    return run_claude(args, prompt, _ask_cwd(), ASK_TIMEOUT, on_slow)


def _project_rule(title: str) -> str:
    """The part of the ask prompt that depends on whether there's an active project."""
    folder = active_project()
    if folder is None:
        return PROJECT_RULE_NONE.format(title=title)
    return PROJECT_RULE_ACTIVE.format(project=_spoken_name(folder))


def ask(question: str, on_slow=None) -> str:
    """
    Ask Claude a question and return a short answer to speak. Never raises.
    on_slow(): called once if the answer takes more than 3 seconds
    (main.py passes a function that says "Let me check").
    """
    title = load_config()["user_title"]
    session_id = _recent_session_id()
    try:
        try:
            data = _ask_once(question, title, session_id, on_slow)
        except ClaudeFailed as error:
            # A chat that can't be resumed (deleted, expired) gives a plain
            # error instead of JSON. Then just start a new chat.
            if session_id is None or error.got_json:
                raise
            log.warning("could not resume chat %s (%s), starting a new one", session_id, error)
            data = _ask_once(question, title, None, on_slow=None)
    except ClaudeNotFound:
        log.error("'claude' was not found on the PATH")
        return f"Sorry {title}, I can't find Claude Code on this computer."
    except subprocess.TimeoutExpired:
        log.warning("claude took longer than %s s for: %r", ASK_TIMEOUT, question)
        return f"Sorry {title}, that took too long."
    except Exception:
        log.exception("ask failed for: %r", question)
        return f"Sorry {title}, that didn't work."

    _remember_session(data.get("session_id"))
    raw = str(data.get("result") or "")
    answer = clean_for_speech(raw)
    # Look for the token in the RAW text: clean_for_speech removes "_" (markdown).
    if ROUTE_TOKEN in raw:
        # Claude decided this is a change to the active project: send the
        # user's own words to build mode, as if they'd said "in the project ...".
        if active_project() is not None:
            log.info("ask() routed to build mode: %r", question)
            return build_follow_up(question, title)
        return f"Say build, then what you want, {title}."
    if not answer:
        return f"Sorry {title}, I didn't get an answer."
    return answer


# ---------- research mode ----------

# Running background jobs: job number -> {"topic": ..., "started": datetime}.
# Used by the main thread AND the research threads, so it has a lock.
_jobs = {}
_jobs_lock = threading.Lock()
_next_job = [1]   # a list so functions can change it without 'global'


def slugify(topic: str) -> str:
    """'Quantum Computing in 2027!' -> 'quantum-computing-in-2027' (safe for file names)."""
    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
    return slug[:50].strip("-") or "report"


def report_path(topic: str, folder: Path, today=None) -> Path:
    """<date>-<topic-slug>.md in folder, adding -2, -3... if that name is taken."""
    today = today or datetime.now()
    base = f"{today:%Y-%m-%d}-{slugify(topic)}"
    path = folder / f"{base}.md"
    number = 2
    while path.exists():
        path = folder / f"{base}-{number}.md"
        number += 1
    return path


def _summary_line(result: str) -> str:
    """The text after the last 'SPOKEN SUMMARY:' in Claude's final message (not cleaned)."""
    summary = ""
    for line in result.splitlines():
        # Claude sometimes makes it bold ("**SPOKEN SUMMARY:**"), so strip symbols first.
        plain = line.strip().lstrip("*_# ")
        if plain.upper().startswith(SUMMARY_MARKER):
            summary = plain[len(SUMMARY_MARKER):].strip(" *_")
    return summary


def spoken_summary(result: str) -> str:
    """Find the last 'SPOKEN SUMMARY: ...' line in Claude's final message."""
    return clean_for_speech(_summary_line(result))


def research(topic: str, title: str) -> str:
    """Start researching topic in a background thread. Returns what to say right now."""
    topic = topic.strip(" .,:")
    if not topic:
        return f"What should I research, {title}?"
    with _jobs_lock:
        job_id = _next_job[0]
        _next_job[0] += 1
        _jobs[job_id] = {"topic": topic, "started": datetime.now()}
    thread = threading.Thread(target=_research_job, args=(job_id, topic, title),
                              daemon=True, name=f"research-{job_id}")
    thread.start()
    return f"On it, {title}. I'll research {topic} in the background and tell you when the report is ready."


def _research_job(job_id: int, topic: str, title: str) -> None:
    """Runs in a background thread. Never raises: an error here would be lost."""
    try:
        message = _do_research(topic, title)
    except Exception:
        log.exception("research job failed: %r", topic)
        message = f"Sorry {title}, the research on {topic} didn't work."
    finally:
        with _jobs_lock:
            _jobs.pop(job_id, None)
    _announce(message)


def _do_research(topic: str, title: str) -> str:
    """Run the research and return the sentence(s) to announce when it's done."""
    folder = load_config()["research_dir"]
    path = report_path(topic, folder)
    prompt = RESEARCH_PROMPT.format(topic=topic, filename=path.name)
    try:
        data = run_claude(RESEARCH_ARGS, prompt, folder, RESEARCH_TIMEOUT)
    except ClaudeNotFound:
        return f"Sorry {title}, I can't find Claude Code on this computer."
    except subprocess.TimeoutExpired:
        return f"Sorry {title}, the research on {topic} took too long, so I stopped it."

    if not path.exists():
        log.warning("research finished but %s was not written", path)
        return f"Sorry {title}, the research on {topic} finished, but the report wasn't saved."

    log.info("research report saved: %s", path)
    summary = spoken_summary(str(data.get("result") or ""))
    return f"{title.capitalize()}, your research on {topic} is done. {summary} The report is saved in your research folder."


def _announce(message: str) -> None:
    """
    Called from the research and build threads. They don't speak themselves:
    the main thread says it at the next quiet moment (with a desktop notification),
    so it can't talk over the briefing or get recorded as a command.
    """
    announcements.add(message)


def describe_jobs(title: str) -> str:
    """Answer "what are you working on?"."""
    with _jobs_lock:
        jobs = list(_jobs.values())
    building = _is_building()
    if not jobs and not building:
        return f"Nothing in the background right now, {title}."

    sentences = []
    if building:
        sentences.append(f"I'm building {_build['project'].replace('-', ' ')}, {title}.")
    if jobs:
        parts = []
        for job in jobs:
            minutes = int((datetime.now() - job["started"]).total_seconds() // 60)
            parts.append(f"{job['topic']}, started {_minutes_ago(minutes)}")
        sentences.append(f"I'm researching {'; and '.join(parts)}, {title}.")
    return " ".join(sentences)


def job_lines() -> list[str]:
    """
    For the HUD's bottom strip: one short line per running background job,
    e.g. ["Building todo-app... 2 min", "Researching solar panels... just started"].
    """
    lines = []
    with _build_lock:
        build = dict(_build)
    if build["status"] == "running":
        lines.append(f"Building {build['project']}... {_short_time(time.monotonic() - build['started'])}")
    with _jobs_lock:
        jobs = list(_jobs.values())
    for job in jobs:
        seconds = (datetime.now() - job["started"]).total_seconds()
        lines.append(f"Researching {job['topic']}... {_short_time(seconds)}")
    return lines


def _short_time(seconds: float) -> str:
    if seconds < 60:
        return "just started"
    return f"{int(seconds // 60)} min"


def _minutes_ago(minutes: int) -> str:
    if minutes < 1:
        return "just now"
    if minutes == 1:
        return "a minute ago"
    return f"{minutes} minutes ago"


def latest_report(folder: Path):
    """The most recently changed .md file in folder, or None."""
    reports = list(folder.glob("*.md"))
    if not reports:
        return None
    return max(reports, key=lambda p: p.stat().st_mtime)


def open_last_report(title: str) -> str:
    """Answer "open my last report"."""
    path = latest_report(load_config()["research_dir"])
    if path is None:
        return f"You don't have any research reports yet, {title}."
    if not os_helper.open_file(path):
        return f"Sorry {title}, I couldn't open the report."
    # "2026-12-14-quantum-computing" -> "quantum computing"
    name = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", path.stem).replace("-", " ")
    return f"Opening your report on {name}, {title}."


# ---------- build mode ----------
#
# Builds happen in projects_dir/<name>, one at a time, in a background thread.
# The first build in a folder starts a new Claude chat; follow-ups use -c
# ("continue the most recent chat in this folder"), so Claude remembers it.
#
# Safety, in layers:
#  1. Bash is limited to the commands in BUILD_TOOLS. Anything else (curl,
#     rm, ...) is refused, and we tell the user what was refused.
#  2. Claude's own Write/Edit tools may only touch the project folder
#     (acceptEdits + blockWritesOutsideWorkingDirectories).
#  3. Ubuntu only: the allowed commands run inside Claude Code's sandbox
#     (bubblewrap). python/node/npm can run ANY code, so layer 1 alone can't
#     stop "python -c 'delete my home folder'"; the sandbox can: outside the
#     project folder (and a temp folder) the disk is read-only, and the
#     network only reaches the npm and pip package servers. See BUILD_SANDBOX.
#     If it can't start (or build_sandbox is false in config.yaml), see
#     _choose_build_mode(): you must say "confirm build without sandbox".
#  Windows has no Claude Code sandbox, so there it's layer 1 (and acceptEdits) only.

BUILD_TIMEOUT = 30 * 60    # stop a build after 30 minutes

# python3/pip3 as well as python/pip: Ubuntu has only python3 and pip3.
BUILD_TOOLS = ["Bash(npm *)", "Bash(npx *)", "Bash(pip *)", "Bash(pip3 *)",
               "Bash(python *)", "Bash(python3 *)", "Bash(node *)", "Bash(git *)"]
BUILD_SYSTEM_PROMPT = (
    "You are driven by voice. Work only inside the current folder. "
    "Never delete or change anything outside it. "
    "Your final message must end with one line that starts with \"SPOKEN SUMMARY:\" and then "
    "ONE short plain sentence telling the user how to see or use the result, for example "
    "\"Open index.html to see it.\" It is read aloud, so: no URLs, no shell commands, "
    "no keyboard shortcuts, no questions, and no offers like \"if you meant something else\".")

# Sentences that sound bad read aloud or invite a conversation; never spoken.
UNSPEAKABLE = re.compile(
    r"://|localhost|`|ctrl\+|\b(?:python3?|npm|npx|node|pip3?|cd|xdg-open) [-\w.]"
    r"|\bif you (?:meant|want|wanted|prefer|'d)|\btell me\b|\blet me know\b", re.I)
BUILD_ARGS = ["--permission-mode", "acceptEdits", "--allowedTools", *BUILD_TOOLS,
              "--append-system-prompt", BUILD_SYSTEM_PROMPT]

# Claude Code settings for builds on Ubuntu (passed with --settings).
BUILD_SANDBOX = {
    "sandbox": {
        "enabled": True,
        # If the sandbox can't start, refuse to run commands instead of
        # quietly running them unsandboxed (the default).
        "failIfUnavailable": True,
        # Don't let Claude retry a blocked command outside the sandbox.
        "allowUnsandboxedCommands": False,
        # Package servers only. Everything else is refused.
        "network": {"allowedDomains": ["registry.npmjs.org", "pypi.org", "files.pythonhosted.org"]},
    },
    # Write/Edit aren't sandboxed (Claude runs them itself): keep them in the folder too.
    "permissions": {"blockWritesOutsideWorkingDirectories": True},
}

# npm and pip normally cache downloads in ~/.npm and ~/.cache/pip, which the
# sandbox makes read-only. Point them inside the project so all writes stay there.
CACHE_FOLDER = ".jarvis-cache"


def _sandbox_env(folder: Path) -> dict:
    return {"npm_config_cache": str(folder / CACHE_FOLDER / "npm"),
            "PIP_CACHE_DIR": str(folder / CACHE_FOLDER / "pip")}


# How a build runs (see _choose_build_mode):
#   "sandbox"     Ubuntu, in the sandbox (all of BUILD_SANDBOX)
#   "unsandboxed" Ubuntu without the sandbox: only the Write/Edit folder rule
#   "plain"       Windows: no extra settings, the same as before the sandbox existed
def _build_settings(mode: str):
    if mode == "sandbox":
        return BUILD_SANDBOX
    if mode == "unsandboxed":
        return {"permissions": BUILD_SANDBOX["permissions"]}
    return None

# Why the sandbox can't start, for the spoken question.
SANDBOX_PROBLEM = {
    "missing": "bubblewrap and socat aren't installed",
    "blocked": "Ubuntu's security settings stop it from starting",
}

# Words left out of a project's folder name, so the words that say WHAT it is
# are kept: "build a python script that prints the first 10 fibonacci numbers"
# -> "python-script-fibonacci-numbers".
NAME_FILLER = {"build", "create", "make", "a", "an", "the", "me", "my", "for", "with", "using",
               "that", "which", "who", "to", "of", "in", "on", "and", "it", "can", "will", "lets",
               "simple", "small", "basic", "little", "new", "quick", "some", "first", "last", "all",
               "print", "prints", "show", "shows", "does", "do", "is", "are"}

# The current (or last) build. Changed by the build thread and the main thread, so it has a lock.
_build = {"project": None, "status": None, "started": None, "finished": None,
          "process": None, "cancelled": False}
_build_lock = threading.Lock()


# Languages and frameworks: left off the END of a folder name, because they
# say how it's built, not what it is ("todo list website html css" -> "todo-list-website").
# At the start they stay: "python script ..." is a fine name.
TECH_WORDS = {"html", "css", "javascript", "js", "typescript", "ts", "python", "react", "vue",
              "angular", "svelte", "node", "nodejs", "express", "flask", "django", "fastapi",
              "java", "c", "cpp", "rust", "go", "sql", "sqlite", "tailwind", "bootstrap", "vanilla"}


def _drop_tech_at_end(words: list[str]) -> list[str]:
    while words and words[-1] in TECH_WORDS:
        words = words[:-1]
    return words


def project_name(request: str) -> str:
    """Turn "build a to-do list website with HTML, CSS and JavaScript" into "todo-list-website"."""
    request = request.lower()
    # "to-do" (or Whisper's "to do list") is one word. Without this, "to" and
    # "do" are both filler words and the name loses its most important part.
    request = re.sub(r"\bto-do\b|\bto do(?= (?:list|app|website|site|manager|tracker))", "todo", request)
    # Only the first part names the project: in "build X, then run it", skip "then run it".
    request = re.split(r",| then ", request)[0]
    words = re.findall(r"[a-z0-9]+", request)
    keep = [w for w in words if w not in NAME_FILLER and not w.isdigit()]
    keep = _drop_tech_at_end(keep)
    # Cutting to 4 words can leave tech words at the new end, so drop them again.
    keep = _drop_tech_at_end(keep[:4])
    return slugify(" ".join(keep))


def _projects_dir() -> Path:
    return load_config()["projects_dir"]


def _new_project_folder(request: str) -> Path:
    """projects_dir/<name>, adding -2, -3... if that folder already exists."""
    base = project_name(request)
    folder = _projects_dir() / base
    number = 2
    while folder.exists():
        folder = _projects_dir() / f"{base}-{number}"
        number += 1
    return folder


def _git_init(folder: Path) -> None:
    """Start a git repository, so every change Claude makes can be seen and undone."""
    # Keep the npm/pip download caches out of git.
    (folder / ".gitignore").write_text(f"{CACHE_FOLDER}/\n", encoding="utf-8")
    git = shutil.which("git")
    if git is None:
        log.warning("git is not installed; %s is not a git repository", folder)
        return
    subprocess.run([git, "init", "-q"], cwd=folder, capture_output=True, timeout=30)


def active_project():
    """The active project's folder, or None if there isn't one (or it was deleted)."""
    name = read_state().get("active_project")
    if not name:
        return None
    folder = _projects_dir() / name
    return folder if folder.is_dir() else None


def _set_active_project(folder: Path) -> None:
    state = read_state()
    state["active_project"] = folder.name
    write_state(state)


def _is_building() -> bool:
    with _build_lock:
        return _build["status"] == "running"


def _busy_reply(title: str) -> str:
    return (f"I'm still building {_build['project']}, {title}. "
            "Say cancel the build if you want to stop it.")


def _choose_build_mode(title: str):
    """
    Decide how this one build runs: "sandbox", "unsandboxed" or "plain"
    (see _build_settings). Returns None if the user didn't confirm.
    """
    if not os_helper.claude_sandbox_exists():
        return "plain"                     # Windows: no sandbox exists
    if not load_config()["build_sandbox"]:
        # Turned off on purpose: don't run the sandbox check, and only note
        # it in the log file (not a warning in the terminal on every build).
        log.info("build_sandbox is off in config.yaml: building without the sandbox")
        return "unsandboxed"
    status = os_helper.claude_sandbox()
    if status == "ready":
        return "sandbox"

    # The sandbox should be used but can't start. Ask, for this build only;
    # the next build checks (and asks) again.
    reason = f"{title.capitalize()}, the sandbox can't start, because {SANDBOX_PROBLEM[status]}."
    if confirm.confirmed("build_unsandboxed", reason=reason):
        log.warning("user confirmed one build without the sandbox (%s)", status)
        return "unsandboxed"
    return None


def _not_confirmed_reply(title: str) -> str:
    return f"Okay {title}, I won't build without the sandbox."


def build_new(request: str, title: str) -> str:
    """ "build a todo app with react": make a new project folder and build it in the background."""
    if _is_building():
        return _busy_reply(title)
    mode = _choose_build_mode(title)
    if mode is None:
        return _not_confirmed_reply(title)
    folder = _new_project_folder(request)
    folder.mkdir(parents=True)
    _git_init(folder)
    _set_active_project(folder)
    _start_build(folder, request, title, continue_chat=False, mode=mode)
    return f"On it, {title}. I'm building {folder.name.replace('-', ' ')} in the background."


def build_follow_up(instruction: str, title: str) -> str:
    """ "add dark mode to the project": more work on the active project, same Claude chat."""
    folder = active_project()
    if folder is None:
        return f"There's no active project, {title}. Say build, then what you want."
    if _is_building():
        return _busy_reply(title)
    mode = _choose_build_mode(title)
    if mode is None:
        return _not_confirmed_reply(title)
    _start_build(folder, instruction, title, continue_chat=True, mode=mode)
    return f"Working on {folder.name.replace('-', ' ')}, {title}."


def _start_build(folder: Path, instruction: str, title: str, continue_chat: bool, mode: str) -> None:
    with _build_lock:
        _build.update(project=folder.name, status="running", started=time.monotonic(),
                      finished=None, process=None, cancelled=False)
    thread = threading.Thread(target=_build_job,
                              args=(folder, instruction, title, continue_chat, mode),
                              daemon=True, name="build")
    thread.start()


def _remember_build_process(process) -> None:
    """Called by run_claude as soon as claude starts."""
    with _build_lock:
        _build["process"] = process
        cancelled = _build["cancelled"]
    if cancelled:
        # "cancel the build" came before claude had even started.
        os_helper.kill_process_tree(process)


def _build_job(folder: Path, instruction: str, title: str, continue_chat: bool, mode: str) -> None:
    """Runs in the background thread. Never raises: an error here would be lost."""
    try:
        status, message = _do_build(folder, instruction, title, continue_chat, mode)
    except Exception:
        log.exception("build failed in %s", folder)
        status, message = "failed", f"Sorry {title}, the {_spoken_name(folder)} build failed."

    with _build_lock:
        if _build["cancelled"]:
            status, message = "cancelled", None    # "Build cancelled" was already said
        _build.update(status=status, finished=time.monotonic(), process=None)
    if message:
        _announce(message)


def _do_build(folder: Path, instruction: str, title: str, continue_chat: bool, mode: str):
    """Run Claude in the project folder. Returns (status, what to announce)."""
    args = list(BUILD_ARGS)
    if continue_chat:
        args = ["-c"] + args
    settings = _build_settings(mode)
    if settings is not None:
        args += ["--settings", json.dumps(settings)]
    env = None
    if mode == "sandbox":
        env = _sandbox_env(folder)
    name = _spoken_name(folder)
    try:
        data = run_claude(args, instruction, folder, BUILD_TIMEOUT,
                          on_start=_remember_build_process, extra_env=env)
    except ClaudeNotFound:
        return "failed", f"Sorry {title}, I can't find Claude Code on this computer."
    except subprocess.TimeoutExpired:
        return "failed", f"Sorry {title}, the {name} build took over 30 minutes, so I stopped it."
    except ClaudeFailed:
        with _build_lock:
            if _build["cancelled"]:
                return "cancelled", None   # we killed it ourselves: not an error
        raise

    log.info("build finished in %s: %s", folder, data.get("result"))
    # Two sentences at most: "The todo list website is done, sir. Open index.html to see it."
    summary = build_summary(str(data.get("result") or "")) or "Say open the project to see it."
    message = f"The {name} is done, {title}. {summary}"
    blocked = denied_commands(data)
    if blocked:
        log.warning("build in %s was refused these: %s", folder, blocked)
        message += " " + describe_blocked(blocked)
    return "done", message


def _spoken_name(folder: Path) -> str:
    return folder.name.replace("-", " ")


def build_summary(result: str) -> str:
    """
    The one sentence to speak after a build: Claude's "SPOKEN SUMMARY:" line
    (or, if it forgot, its last paragraph), without links, commands or offers.
    Returns "" if nothing suitable is left.
    """
    text = _summary_line(result)
    if not text:
        paragraphs = [p for p in result.split("\n\n") if p.strip()]
        text = paragraphs[-1] if paragraphs else ""
    # Check the RAW sentences: clean_for_speech removes the backticks and links
    # that tell us a sentence was a command or a URL.
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if UNSPEAKABLE.search(sentence):
            continue
        sentence = clean_for_speech(sentence)
        if re.search(r"[a-z]", sentence, re.I):
            return sentence
    return ""


def denied_commands(data: dict) -> list[str]:
    """
    What Claude asked to run but wasn't allowed to. The JSON lists them as
    "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "curl ..."}}].
    """
    blocked = []
    for denial in data.get("permission_denials") or []:
        tool = denial.get("tool_name", "a tool")
        details = denial.get("tool_input") or {}
        if tool == "Bash" and details.get("command"):
            text = details["command"]
        elif details.get("file_path"):
            text = f"{tool} on {details['file_path']}"
        else:
            text = tool
        if text not in blocked:      # the same command may be tried twice
            blocked.append(text)
    return blocked


def describe_blocked(blocked: list[str]) -> str:
    """One or two sentences telling the user what to run themselves."""
    if len(blocked) == 1:
        return f"I wasn't allowed to run {blocked[0]}, so please run it yourself."
    return (f"I wasn't allowed to run {len(blocked)} commands, starting with {blocked[0]}. "
            "They're all listed in the Jarvis log.")


def build_status(title: str) -> str:
    """Answer "how is the build going?"."""
    with _build_lock:
        build = dict(_build)
    if build["status"] is None:
        return f"I haven't built anything yet, {title}."
    end = build["finished"] or time.monotonic()
    took = _describe_seconds(end - build["started"])
    name = build["project"].replace("-", " ")
    if build["status"] == "running":
        return f"Still building {name}, {title}. It's been {took}."
    # status is "done", "failed" or "cancelled"
    words = {"done": "finished", "failed": "failed", "cancelled": "was cancelled"}
    return f"The {name} build {words[build['status']]} after {took}, {title}."


def _describe_seconds(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} seconds"
    minutes = seconds // 60
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def cancel_build(title: str) -> str:
    """Answer "cancel the build": stop Claude and everything it started."""
    with _build_lock:
        if _build["status"] != "running":
            return f"There's no build running, {title}."
        _build["cancelled"] = True
        process = _build["process"]
    if process is not None:
        os_helper.kill_process_tree(process)
    # (If claude hadn't started yet, _remember_build_process stops it.)
    return f"Build cancelled, {title}."


def open_project(title: str) -> str:
    """Answer "open the project": the active project in VS Code."""
    folder = active_project()
    if folder is None:
        return f"There's no active project, {title}."
    if not os_helper.open_in_vscode(folder):
        return f"Sorry {title}, I couldn't find VS Code on this computer."
    return f"Opening {_spoken_name(folder)} in VS Code, {title}."


def rename_project(new_name: str, title: str) -> str:
    """Answer "rename the project to X": rename the folder and remember the new name."""
    folder = active_project()
    if folder is None:
        return f"There's no active project, {title}."
    if _is_building():
        return f"I can't rename it while it's building, {title}. Wait for the build or cancel it."
    slug = slugify(new_name)
    target = folder.parent / slug
    if target == folder:
        return f"It's already called {_spoken_name(folder)}, {title}."
    if target.exists():
        return f"There's already a project called {_spoken_name(target)}, {title}."
    folder.rename(target)
    _set_active_project(target)
    # Remember it for "undo rename": Whisper may have misheard the new name.
    _last_rename.update(old=folder.name, new=target.name, time=time.monotonic())
    # (Claude Code keeps its chats per folder, so the next follow-up starts a
    # new chat. Claude can still read every file, so nothing is lost.)
    log.info("renamed project %s -> %s", folder, target)
    return (f"Renaming the project to {_spoken_name(target)}, {title}. "
            "If I misheard, say undo rename.")


UNDO_RENAME_SECONDS = 2 * 60
_last_rename = {"old": None, "new": None, "time": 0.0}


def undo_rename(title: str) -> str:
    """Answer "undo rename": put the last rename back, if it was in the last 2 minutes."""
    old, new = _last_rename["old"], _last_rename["new"]
    too_late = time.monotonic() - _last_rename["time"] > UNDO_RENAME_SECONDS
    if old is None or too_late:
        return f"There's no rename to undo, {title}."
    if _is_building():
        return f"I can't rename it while it's building, {title}. Wait for the build or cancel it."
    current = _projects_dir() / new
    previous = _projects_dir() / old
    if not current.is_dir() or previous.exists():
        return f"Sorry {title}, I can't undo that rename any more."
    current.rename(previous)
    _set_active_project(previous)
    _last_rename.update(old=None, new=None, time=0.0)    # one undo only
    log.info("undid rename %s -> %s", current, previous)
    return f"Undone. It's called {_spoken_name(previous)} again, {title}."


def delete_project(title: str) -> str:
    """Answer "delete the project": only after "confirm delete project"."""
    folder = active_project()
    if folder is None:
        return f"There's no active project, {title}."
    if _is_building():
        return f"I can't delete it while it's building, {title}. Cancel the build first."
    # Safety net: only ever delete a folder directly inside projects_dir.
    if folder.resolve().parent != _projects_dir().resolve():
        log.error("refusing to delete %s: not directly inside projects_dir", folder)
        return f"Sorry {title}, that didn't work."
    reason = f"This deletes {_spoken_name(folder)} and all its files."
    if not confirm.confirmed("delete_project", reason=reason):
        return f"Okay {title}, I kept it."
    os_helper.delete_folder(folder)
    state = read_state()
    state.pop("active_project", None)
    write_state(state)
    log.info("deleted project %s", folder)
    return f"Deleted {_spoken_name(folder)}, {title}."


def change_follow_up(text: str, title: str):
    """
    "make it dark", "fix the website", "remove the login button from the app":
    a build follow-up, but ONLY if there is an active project. Returns None
    otherwise, so the router keeps looking (and it goes to ask()).
    """
    if active_project() is None:
        return None
    return build_follow_up(text, title)


def switch_project(spoken: str, title: str) -> str:
    """Answer "switch to project todo app"."""
    folders = [f for f in _projects_dir().iterdir() if f.is_dir()]
    wanted = slugify(spoken)
    match = next((f for f in folders if f.name == wanted), None)
    if match is None:
        # Whisper may hear the name slightly differently: pick the closest one.
        close = difflib.get_close_matches(wanted, [f.name for f in folders], n=1, cutoff=0.6)
        match = _projects_dir() / close[0] if close else None
    if match is None:
        return f"I couldn't find a project called {spoken}, {title}."
    if _is_building():
        return _busy_reply(title)
    _set_active_project(match)
    return f"Switched to {_spoken_name(match)}, {title}."
