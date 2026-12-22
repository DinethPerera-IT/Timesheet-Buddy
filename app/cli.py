"""Admin commands, run inside the container:

    python -m app.cli invite                       print a single-use sign up link
    python -m app.cli reset-link you@example.com   print a password reset link
    python -m app.cli import-hours you@example.com < hours.json   check only
    python -m app.cli import-hours you@example.com --save < hours.json
"""
import argparse
import json
import sys
from datetime import date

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


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("invite")
    sub.add_parser("reset-link").add_argument("email")
    im = sub.add_parser("import-hours")
    im.add_argument("email")
    im.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)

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
