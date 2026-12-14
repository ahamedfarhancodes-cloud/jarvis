#!/usr/bin/env bash
# install_ubuntu.sh - set Jarvis up on Ubuntu and make it start when you log in.
#
#   bash scripts/install_ubuntu.sh
#
# Safe to run again (e.g. after pulling new code): it reuses what's already there.
#   1. creates .venv (if missing) and installs requirements.txt into it
#   2. makes config.local.yaml (if missing) and saves claude's full path in it,
#      because at login Jarvis may start with a shorter PATH than your terminal
#   3. writes ~/.config/autostart/jarvis.desktop, which runs scripts/start_jarvis.sh
#      (Jarvis starts 10 seconds after login; output in ~/Jarvis/startup.log)
# Use another Python with:  PYTHON=python3.12 bash scripts/install_ubuntu.sh

set -euo pipefail    # stop at the first error instead of carrying on half-done

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
cd "$PROJECT_DIR"
echo "Setting up Jarvis in $PROJECT_DIR"

# ---- 1. virtual environment and packages ----
if [ ! -x .venv/bin/python ]; then
    echo "Creating .venv with $PYTHON ..."
    if ! "$PYTHON" -m venv .venv; then
        echo "Could not create the venv. Try:  sudo apt install python3-venv" >&2
        exit 1
    fi
fi
echo "Installing packages (this can take a few minutes the first time) ..."
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

# ---- 2. personal settings and claude's path ----
if [ ! -f config.local.yaml ]; then
    cp config.local.example.yaml config.local.yaml
    echo "Made config.local.yaml: edit it to set your title and Whisper words."
fi
CLAUDE_PATH="$(command -v claude || true)"
if [ -n "$CLAUDE_PATH" ]; then
    if grep -q '^claude_path:' config.local.yaml; then
        sed -i "s|^claude_path:.*|claude_path: \"$CLAUDE_PATH\"|" config.local.yaml
    else
        printf '\n# Filled in by scripts/install_ubuntu.sh: at login, claude may not be on the PATH.\nclaude_path: "%s"\n' \
            "$CLAUDE_PATH" >> config.local.yaml
    fi
    echo "Claude Code: $CLAUDE_PATH (saved in config.local.yaml)"
else
    echo "WARNING: 'claude' wasn't found. Install Claude Code and log in, then run this again," >&2
    echo "         or set claude_path in config.local.yaml by hand." >&2
fi

# ---- optional system programs ----
MISSING=""
for program in playerctl gnome-screenshot; do
    command -v "$program" > /dev/null || MISSING="$MISSING $program"
done
if [ -n "$MISSING" ]; then
    echo "Optional (music keys, screenshot fallback):  sudo apt install$MISSING"
fi

# ---- 3. start at login ----
chmod +x scripts/start_jarvis.sh
AUTOSTART_DIR="$HOME/.config/autostart"
mkdir -p "$AUTOSTART_DIR"
cat > "$AUTOSTART_DIR/jarvis.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Jarvis
Comment=Voice assistant (starts 10 seconds after login; output in ~/Jarvis/startup.log)
Exec="$PROJECT_DIR/scripts/start_jarvis.sh"
Terminal=false
X-GNOME-Autostart-enabled=true
DESKTOP
echo "Jarvis will start 10 seconds after you log in ($AUTOSTART_DIR/jarvis.desktop)."
echo "To start it now without logging out:  JARVIS_START_DELAY=0 scripts/start_jarvis.sh &"
echo "If it doesn't start, check ~/Jarvis/startup.log and ~/Jarvis/jarvis.log."
