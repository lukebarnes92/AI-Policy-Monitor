#!/usr/bin/env python3
"""
SQLite tracker for the Global South AI Policy Monitor.

Schema
------
  runs            — one row per fetch run, with summary stats
  policies        — current state of every known policy (upserted each run)
  policy_changes  — immutable audit log of every add or update

Python API (used by fetch_policies.py)
---------------------------------------
  from db import PolicyDB
  db = PolicyDB("policies.db")
  run_id  = db.start_run()
  changes = db.upsert_policies(run_id, policies_list)   # {"added": [...], "changed": [...]}
  db.finish_run(run_id, changes)

CLI
---
  python db.py stats
  python db.py list   [--region R] [--significance high|medium|low] [--country C] [--limit N]
  python db.py runs   [--limit N]
  python db.py history <policy_id>
  python db.py search <keyword>
  python db.py export [output_file.json]
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from textwrap import shorten
from typing import Any, Optional, Union

DB_PATH = Path("policies.db")

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_DDL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT    NOT NULL,
    finished_at   TEXT,
    total_fetched INTEGER,
    new_count     INTEGER,
    updated_count INTEGER
);

CREATE TABLE IF NOT EXISTS policies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    region        TEXT    NOT NULL,
    country       TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    description   TEXT,
    policy_date   TEXT,
    source_url    TEXT,
    significance  TEXT    NOT NULL DEFAULT 'medium',
    tags          TEXT    NOT NULL DEFAULT '[]',   -- JSON array
    first_seen    TEXT    NOT NULL,
    last_seen     TEXT    NOT NULL,
    first_run_id  INTEGER REFERENCES runs(id),
    last_run_id   INTEGER REFERENCES runs(id),
    UNIQUE (country, title) ON CONFLICT IGNORE
);

CREATE TABLE IF NOT EXISTS policy_changes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_id       INTEGER NOT NULL REFERENCES policies(id),
    run_id          INTEGER NOT NULL REFERENCES runs(id),
    change_type     TEXT    NOT NULL,   -- 'added' | 'updated'
    changed_at      TEXT    NOT NULL,
    old_description TEXT,
    new_description TEXT    NOT NULL,
    old_significance TEXT,
    new_significance TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_policies_region      ON policies (region);
CREATE INDEX IF NOT EXISTS idx_policies_country     ON policies (country);
CREATE INDEX IF NOT EXISTS idx_policies_significance ON policies (significance);
CREATE INDEX IF NOT EXISTS idx_changes_policy_id    ON policy_changes (policy_id);
CREATE INDEX IF NOT EXISTS idx_changes_run_id       ON policy_changes (run_id);
"""


# ---------------------------------------------------------------------------
# PolicyDB class
# ---------------------------------------------------------------------------

