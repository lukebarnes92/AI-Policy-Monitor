#!/usr/bin/env bash
# run_monitor.sh — weekly wrapper for fetch_policies.py
#
# Designed for machines that are not always on.
# Called by launchd at 09:00 every day; the weekly gate below ensures
# fetch_policies.py runs at most once per calendar week (ISO week).
# If the Mac was off on Monday, it will catch up the next time it's on.

set -euo pipefail

# ── paths ─────────────────────────────────────────────────────────────────────
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$DIR/logs"
LOG_FILE="$LOG_DIR/fetch.log"
STAMP_FILE="$DIR/.last_run_week"   # stores the last ISO year-week we succeeded

mkdir -p "$LOG_DIR"

# ── weekly gate ───────────────────────────────────────────────────────────────
# date +%G-%V = ISO year + ISO week number, e.g. "2026-10"
CURRENT_WEEK="$(date +%G-%V)"

if [ -f "$STAMP_FILE" ] && [ "$(cat "$STAMP_FILE")" = "$CURRENT_WEEK" ]; then
    # Already ran successfully this calendar week — nothing to do.
    exit 0
fi

# ── log rotation ──────────────────────────────────────────────────────────────
# Archive the log once it exceeds 5 MB; keep at most 4 archives.
rotate_log() {
    local size
    size="$(stat -f%z "$LOG_FILE" 2>/dev/null || echo 0)"
    if [ "$size" -gt 5242880 ]; then
        mv "$LOG_FILE" "$LOG_DIR/fetch.$(date +%Y%m%d-%H%M%S).log"
        # Remove oldest archives beyond the 4 most recent
        ls -t "$LOG_DIR"/fetch.*.log 2>/dev/null | tail -n +5 | xargs rm -f 2>/dev/null || true
    fi
}

[ -f "$LOG_FILE" ] && rotate_log

{
    echo ""
    echo "════════════════════════════════════════════"
    echo "  AI Policy Monitor — run started"
    echo "  $(date)"
    echo "════════════════════════════════════════════"
} >> "$LOG_FILE"

# ── find Python ───────────────────────────────────────────────────────────────
# Prefer a project-local virtualenv; fall back to system python3.
if [ -f "$DIR/.venv/bin/python" ]; then
    PYTHON="$DIR/.venv/bin/python"
elif [ -f "$DIR/venv/bin/python" ]; then
    PYTHON="$DIR/venv/bin/python"
else
    PYTHON="$(command -v python3 2>/dev/null || echo "")"
fi

if [ -z "$PYTHON" ]; then
    echo "ERROR: python3 not found. Install Python 3 and try again." >> "$LOG_FILE"
    exit 1
fi

echo "Using Python: $PYTHON" >> "$LOG_FILE"

# ── run fetch ─────────────────────────────────────────────────────────────────
cd "$DIR"
"$PYTHON" fetch_policies.py >> "$LOG_FILE" 2>&1
EXIT_CODE=$?

if [ "$EXIT_CODE" -eq 0 ]; then
    echo "$CURRENT_WEEK" > "$STAMP_FILE"
    echo "Completed successfully at $(date)." >> "$LOG_FILE"
else
    echo "FAILED (exit $EXIT_CODE) at $(date)." >> "$LOG_FILE"
    # Uncomment the block below to send a failure alert email:
    # RECIPIENT="$(grep -E '^DIGEST_RECIPIENT=' "$DIR/.env" 2>/dev/null | cut -d= -f2 | tr -d ' ')"
    # if [ -n "$RECIPIENT" ]; then
    #     echo "fetch_policies.py exited $EXIT_CODE. Check $LOG_FILE for details." \
    #         | mail -s "[AI Policy Monitor] Fetch FAILED" "$RECIPIENT" 2>/dev/null || true
    # fi
fi

exit "$EXIT_CODE"
