#!/usr/bin/env python3
"""
Export policies.db to a clean CSV report.

Usage:
    python export_report.py                      # writes policies_report.csv
    python export_report.py -o my_report.csv     # custom output path
    python export_report.py --db custom.db -o out.csv
"""

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path


COLUMNS = [
    "ID",
    "Country",
    "Region",
    "Title",
    "Description",
    "Significance",
    "Policy Date",
    "Source URL",
    "Tags",
    "First Seen",
]


def export_csv(db_path: Path, out_path: Path) -> int:
    if not db_path.exists():
        print(f"[!] Database not found: {db_path}")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        """SELECT id, country, region, title, description,
                  significance, policy_date, source_url, tags, first_seen
           FROM policies
           ORDER BY region, country, title"""
    ).fetchall()
    conn.close()

    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, quoting=csv.QUOTE_ALL)
        writer.writerow(COLUMNS)
        for r in rows:
            tags_raw = r["tags"] or "[]"
            try:
                tags_list = json.loads(tags_raw)
            except json.JSONDecodeError:
                tags_list = []
            tags_str = ", ".join(str(t) for t in tags_list)

            writer.writerow([
                r["id"],
                r["country"],
                r["region"],
                r["title"],
                r["description"] or "",
                r["significance"],
                r["policy_date"] or "",
                r["source_url"] or "",
                tags_str,
                r["first_seen"],
            ])

    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export policies.db to a clean CSV report"
    )
    parser.add_argument(
        "--db",
        default="policies.db",
        metavar="PATH",
        help="SQLite database file (default: policies.db)",
    )
    parser.add_argument(
        "-o", "--output",
        default="policies_report.csv",
        metavar="FILE",
        help="Output CSV file (default: policies_report.csv)",
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    out_path = Path(args.output)

    count = export_csv(db_path, out_path)
    print(f"Exported {count} policies → {out_path}")


if __name__ == "__main__":
    main()