class PolicyDB:
    """Thin wrapper around the SQLite connection with all domain logic."""

    def __init__(self, path: Union[str, Path] = DB_PATH) -> None:
        self.path = Path(path)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_DDL)
        self._conn.commit()

    # ------------------------------------------------------------------
    # Run lifecycle
    # ------------------------------------------------------------------

    def start_run(self) -> int:
        """Insert a new run row and return its id."""
        now = _now()
        cur = self._conn.execute(
            "INSERT INTO runs (started_at) VALUES (?)", (now,)
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def finish_run(self, run_id: int, changes: dict[str, list]) -> None:
        """Stamp the run with totals once fetch + upsert is complete."""
        self._conn.execute(
            """UPDATE runs
               SET finished_at   = ?,
                   new_count     = ?,
                   updated_count = ?
               WHERE id = ?""",
            (_now(), len(changes["added"]), len(changes["changed"]), run_id),
        )
        self._conn.commit()

    def set_run_total(self, run_id: int, total: int) -> None:
        self._conn.execute(
            "UPDATE runs SET total_fetched = ? WHERE id = ?", (total, run_id)
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Upsert
    # ------------------------------------------------------------------

    def upsert_policies(
        self, run_id: int, policies: list[dict]
    ) -> dict[str, list]:
        """
        Insert or update policies for a run.
        Returns {"added": [policy_dict, ...], "changed": [{"old": ..., "new": ...}, ...]}.
        """
        now = _now()
        added: list[dict] = []
        changed: list[dict] = []

        for p in policies:
            country = p.get("country", "").strip()
            title = p.get("title", "").strip()
            if not country or not title:
                continue

            tags_json = json.dumps(p.get("tags", []), ensure_ascii=False)
            significance = p.get("significance", "medium")
            description = p.get("description", "")
            source_url = p.get("source_url", "")
            policy_date = p.get("policy_date") or p.get("date", "")
            region = p.get("region", "")

            existing = self._conn.execute(
                "SELECT * FROM policies WHERE country = ? AND title = ?",
                (country, title),
            ).fetchone()

            if existing is None:
                # --- INSERT ---
                cur = self._conn.execute(
                    """INSERT INTO policies
                       (region, country, title, description, policy_date,
                        source_url, significance, tags,
                        first_seen, last_seen, first_run_id, last_run_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        region, country, title, description, policy_date,
                        source_url, significance, tags_json,
                        now, now, run_id, run_id,
                    ),
                )
                policy_id = cur.lastrowid
                self._conn.execute(
                    """INSERT INTO policy_changes
                       (policy_id, run_id, change_type, changed_at,
                        old_description, new_description,
                        old_significance, new_significance)
                       VALUES (?, ?, 'added', ?, NULL, ?, NULL, ?)""",
                    (policy_id, run_id, now, description, significance),
                )
                added.append(p)

            else:
                # --- UPDATE metadata always (last_seen, url, tags, etc.) ---
                desc_changed = existing["description"] != description
                sig_changed = existing["significance"] != significance

                self._conn.execute(
                    """UPDATE policies
                       SET description  = ?,
                           policy_date  = ?,
                           source_url   = ?,
                           significance = ?,
                           tags         = ?,
                           last_seen    = ?,
                           last_run_id  = ?
                       WHERE id = ?""",
                    (
                        description, policy_date, source_url,
                        significance, tags_json,
                        now, run_id, existing["id"],
                    ),
                )

                if desc_changed or sig_changed:
                    self._conn.execute(
                        """INSERT INTO policy_changes
                           (policy_id, run_id, change_type, changed_at,
                            old_description, new_description,
                            old_significance, new_significance)
                           VALUES (?, ?, 'updated', ?, ?, ?, ?, ?)""",
                        (
                            existing["id"], run_id, now,
                            existing["description"], description,
                            existing["significance"], significance,
                        ),
                    )
                    changed.append(
                        {"old": dict(existing), "new": {**dict(existing), **p}}
                    )

        self._conn.commit()
        return {"added": added, "changed": changed}

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------

    def all_policies(self) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM policies ORDER BY region, country, title"
        ).fetchall()

    def filter_policies(
        self,
        *,
        region: Optional[str] = None,
        country: Optional[str] = None,
        significance: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
    ) -> list[sqlite3.Row]:
        clauses: list[str] = []
        params: list[Any] = []

        if region:
            clauses.append("region = ?")
            params.append(region)
        if country:
            clauses.append("country LIKE ?")
            params.append(f"%{country}%")
        if significance:
            clauses.append("significance = ?")
            params.append(significance)
        if keyword:
            clauses.append(
                "(title LIKE ? OR description LIKE ? OR country LIKE ?)"
            )
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        return self._conn.execute(
            f"SELECT * FROM policies {where} ORDER BY significance, country LIMIT ?",
            params,
        ).fetchall()

    def get_policy(self, policy_id: int) -> Optional[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM policies WHERE id = ?", (policy_id,)
        ).fetchone()

    def get_policy_history(self, policy_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            """SELECT pc.*, r.started_at AS run_started_at
               FROM policy_changes pc
               JOIN runs r ON pc.run_id = r.id
               WHERE pc.policy_id = ?
               ORDER BY pc.changed_at""",
            (policy_id,),
        ).fetchall()

    def get_runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()

    def stats(self) -> dict[str, Any]:
        total = self._conn.execute("SELECT COUNT(*) FROM policies").fetchone()[0]
        by_region = self._conn.execute(
            "SELECT region, COUNT(*) as n FROM policies GROUP BY region ORDER BY n DESC"
        ).fetchall()
        by_sig = self._conn.execute(
            "SELECT significance, COUNT(*) as n FROM policies GROUP BY significance"
        ).fetchall()
        run_count = self._conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        last_run = self._conn.execute(
            "SELECT * FROM runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        return {
            "total_policies": total,
            "by_region": [(r["region"], r["n"]) for r in by_region],
            "by_significance": {r["significance"]: r["n"] for r in by_sig},
            "run_count": run_count,
            "last_run": dict(last_run) if last_run else None,
        }

    def get_country_counts(self) -> dict[str, int]:
        """Return {country_name: count} for all countries that have policies."""
        rows = self._conn.execute(
            "SELECT country, COUNT(*) as n FROM policies GROUP BY country"
        ).fetchall()
        return {r["country"]: r["n"] for r in rows}

    def export_json(self, path: Union[str, Path]) -> int:
        """Write all current policies to a JSON file. Returns count."""
        rows = self.all_policies()
        data = []
        for r in rows:
            d = dict(r)
            d["tags"] = json.loads(d.get("tags") or "[]")
            data.append(d)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return len(data)

    def close(self) -> None:
        self._conn.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

_SIG_COLOUR = {"high": "\033[91m", "medium": "\033[93m", "low": "\033[92m"}
_RESET = "\033[0m"
_BOLD = "\033[1m"


def _sig(s: str) -> str:
    return f"{_SIG_COLOUR.get(s, '')}{s.upper()}{_RESET}"


def _print_policy_row(p: Union[sqlite3.Row, dict], *, verbose: bool = False) -> None:
    d = dict(p) if not isinstance(p, dict) else p
    tags = json.loads(d.get("tags") or "[]")
    tag_str = f"  [{', '.join(tags)}]" if tags else ""
    print(
        f"  {_BOLD}#{d['id']:>4}{_RESET}  "
        f"{_sig(d.get('significance','medium')):<22}  "
        f"{d.get('country','?'):<22}  "
        f"{shorten(d.get('title',''), 60)}"
    )
    if verbose:
        print(f"          Region : {d.get('region','')}")
        print(f"          Date   : {d.get('policy_date') or '—'}")
        print(f"          URL    : {d.get('source_url') or '—'}")
        print(f"          Tags   : {tag_str.strip() or '—'}")
        desc = d.get("description", "")
        if desc:
            # word-wrap at 80 chars
            words = desc.split()
            line, lines = [], []
            for w in words:
                if sum(len(x) + 1 for x in line) + len(w) > 72:
                    lines.append(" ".join(line))
                    line = [w]
                else:
                    line.append(w)
            if line:
                lines.append(" ".join(line))
            for ln in lines:
                print(f"          {ln}")
        print()


def cmd_stats(db: PolicyDB, _args: argparse.Namespace) -> None:
    s = db.stats()
    print(f"\n{_BOLD}Global South AI Policy Monitor — Database Stats{_RESET}")
    print(f"{'─' * 50}")
    print(f"  Total policies tracked : {s['total_policies']}")
    print(f"  Total fetch runs       : {s['run_count']}")
    if s["last_run"]:
        lr = s["last_run"]
        print(f"  Last run               : {lr['started_at'][:10]}  "
              f"(+{lr.get('new_count') or 0} new, "
              f"~{lr.get('updated_count') or 0} updated)")
    print()
    print(f"  {'Region':<22}  Count")
    print(f"  {'─' * 22}  ─────")
    for region, n in s["by_region"]:
        print(f"  {region:<22}  {n}")
    print()
    print(f"  Significance breakdown:")
    for sig in ("high", "medium", "low"):
        n = s["by_significance"].get(sig, 0)
        print(f"    {_sig(sig):<22}  {n}")
    print()


def cmd_list(db: PolicyDB, args: argparse.Namespace) -> None:
    rows = db.filter_policies(
        region=getattr(args, "region", None),
        country=getattr(args, "country", None),
        significance=getattr(args, "significance", None),
        limit=getattr(args, "limit", 50),
    )
    if not rows:
        print("  No policies match the given filters.")
        return
    print(f"\n  {_BOLD}{'#':>5}  {'SIG':<10}  {'COUNTRY':<22}  TITLE{_RESET}")
    print(f"  {'─' * 80}")
    for row in rows:
        _print_policy_row(row)
    print(f"\n  {len(rows)} result(s)\n")


def cmd_runs(db: PolicyDB, args: argparse.Namespace) -> None:
    runs = db.get_runs(limit=getattr(args, "limit", 20))
    if not runs:
        print("  No runs recorded yet.")
        return
    print(f"\n  {_BOLD}{'ID':>4}  {'Started':^20}  {'Fetched':>8}  {'New':>6}  {'Updated':>8}{_RESET}")
    print(f"  {'─' * 60}")
    for r in runs:
        print(
            f"  {r['id']:>4}  {r['started_at'][:19]}  "
            f"{r['total_fetched'] or '?':>8}  "
            f"{r['new_count'] or 0:>6}  "
            f"{r['updated_count'] or 0:>8}"
        )
    print()


def cmd_history(db: PolicyDB, args: argparse.Namespace) -> None:
    policy = db.get_policy(args.policy_id)
    if not policy:
        print(f"  Policy #{args.policy_id} not found.")
        return

    print(f"\n  {_BOLD}Policy #{policy['id']}: {policy['title']}{_RESET}")
    print(f"  Country : {policy['country']}   Region: {policy['region']}")
    print(f"  Current : {_sig(policy['significance'])}")
    print(f"  {'─' * 70}")

    changes = db.get_policy_history(args.policy_id)
    if not changes:
        print("  No change history found.")
    for c in changes:
        label = "ADDED" if c["change_type"] == "added" else "UPDATED"
        print(f"\n  [{c['changed_at'][:19]}]  {_BOLD}{label}{_RESET}  (run #{c['run_id']})")
        if c["change_type"] == "updated":
            print(f"    Significance : {c['old_significance']} → {c['new_significance']}")
            print(f"    Old desc     : {shorten(c['old_description'] or '', 80)}")
            print(f"    New desc     : {shorten(c['new_description'] or '', 80)}")
        else:
            print(f"    {shorten(c['new_description'] or '', 100)}")
    print()


def cmd_search(db: PolicyDB, args: argparse.Namespace) -> None:
    rows = db.filter_policies(keyword=args.keyword, limit=getattr(args, "limit", 50))
    if not rows:
        print(f'  No policies match "{args.keyword}".')
        return
    print(f'\n  Search results for "{args.keyword}" ({len(rows)} match(es)):\n')
    for row in rows:
        _print_policy_row(row, verbose=True)


def cmd_export(db: PolicyDB, args: argparse.Namespace) -> None:
    out = Path(getattr(args, "output", None) or "policies_export.json")
    n = db.export_json(out)
    print(f"  Exported {n} policies → {out}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Global South AI Policy Monitor — Database CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--db", default=str(DB_PATH), metavar="PATH", help="SQLite database file"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # stats
    sub.add_parser("stats", help="Summary statistics")

    # list
    p_list = sub.add_parser("list", help="List policies with optional filters")
    p_list.add_argument("--region", help="Filter by region")
    p_list.add_argument("--country", help="Filter by country (partial match)")
    p_list.add_argument(
        "--significance", choices=["high", "medium", "low"], help="Filter by significance"
    )
    p_list.add_argument("--limit", type=int, default=50)

    # runs
    p_runs = sub.add_parser("runs", help="Show fetch run history")
    p_runs.add_argument("--limit", type=int, default=20)

    # history
    p_hist = sub.add_parser("history", help="Show change history for a policy")
    p_hist.add_argument("policy_id", type=int, metavar="POLICY_ID")

    # search
    p_search = sub.add_parser("search", help="Full-text search across policies")
    p_search.add_argument("keyword", metavar="KEYWORD")
    p_search.add_argument("--limit", type=int, default=50)

    # export
    p_export = sub.add_parser("export", help="Export all policies to JSON")
    p_export.add_argument(
        "output", nargs="?", default="policies_export.json", metavar="OUTPUT_FILE"
    )

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    db = PolicyDB(args.db)

    commands = {
        "stats": cmd_stats,
        "list": cmd_list,
        "runs": cmd_runs,
        "history": cmd_history,
        "search": cmd_search,
        "export": cmd_export,
    }

    handler = commands.get(args.command)
    if handler:
        handler(db, args)
    else:
        parser.print_help()
        sys.exit(1)

    db.close()


if __name__ == "__main__":
    main()
