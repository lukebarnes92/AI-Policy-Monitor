#!/usr/bin/env python3
"""
Global South AI Policy Monitor
================================
Fetches the latest AI policy developments across Latin America,
Middle East & North Africa (MENA), India, Southeast Asia, and Africa using the Anthropic API with
web search enabled. Persists results to policies.db (SQLite) and exports
a snapshot to policies.json. Diffs are tracked in the database.

Usage:
    python fetch_policies.py              # Full run (fetch + db upsert + email)
    python fetch_policies.py --no-email   # Skip emailing
    python fetch_policies.py --email-only # Re-send digest without re-fetching

Database queries:
    python db.py stats
    python db.py list [--region R] [--significance high|medium|low] [--limit N]
    python db.py runs
    python db.py history <policy_id>
    python db.py search <keyword>
    python db.py export [output.json]
"""

import argparse
import json
import os
import re
import smtplib
import sys
import time
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from db import PolicyDB

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

POLICIES_FILE = Path("policies.json")
DB_FILE = Path("policies.db")

# Regions and their targeted search angles
REGIONS: dict[str, list[str]] = {
    "Latin America": [
        "Latin America AI policy regulation 2025 2026",
        "Brazil Argentina Mexico Chile Colombia AI governance law",
        "CELAC AI strategy regulation",
    ],
    "MENA": [
        "Middle East North Africa AI policy regulation 2025 2026",
        "Saudi Arabia UAE Egypt Morocco AI law governance",
        "Gulf Cooperation Council GCC AI strategy",
    ],
    "India": [
        "India AI policy regulation law 2025 2026",
        "India national AI strategy NITI Aayog MeitY artificial intelligence",
        "India AI governance framework data protection digital regulation",
    ],
    "Southeast Asia": [
        "Southeast Asia ASEAN AI policy regulation 2025 2026",
        "Indonesia Vietnam Thailand Philippines Malaysia AI governance",
        "ASEAN AI governance framework guide",
    ],
    "Africa": [
        "Africa AI policy regulation law 2025 2026",
        "African Union AI strategy framework",
        "Nigeria Kenya South Africa Ghana AI governance",
    ],
}

SYSTEM_PROMPT = """\
You are a senior AI policy analyst specialising in the Global South.
Your task is to search the web for the latest, most significant AI \
policy developments in a given region and return them as structured JSON.

SOURCE CREDIBILITY RULES — apply these strictly:

AUTHORITATIVE sources (preferred — cite these wherever possible):
  • Official government websites and portals (.gov domains, national ministry sites)
  • Intergovernmental bodies: UN, OECD, African Union, ASEAN, World Bank, IMF, WTO
  • Established international law firms: White & Case, Clifford Chance, DLA Piper, Freshfields
  • Academic institutions and peer-reviewed publications
  • Major international news organisations: Reuters, BBC, Financial Times, Associated Press
  • Recognised policy think-tanks: Carnegie Endowment for International Peace, Brookings
    Institution, IAPP, Access Now, AI Now Institute

UNVERIFIED sources (flag these):
  If the best available source for an entry does NOT fall into the authoritative categories
  above (e.g. personal blogs, obscure news sites, social media, unrecognised outlets),
  you MUST:
    1. Set significance to "low" (regardless of the apparent importance of the development)
    2. Include "unverified-source" in the tags array

Return ONLY a valid JSON array — no markdown fences, no prose, no commentary.
Each element must have exactly these fields:
  - country        (string)  the country or regional body (e.g. "Nigeria", "African Union")
  - title          (string)  concise title of the development
  - description    (string)  2–3 sentence factual summary
  - date           (string)  approximate date announced/enacted, or "" if unknown
  - source_url     (string)  best available URL, or ""
  - significance   (string)  one of: "high", "medium", "low"
  - tags           (array)   relevant labels, e.g. ["regulation", "national strategy", "investment"]

If you find no significant developments, return [].
"""

