#!/usr/bin/env bash
# install_scheduler.sh — installs the AI Policy Monitor weekly launchd job
#
# What it does:
#   1. Writes a launchd plist to ~/Library/LaunchAgents/ with the correct
#      absolute path to this project directory baked in.
#   2. Loads it so it takes effect immediately (no reboot needed).
#
# The job fires at 09:00 every day.  run_monitor.sh skips the run if
# fetch_policies.py already succeeded this calendar week, so the effective
# cadence is once per week.  If your Mac is off on Monday it will catch up
# the next morning the machine is on.
#
# Usage:
#   bash install_scheduler.sh          # install / reinstall
#   bash install_scheduler.sh --remove # uninstall

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_LABEL="com.aimonitor.fetch"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_LABEL.plist"
LOG_DIR="$DIR/logs"

# ── remove mode ───────────────────────────────────────────────────────────────
if [ "${1:-}" = "--remove" ]; then
    launchctl unload "$PLIST_PATH" 2>/dev/null && echo "Job unloaded." || echo "(Job was not loaded.)"
    rm -f "$PLIST_PATH" && echo "Plist removed: $PLIST_PATH"
    echo "Scheduler uninstalled."
    exit 0
fi

# ── pre-flight checks ─────────────────────────────────────────────────────────
if [ ! -f "$DIR/run_monitor.sh" ]; then
    echo "ERROR: run_monitor.sh not found in $DIR"
    exit 1
fi

if [ ! -f "$DIR/fetch_policies.py" ]; then
    echo "ERROR: fetch_policies.py not found in $DIR"
    exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
mkdir -p "$LOG_DIR"
chmod +x "$DIR/run_monitor.sh"

# ── write plist ───────────────────────────────────────────────────────────────
cat > "$PLIST_PATH" << PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>

    <key>Label</key>
    <string>${PLIST_LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>${DIR}/run_monitor.sh</string>
    </array>

    <!--
        Fires at 09:00 every day.
        run_monitor.sh skips if this week's job is already done,
        so the net cadence is once per calendar week (ISO week starting Monday).
        This catches up naturally if the Mac was off on Monday morning.
    -->
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>9</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>

    <!-- Pipe launchd's own output to the same log directory -->
    <key>StandardOutPath</key>
    <string>${LOG_DIR}/launchd.log</string>
    <key>StandardErrorPath</key>
    <string>${LOG_DIR}/launchd.log</string>

    <!-- Do NOT run immediately when loaded -->
    <key>RunAtLoad</key>
    <false/>

</dict>
</plist>
PLIST

echo "Plist written to: $PLIST_PATH"

# ── load the job ──────────────────────────────────────────────────────────────
# Unload first in case a stale version is already registered.
launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl load "$PLIST_PATH"

echo ""
echo "Scheduler installed and active."
echo ""
echo "  Next run:  tomorrow at 09:00 (or this morning if it is before 09:00)"
echo "  Cadence:   once per week, first time the Mac is on at/after 09:00"
echo ""
echo "Useful commands:"
echo "  Check it's registered:  launchctl list | grep aimonitor"
echo "  Run it right now:       bash \"$DIR/run_monitor.sh\""
echo "  Tail the log:           tail -f \"$LOG_DIR/fetch.log\""
echo "  Uninstall:              bash \"$DIR/install_scheduler.sh\" --remove"
