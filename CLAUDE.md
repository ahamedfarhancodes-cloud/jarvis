# Jarvis — project rules

Jarvis is a Python voice assistant that runs on **Ubuntu and Windows 10**.
The owner is a first-year CSE student: keep code simple, commented, and easy to follow.
Every session must follow the rules below.

## Platform
- Jarvis must run on both Ubuntu and Windows 10. Never assume one OS.
- Every OS-specific call (shutdown, restart, log out, opening apps/files, paths that differ)
  lives in `jarvis/os_helper.py`, with **both** a Windows and a Linux branch.
  Other modules call those helpers; they never check the OS themselves.
- Use `pathlib.Path` and `Path.expanduser()` for paths, never hard-coded `/` or `\`.

## Pipeline
1. **Wake word**: "hey jarvis" via `openwakeword`, using the ONNX models (`inference_framework="onnx"`).
2. **Speech to text**: `faster-whisper` (model name from `config.yaml`, default `base.en`).
3. **Router** (`router.py`): tries fast local regex commands first (time, notes, open app, volume, etc.).
   Anything it doesn't match goes to Claude Code via `claude -p` (`claude_bridge.py`),
   using the owner's Pro login. No API key, no `anthropic` SDK.
4. **Voice** (`speech.py`): `edge-tts` with voice `en-GB-RyanNeural`; `pyttsx3` is the offline fallback.
   Audio is decoded with `miniaudio` and played through a `sounddevice` output stream, so playback
   can be stopped mid-sentence and its loudness drives the HUD.
5. **HUD** (`jarvis/hud/`): `hud.html` shown by pywebview in its own process (`hud.py`);
   `panels.py` feeds its panels. Jarvis must keep working by voice if the HUD is closed or fails.

## Claude modes (claude_bridge.py)
- **ask**: short spoken answer; web search is allowed.
- **research**: writes a saved report into `research_dir`, then speaks a short summary.
- **build**: writes code, only inside `projects_dir`.

## Safety
- Shutdown, restart, log out and deleting files require the user to say the exact phrase
  **"confirm <action>"** (e.g. "confirm shutdown") — handled by `confirm.py`.
- Build mode runs only inside `projects_dir` (set it as the working directory and refuse paths outside it).
- On Ubuntu, build mode runs in Claude Code's sandbox when `build_sandbox` is true (the default).
  If the sandbox can't start, a build runs without it only after "confirm build without sandbox",
  and only for that one build.
- **Never** use `--dangerously-skip-permissions` or `--permission-mode bypassPermissions`.
  Grant only the specific tools a mode needs with `--allowedTools`.

## Errors
- Jarvis must never crash. Catch errors, say one short sentence (e.g. "Sorry sir, that didn't work."),
  and log the full details (traceback) to `~/Jarvis/jarvis.log` via `jarvis/logger.py`.

## Spoken replies
- Local command replies (router skills): at most 2 sentences.
- Claude ask-mode answers: at most 3 short sentences.
- The news briefing and research summaries may be longer.
- Address the user with `user_title` from config (default "sir").

## Code style
- Small functions, plain Python, comments explaining *why*. No clever one-liners.
- Settings come from `config.yaml` via `jarvis/config.py`; don't hard-code paths or names.
- Tests live in `tests/` and run with `pytest`. Helper scripts live in `scripts/`.