USER_PROMPT_TEMPLATE = """\
Search for the MOST RECENT AI policy developments in {region} \
as of {date}. Cast a wide net:

• New AI laws, bills, executive orders (passed OR proposed)
• National AI strategies or updated action plans
• Government AI investment programmes or pilot projects
• International AI cooperation agreements
• Regulatory sandbox or AI ethics frameworks
• Statements by heads of government or digital ministers

IMPORTANT: Prioritise authoritative sources as defined in the system prompt. \
For each entry, use the most credible source available — official government \
portals, intergovernmental organisations, major law firms, academic institutions, \
Reuters/BBC/FT/AP, or recognised policy think-tanks. \
If you cannot find an authoritative source for an entry, include it but set \
significance to "low" and add "unverified-source" to its tags.

Use multiple searches to ensure comprehensive coverage. \
Return the structured JSON array described in the system prompt.\
"""


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

RETRY_WAIT = 120
MAX_RETRIES = 3


def fetch_region_policies(
    client: anthropic.Anthropic, region: str, date: str
) -> list[dict]:
    """Call Claude with web search to get AI policy data for one region."""
    prompt = USER_PROMPT_TEMPLATE.format(region=region, date=date)

    print(f"  [{region}] Searching...", end="", flush=True)

    message = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            message = client.messages.create(
                model="claude-sonnet-4-5",
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                tools=[
                    {
                        "type": "web_search_20250305",
                        "name": "web_search",
                    }
                ],
                messages=[{"role": "user", "content": prompt}],
            )
            break
        except anthropic.RateLimitError:
            if attempt < MAX_RETRIES:
                print(f"\n  Rate limited, retrying in {RETRY_WAIT}s (attempt {attempt + 1}/{MAX_RETRIES})...", flush=True)
                time.sleep(RETRY_WAIT)
                print(f"  [{region}] Retrying...", end="", flush=True)
            else:
                print(f" Rate limit exceeded after {MAX_RETRIES} attempts, skipping.")
                return []
        except anthropic.APIError as exc:
            print(f" API error: {exc}")
            return []

    if message is None:
        return []

    # Collect all text blocks from the response (Claude may interleave
    # tool_use / tool_result blocks before giving the final answer)
    result_text = "\n".join(
        block.text for block in message.content if hasattr(block, "text")
    )

    policies = _parse_json_array(result_text)
    for p in policies:
        p.setdefault("region", region)
        p.setdefault("fetched_at", datetime.now(timezone.utc).isoformat())
        # Normalise significance
        if p.get("significance") not in ("high", "medium", "low"):
            p["significance"] = "medium"

    print(f" {len(policies)} development(s) found")
    return policies


def _parse_json_array(text: str) -> list[dict]:
    """Extract the first JSON array from a string."""
    match = re.search(r"\[[\s\S]*\]", text)
    if not match:
        return []
    try:
        data = json.loads(match.group())
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    except json.JSONDecodeError:
        pass
    return []


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------

_SIG_COLOUR = {"high": "#c53030", "medium": "#c05621", "low": "#276749"}
_REGION_ORDER = list(REGIONS.keys())


def _group_by_region(policies: list[dict]) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for p in policies:
        grouped.setdefault(p.get("region", "Unknown"), []).append(p)
    # Sort by canonical region order, then alphabetically for any extras
    return dict(
        sorted(grouped.items(), key=lambda kv: (_REGION_ORDER.index(kv[0]) if kv[0] in _REGION_ORDER else 99, kv[0]))
    )


