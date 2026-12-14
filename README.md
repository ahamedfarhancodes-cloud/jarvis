# Jarvis

A voice assistant for **Ubuntu** and **Windows 10**. Say "hey Jarvis", then a command.
Quick local commands (time, notes, apps, volume, reminders...) run instantly; anything
else goes to Claude Code (`claude -p`) using your Claude Pro login.

## What you need first

- **Python 3.12 or newer**
  - Ubuntu: usually installed already. If creating the venv fails: `sudo apt install python3-venv`
  - Windows: install from python.org and tick **Add python.exe to PATH**
- **Claude Code**, installed and logged in: run `claude` once in a terminal and sign in.
- A microphone and speakers.

## Setup on Ubuntu

```bash
git clone <this repo> ~/jarvis
cd ~/jarvis
bash scripts/install_ubuntu.sh
```

The script:

1. creates `.venv` and installs `requirements.txt` into it,
2. creates `config.local.yaml` (your personal settings) and saves Claude Code's full path in it,
3. adds `~/.config/autostart/jarvis.desktop`, so Jarvis starts **10 seconds after you log in**.

Optional extras it may suggest: `sudo apt install playerctl gnome-screenshot`.

Start it now, without logging out:

```bash
JARVIS_START_DELAY=0 scripts/start_jarvis.sh &
```

## Setup on Windows 10

In PowerShell:

```powershell
git clone <this repo> $HOME\jarvis
cd $HOME\jarvis
powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
```

The script:

1. creates `.venv` and installs `requirements.txt` into it,
2. creates `config.local.yaml` and saves Claude Code's full path in it,
3. puts a **Jarvis** shortcut in your Startup folder (`shell:startup`). The shortcut runs
   `.venv\Scripts\pythonw.exe -m jarvis.main` from the project folder, so there's no console window.

Start it now: double-click the shortcut in `shell:startup` (press Win+R, type `shell:startup`).

## Running it by hand (to see what it's doing)

Stop the background copy first (say "quit"), then:

```bash
.venv/bin/python -m jarvis.main          # Ubuntu
.venv\Scripts\python.exe -m jarvis.main  # Windows
```

You'll see what Jarvis hears and says. Ctrl+C stops it.

## Your settings

| File | What's in it | In git? |
|---|---|---|
| `config.yaml` | shared defaults | yes |
| `config.local.yaml` | your title, Whisper words, `claude_path`, city... (wins over config.yaml) | no |
| `shortcuts.yaml` | your own links, files, folders and apps ("open dsa notes") | no |

Start from `config.local.example.yaml` and `shortcuts.example.yaml`. Changes to `shortcuts.yaml`
apply right away. For changes to the config files, say "restart yourself".

## Talking to Jarvis

Some examples (say "hey Jarvis" first):

- "What time is it?", "What's the weather?", "Brief me" (the news)
- "Open VS Code", "Open github.com", "Volume up", "Take a screenshot"
- "Take a note: revise trees", "Remind me at 5 pm to call mom", "List my reminders"
- "Open dsa notes", "List my shortcuts", "Read basic engineering notes", "Continue reading"
- "Research quantum computing", "Build a to-do app"
- Anything else: "Who won the match yesterday?" goes to Claude

Controlling Jarvis itself:

- **"Go to sleep"**: Jarvis ignores everything for 30 minutes (`sleep_minutes`) or until
  you say **"Hey Jarvis, wake up"**. Reminders wait until it wakes.
- **"Restart yourself"**: starts a fresh copy (picks up code and config changes).
- **"Quit"**: Jarvis exits. It starts again at your next login.

Only one Jarvis runs at a time. If you start a second one, it notices and exits at once.

Shutdown, restart, log out and deleting things need you to say **"confirm <action>"**.

## When something goes wrong

Jarvis started at login has no window, so check its two log files in `~/Jarvis`
(`%USERPROFILE%\Jarvis` on Windows):

- **`startup.log`**: everything Jarvis printed during this start, including crashes that happen
  before it can log anything else (a missing package, no `.venv`, a broken install).
  **Look here first if Jarvis doesn't start at all.**
- **`jarvis.log`**: the detailed log of what Jarvis did, with full error details.

Common problems:

- **Nothing happens at login.** Read `startup.log`. "No .venv found": run the install script
  again. "Jarvis is already running": a copy is already running (say "quit" to it first).
- **"I can't find Claude Code".** Run `which claude` (Ubuntu) or `Get-Command claude`
  (Windows) in a terminal, and put that path in `config.local.yaml` as `claude_path`.
  Running the install script again also does this.
- **It doesn't hear "hey Jarvis".** Try `scripts/test_wake.py`, and lower `wake_threshold`.
- **To see errors live**, run it by hand (see above).

## Removing autostart

- Ubuntu: `rm ~/.config/autostart/jarvis.desktop`
- Windows: delete `Jarvis` from `shell:startup`

## For developers

- Tests: `.venv/bin/python -m pytest` (they never touch your real files in `~/Jarvis`).
- Check that every package imports: `.venv/bin/python scripts/check_imports.py`.
- Project rules for Claude Code sessions are in `CLAUDE.md`.
