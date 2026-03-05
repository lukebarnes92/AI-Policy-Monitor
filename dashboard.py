#!/usr/bin/env python3
"""
Local web dashboard for the Global South AI Policy Monitor.

Run:   python dashboard.py
Visit: http://localhost:5000
"""

import json
import threading
import time
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request

from db import PolicyDB

app = Flask(__name__)

DB_PATH = Path(__file__).parent / "policies.db"


@app.context_processor
def inject_globals():
    from datetime import datetime, timezone
    return {"last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
REGIONS = ["Latin America", "MENA", "India", "Southeast Asia", "Africa"]
SIG_ORDER = {"high": 0, "medium": 1, "low": 2}


def open_db() -> PolicyDB:
    return PolicyDB(DB_PATH)


def _policy_row(row) -> dict:
    p = dict(row)
    p["tags"] = json.loads(p.get("tags") or "[]")
    return p


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    db = open_db()
    stats = db.stats()

    region = request.args.get("region", "").strip()
    country = request.args.get("country", "").strip()
    significance = request.args.get("significance", "").strip()
    q = request.args.get("q", "").strip()

    rows = db.filter_policies(
        region=region or None,
        country=country or None,
        significance=significance or None,
        keyword=q or None,
        limit=1000,
    )
    policies = [_policy_row(r) for r in rows]
    policies.sort(key=lambda p: (SIG_ORDER.get(p["significance"], 1), p.get("country", "")))

    db.close()
    return render_template(
        "index.html",
        stats=stats,
        policies=policies,
        regions=REGIONS,
        filters=dict(region=region, country=country, significance=significance, q=q),
    )


@app.route("/policy/<int:policy_id>")
def policy_detail(policy_id):
    db = open_db()
    row = db.get_policy(policy_id)
    if not row:
        db.close()
        abort(404)
    p = _policy_row(row)
    history = [dict(h) for h in db.get_policy_history(policy_id)]
    db.close()
    return render_template("policy.html", policy=p, history=history)


@app.route("/api/map-data")
def map_data():
    db = open_db()
    counts = db.get_country_counts()
    db.close()
    return jsonify(counts)


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/runs")
def runs_page():
    db = open_db()
    run_list = [dict(r) for r in db.get_runs(limit=100)]
    db.close()
    return render_template("runs.html", runs=run_list)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    url = "http://localhost:5000"

    def _open_browser():
        time.sleep(0.9)
        webbrowser.open(url)

    threading.Thread(target=_open_browser, daemon=True).start()
    print(f"Dashboard running at {url}  (Ctrl+C to stop)")
    app.run(debug=False, port=5000)