def build_email(
    changes: dict[str, list], all_policies: list[dict], date: str
) -> tuple[str, str, str]:
    """Return (subject, plain_text, html)."""
    added = changes["added"]
    changed = changes["changed"]

    subject = (
        f"Global South AI Policy Digest — {date}"
        if (added or changed)
        else f"Global South AI Policy Monitor — No New Developments ({date})"
    )

    txt: list[str] = [
        f"GLOBAL SOUTH AI POLICY MONITOR\nDate: {date}\n{'=' * 60}\n"
    ]
    html: list[str] = [
        f"""<html><body style="font-family:Arial,sans-serif;max-width:720px;
margin:auto;color:#222;line-height:1.5;">
<h1 style="color:#1a365d;border-bottom:3px solid #1a365d;padding-bottom:8px;">
  Global South AI Policy Monitor
</h1>
<p style="color:#666;font-size:13px;">Generated {date} &nbsp;|&nbsp; Powered by Anthropic Claude + Web Search</p>
"""
    ]

    if not added and not changed:
        txt.append("No new policy developments found since the last run.\n")
        html.append(
            "<p><em>No new policy developments were found since the last run.</em></p>"
        )
    else:
        if added:
            by_region = _group_by_region(added)
            txt.append(f"NEW DEVELOPMENTS ({len(added)})\n{'-' * 40}")
            html.append(
                f"<h2 style='color:#276749;margin-top:28px;'>"
                f"New Developments &nbsp;<span style='font-weight:normal;font-size:16px;'>"
                f"({len(added)})</span></h2>"
            )

            for region, policies in by_region.items():
                txt.append(f"\n[{region}]")
                html.append(
                    f"<h3 style='color:#2b6cb0;margin-top:18px;border-bottom:"
                    f"1px solid #bee3f8;padding-bottom:4px;'>{region}</h3>"
                )
                for p in sorted(
                    policies,
                    key=lambda x: {"high": 0, "medium": 1, "low": 2}.get(x.get("significance", "medium"), 1),
                ):
                    _append_policy_blocks(txt, html, p)

        if changed:
            txt.append(f"\nUPDATED DEVELOPMENTS ({len(changed)})\n{'-' * 40}")
            html.append(
                f"<h2 style='color:#744210;margin-top:28px;'>"
                f"Updated Developments &nbsp;<span style='font-weight:normal;font-size:16px;'>"
                f"({len(changed)})</span></h2>"
            )
            for item in changed:
                _append_policy_blocks(txt, html, item["new"], updated=True)

    # Footer
    txt.append(
        f"\n{'=' * 60}\nTotal policies in database: {len(all_policies)}\n"
        f"Regions monitored: {', '.join(REGIONS)}\n"
    )
    html.append(
        f"""<hr style="margin-top:32px;border:none;border-top:1px solid #e2e8f0;">
<p style="color:#999;font-size:11px;">
  Total policies tracked: {len(all_policies)} &nbsp;|&nbsp;
  Regions: {', '.join(REGIONS)}
</p></body></html>"""
    )

    return subject, "\n".join(txt), "".join(html)


def _append_policy_blocks(
    txt: list[str], html: list[str], p: dict, *, updated: bool = False
) -> None:
    sig = p.get("significance", "medium")
    colour = _SIG_COLOUR.get(sig, "#666")
    url = p.get("source_url", "")
    title = p.get("title", "Untitled")
    country = p.get("country", "Unknown")
    desc = p.get("description", "")
    date_str = p.get("date", "")
    raw_tags = p.get("tags", [])
    if isinstance(raw_tags, str):
        try:
            raw_tags = json.loads(raw_tags)
        except (json.JSONDecodeError, ValueError):
            raw_tags = [raw_tags] if raw_tags else []
    tags = raw_tags if isinstance(raw_tags, list) else []
    suffix = " (UPDATED)" if updated else ""

    # Plain text
    txt.append(
        f"\n  {country}: {title}{suffix}\n"
        f"  Significance: {sig.upper()}\n"
        f"  {desc}\n"
        + (f"  Date: {date_str}\n" if date_str else "")
        + (f"  Source: {url}\n" if url else "")
    )

    # HTML
    title_html = f'<a href="{url}" style="color:#2b6cb0;">{title}</a>' if url else title
    tags_html = ", ".join(
        f'<span style="background:#e2e8f0;border-radius:3px;padding:1px 7px;'
        f'font-size:11px;margin-right:4px;">{t}</span>'
        for t in tags
    )
    border_colour = "#b7791f" if updated else colour
    html.append(
        f"""<div style="border-left:4px solid {border_colour};padding:10px 16px;
margin:10px 0;background:#f7fafc;border-radius:0 4px 4px 0;">
  <strong>{country}</strong> &mdash; {title_html}
  {'<span style="color:#b7791f;font-size:11px;font-weight:bold;"> UPDATED</span>' if updated else ''}
  <br>
  <span style="color:{colour};font-size:11px;font-weight:bold;">
    &#9679; {sig.upper()} SIGNIFICANCE
  </span>
  &nbsp; {tags_html}
  <p style="margin:6px 0 4px;color:#444;">{desc}</p>
  {f'<small style="color:#999;">Date: {date_str}</small>' if date_str else ''}
</div>"""
    )


