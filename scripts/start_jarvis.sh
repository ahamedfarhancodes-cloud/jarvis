#!/bin/sh
# start_jarvis.sh - starts Jarvis at login on Ubuntu.
# ~/.config/autostart/jarvis.desktop runs this (scripts/install_ubuntu.sh sets that up).
#
# It waits 10 seconds so the desktop, sound and network are ready, then runs Jarvis
# with ALL its output in ~/Jarvis/startup.log. With no terminal there's nowhere else
# for an error to go, so if Jarvis doesn't start, look in that file first.
# (Run it by hand with JARVIS_START_DELAY=0 to skip the wait.)

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$HOME/Jarvis/startup.log"
mkdir -p "$HOME/Jarvis"

# A new log each login (">"), so it shows only this start and never grows forever.
echo "=== start_jarvis.sh at $(date '+%Y-%m-%d %H:%M:%S'), project: $PROJECT_DIR ===" > "$LOG"

sleep "${JARVIS_START_DELAY:-10}"

cd "$PROJECT_DIR" || { echo "Can't open the project folder $PROJECT_DIR" >> "$LOG"; exit 1; }
if [ ! -x .venv/bin/python ]; then
    echo "No .venv found in $PROJECT_DIR: run scripts/install_ubuntu.sh first." >> "$LOG"
    exit 1
fi
# exec: the shell is replaced by Jarvis (no extra process left waiting).
exec .venv/bin/python -m jarvis.main >> "$LOG" 2>&1
