# Global South AI Policy Monitor — Progress Log

_Last updated: 2026-03-03_

---

## What's been built

### `fetch_policies.py`
Main orchestrator script. On each run it:
1. Opens (or creates) `policies.db` and starts a new run record
2. Calls the Anthropic API (`claude-opus-4-6`) with the `web_search_20250305` tool
   enabled — one request per region, 5 regions total
3. Claude autonomously searches the web and returns a structured JSON array of
   policy developments for that region
4. Passes all fetched policies to `PolicyDB.upsert_policies()` which handles
   diffing, insertion, and change logging
5. Stamps the run with totals (new, updated, total fetched)
6. Exports a `policies.json` snapshot for convenience
7. Sends an HTML + plain-text email digest via Gmail SMTP (currently skippable
   with `--no-email`; email credentials not yet configured)

**CLI flags:**
- `python fetch_policies.py` — full run
- `python fetch_policies.py --no-email` — fetch + save, skip email
- `python fetch_policies.py --email-only` — re-send digest from existing DB

**Regions monitored:** Africa, Latin America, Southeast Asia, MENA, Central Asia

---

### `db.py`
Standalone SQLite module — the source of truth for all policy data.

**Schema (3 tables):**

| Table | What it stores |
|---|---|
| `runs` | One row per fetch run: timestamps, total fetched, new count, updated count |
| `policies` | Current state of every known policy. `UNIQUE(country, title)` is the identity key. Tags stored as JSON text. |
| `policy_changes` | Immutable audit log. Every add and every description/significance change is recorded with old + new values. |

**Python API** (consumed by `fetch_policies.py`):
```python
db = PolicyDB("policies.db")
run_id  = db.start_run()
changes = db.upsert_policies(run_id, policies_list)
db.finish_run(run_id, changes)
```

**Standalone CLI for querying:**
```bash
python db.py stats                            # totals by region + significance
python db.py list [--region R] [--significance high|medium|low] [--country C] [--limit N]
python db.py runs [--limit N]                 # history of fetch runs
python db.py history <policy_id>              # full change log for one policy
python db.py search <keyword>                 # search title / description / country
python db.py export [output.json]             # export full DB to JSON
```

---

### `.env` / `.env.example`
Credential template. Variables:
- `ANTHROPIC_API_KEY` — required for fetching
- `GMAIL_USER` — Gmail address to send from
- `GMAIL_APP_PASSWORD` — 16-character Google App Password (not the account password)
- `DIGEST_RECIPIENT` — who receives the digest (defaults to `GMAIL_USER`)

---

### `requirements.txt`
```
anthropic>=0.40.0
python-dotenv>=1.0.0
```

---

### `run_monitor.sh` + `install_scheduler.sh` ✅
macOS `launchd` scheduler, designed for a Mac that is not always on.

**How it works:**
- `install_scheduler.sh` generates a launchd plist at
  `~/Library/LaunchAgents/com.aimonitor.fetch.plist` with the real project path
  baked in, then loads it — no reboot needed.
- The plist fires `run_monitor.sh` at **09:00 every day**.
- `run_monitor.sh` checks `.last_run_week` (ISO year-week stamp). If this week
  is already recorded it exits immediately. Otherwise it runs `fetch_policies.py`.
- **Catch-up behaviour:** if the Mac was off on Monday, the job runs the next
  morning the machine is on and it's a new week relative to the last stamp.
- Log rotation: `logs/fetch.log` is archived when it exceeds 5 MB; 4 archives kept.
- Failure alerting: an optional `mail` block is in the script (commented out);
  uncomment and set `DIGEST_RECIPIENT` in `.env` to enable.

**Install / manage:**
```bash
bash install_scheduler.sh            # install (or reinstall after path changes)
bash install_scheduler.sh --remove   # uninstall

launchctl list | grep aimonitor      # verify it's registered
bash run_monitor.sh                  # run immediately (ignores weekly gate)
tail -f logs/fetch.log               # watch the log
```

---

## What still needs to be done

### 1. Gmail email setup
Deferred. When ready:
1. Enable 2-Step Verification on the Gmail account
2. Go to myaccount.google.com → Security → App passwords
3. Generate a password named "AI Policy Monitor"
4. Add `GMAIL_USER`, `GMAIL_APP_PASSWORD`, and `DIGEST_RECIPIENT` to `.env`
5. Test with `python fetch_policies.py --email-only`

### 3. Nice-to-haves (not started)
- A simple web dashboard (Flask or static HTML) to browse `policies.db`
- Deduplication improvements (fuzzy title matching for near-duplicates)
- Per-country filtering in the email digest
- Significance scoring improvements (currently Claude's self-assessment)
