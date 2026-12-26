"""Admin commands, run inside the container:

    python -m app.cli invite                       print a single-use sign up link
    python -m app.cli reset-link you@example.com   print a password reset link
    python -m app.cli import-hours you@example.com < hours.json   check only
    python -m app.cli import-hours you@example.com --save < hours.json
    python -m app.cli migrate                      (scripts/update.sh runs this)
    python -m app.cli templates                    (bot container) check WhatsApp's approval, and create any missing
"""
import argparse
import json
import os
import sys
from datetime import date

import httpx

from app import config, db, security, shifts


def find_user(c, email):
    u = c.execute("SELECT id FROM users WHERE email = %s", (email.strip().lower(),)).fetchone()
    if not u:
        sys.exit(f"No account uses {email}. Sign up first.")
    return u["id"]


def import_hours(c, user_id, data):
    """Copy the Discord bot's hours.json. Safe to run again: unchanged days are skipped."""
    saved, same, bad = 0, 0, []
    for key, e in sorted(data.items()):
        try:
            day = date.fromisoformat(key)
            if e is None:
                entry = dict(shifts.OFF)
            else:
                lunch = (e.get("lunch_from"), e.get("lunch_to"))
                if lunch == ("00:00", "00:00"):   # how the old bot wrote "no lunch"
                    lunch = (None, None)
                entry = shifts.worked(e.get("start"), e.get("finish"), *lunch)
        except (ValueError, AttributeError, TypeError) as err:
            bad.append(f"{key}: {err}")
            continue
        if shifts.save(c, user_id, day, entry, "import"):
            saved += 1
        else:
            same += 1
    return saved, same, bad


# WhatsApp only allows approved wording once someone hasn't written for 24 hours. The names and
# the order of {{1}} and {{2}} are used in bot.py. To change the wording, use a new name.
TEMPLATES = [
    {"name": "timesheet_reminder", "language": "en", "category": "UTILITY", "components": [
        {"type": "BODY", "text": "Your hours for {{1}} aren't logged yet. Did you work that day?\n\nOther days not logged: {{2}}.\n\n"
                                 "You can reply with your hours, like 8-6 lunch 12:30-1. Text stop to end reminders.",
         "example": {"body_text": [["Tuesday 22 Dec", "Thu 17 Dec, Fri 18 Dec"]]}},
        {"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": t} for t in ("I worked", "Day off", "Log it later")]}]},
    {"name": "timesheet_ready", "language": "en", "category": "UTILITY", "components": [
        {"type": "BODY", "text": "Your timesheet for {{1}} is ready. The total is {{2}}.\n\nTap the button to get the file here.",
         "example": {"body_text": [["14 Dec to 27 Dec 2026", "72h 30m"]]}},
        {"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": "Send it"}]}]},
]


def templates(http):
    """Create any template WhatsApp doesn't have yet, then show where each one is up to."""
    if not config.WA_ACCOUNT_ID or not config.WA_TOKEN:
        sys.exit("Set WA_ACCOUNT_ID and WA_TOKEN first, with scripts/set-whatsapp.sh.")
    url = f"{config.WA_API}/{config.WA_ACCOUNT_ID}/message_templates"
    auth = {"Authorization": f"Bearer {config.WA_TOKEN}"}

    def check(r):
        if not r.is_success:
            e = r.json().get("error", {}) if "json" in r.headers.get("content-type", "") else {}
            sys.exit(f"WhatsApp said no: HTTP {r.status_code}, {e.get('error_user_msg') or e.get('message') or 'no reason given'}")
        return r.json()

    have = {t["name"]: t for t in check(http.get(url, headers=auth, params={"fields": "name,status,category,rejected_reason",
                                                                            "limit": 200})).get("data", [])}
    for t in TEMPLATES:
        got = have.get(t["name"])
        if not got:
            got = check(http.post(url, headers=auth, json=t))
        why = got.get("rejected_reason")
        print(f"{t['name']}: {got.get('status', 'PENDING').lower()}, {got.get('category', '').lower()}"
              + (f", because {why}" if why and why != "NONE" else ""))
    print("Pending ones are usually checked within minutes, but it can take a day. Run this again to see.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("invite")
    sub.add_parser("reset-link").add_argument("email")
    im = sub.add_parser("import-hours")
    im.add_argument("email")
    im.add_argument("--save", action="store_true")
    sub.add_parser("templates")
    sub.add_parser("migrate")
    a = ap.parse_args(argv)
    if a.cmd == "templates":
        with httpx.Client(timeout=30) as http:
            return templates(http)

    if a.cmd == "migrate":
        passwords = {p: os.environ.get(f"{p.upper()}_DB_PASSWORD", "") for p in ("web", "bot")}
        if min(map(len, passwords.values())) < 20:
            sys.exit("The database passwords aren't set. Run scripts/update.sh.")
        db.migrate()
        db.set_up_users({p: (f"timesheet_{p}", pw) for p, pw in passwords.items()})
        return print("The database is up to date.")

    with db.pool.connection() as c:
        if a.cmd == "invite":
            print(f"{config.PUBLIC_URL}/signup?invite={security.new_invite(c)}")
            print("Works once, for 7 days.")
        elif a.cmd == "reset-link":
            print(f"{config.PUBLIC_URL}/reset?token={security.new_reset(c, find_user(c, a.email))}")
            print("Works once, for 1 hour.")
        else:
            saved, same, bad = import_hours(c, find_user(c, a.email), json.load(sys.stdin))
            if not a.save:
                c.rollback()
            print(f"{'Saved' if a.save else 'Would save'}: {saved}   Already the same: {same}   Skipped: {len(bad)}")
            for b in bad:
                print("  skipped", b)
            if not a.save:
                print("Nothing was changed. Add --save to import.")


if __name__ == "__main__":
    db.pool.open()
    try:
        main()
    finally:
        db.pool.close()