def send_email(subject: str, text_body: str, html_body: str) -> None:
    """Send digest via Gmail SMTP (SSL, port 465)."""
    gmail_user = os.environ.get("GMAIL_USER", "").strip()
    app_password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.environ.get("DIGEST_RECIPIENT", gmail_user).strip()

    if not gmail_user or not app_password:
        print(
            "\n[!] Email skipped: GMAIL_USER and/or GMAIL_APP_PASSWORD not set in .env\n"
            "    See the setup instructions at the bottom of this script's README."
        )
        return

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"AI Policy Monitor <{gmail_user}>"
    msg["To"] = recipient
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    print(f"  Sending email to {recipient}...", end="", flush=True)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(gmail_user, app_password)
            server.sendmail(gmail_user, recipient, msg.as_string())
        print(" sent.")
    except smtplib.SMTPAuthenticationError:
        print(
            "\n[!] Gmail authentication failed.\n"
            "    Make sure you're using an App Password, not your regular Gmail password.\n"
            "    See: https://myaccount.google.com/apppasswords"
        )
    except Exception as exc:  # noqa: BLE001
        print(f"\n[!] Failed to send email: {exc}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Global South AI Policy Monitor")
    parser.add_argument(
        "--no-email", action="store_true", help="Skip sending the email digest"
    )
    parser.add_argument(
        "--email-only",
        action="store_true",
        help="Re-send digest from existing policies.json without fetching",
    )
    args = parser.parse_args()

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    divider = "=" * 60

    print(f"\n{divider}")
    print("  Global South AI Policy Monitor")
    print(f"  {today}")
    print(f"{divider}\n")

    # --- Open database ---
    db = PolicyDB(DB_FILE)

    # --- Email-only mode ---
    if args.email_only:
        all_policies = [dict(r) for r in db.all_policies()]
        if not all_policies:
            print("[!] Database is empty. Run without --email-only first.")
            db.close()
            sys.exit(1)
        subject, txt, html_body = build_email(
            {"added": all_policies, "changed": []}, all_policies, today
        )
        print(f"  Re-sending digest ({len(all_policies)} policies from DB)…")
        send_email(subject, txt, html_body)
        db.close()
        print("\nDone.\n")
        return

    # --- Check API key ---
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        print(
            "[!] ANTHROPIC_API_KEY not set.\n"
            "    Add it to your .env file:  ANTHROPIC_API_KEY=sk-ant-..."
        )
        db.close()
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key)

    # --- Start run ---
    run_id = db.start_run()
    print(f"  Run #{run_id} started.\n")

    # --- Fetch new data ---
    print("Fetching latest AI policy developments...\n")
    all_new: list[dict] = []
    regions = list(REGIONS)
    for i, region in enumerate(regions):
        region_policies = fetch_region_policies(client, region, today)
        all_new.extend(region_policies)
        if i < len(regions) - 1:
            print("  Waiting 90s before next region...")
            time.sleep(90)

    print(f"\n  Total developments found this run: {len(all_new)}\n")
    db.set_run_total(run_id, len(all_new))

    # --- Upsert into DB (DB handles diffing internally) ---
    print("Updating database...\n")
    changes = db.upsert_policies(run_id, all_new)
    db.finish_run(run_id, changes)

    print(f"  New:     {len(changes['added'])}")
    print(f"  Updated: {len(changes['changed'])}\n")

    # --- Export JSON snapshot ---
    exported = db.export_json(POLICIES_FILE)
    print(f"  Exported {exported} policies → {POLICIES_FILE}\n")

    db.close()

    # --- Email ---
    if not args.no_email:
        all_policies = all_new  # use this run's full fetch for the footer count
        subject, txt, html_body = build_email(changes, all_policies, today)
        print(f"Email subject: {subject}")
        send_email(subject, txt, html_body)
    else:
        print("  (Email skipped via --no-email)")

    print(f"\n{divider}")
    print("  Done.")
    print(f"{divider}\n")


if __name__ == "__main__":
    main()
