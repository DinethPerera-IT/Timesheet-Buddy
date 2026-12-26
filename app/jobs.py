"""What the bot sends without being asked: the nightly reminder, and the finished timesheet.

The worker calls run_due() a few times a minute. Each job is written to job_runs in the same step
that queues its message, so a restart can't lose one or send it twice.
"""
import logging
from datetime import datetime, time, timedelta

from app import bot, config, db, shifts, timesheet, whatsapp

log = logging.getLogger("timesheet.jobs")
WINDOW = timedelta(hours=23, minutes=50)   # WhatsApp's 24 hours, with a little to spare
LATE = timedelta(days=3)                   # a timesheet is still worth sending this late

PEOPLE = f"""SELECT {whatsapp.PERSON}, t.* FROM users u JOIN settings t ON t.user_id = u.id
            WHERE u.wa_user_id IS NOT NULL AND NOT u.wa_stopped AND (t.remind OR t.deliver)"""


def on(day, at):
    return datetime.combine(day, at, config.TZ)


def first_time(c, user, kind, day):
    return bool(c.execute("INSERT INTO job_runs (user_id, kind, for_date) VALUES (%s, %s, %s) "
                          "ON CONFLICT DO NOTHING RETURNING 1", (user["id"], kind, day)).fetchone())


def can_chat(user, now):
    """Within 24 hours of their last message. After that only approved templates are allowed."""
    return bool(user["wa_last_in"]) and now - user["wa_last_in"] < WINDOW


def remind(c, user, now):
    """Ask about today, unless it's already logged. Only ever sent on the same day."""
    today, due = now.date(), on(now.date(), user["remind_at"])
    if not user["remind"] or now < due or user["wa_linked_at"] >= due:
        return
    busy = c.execute("SELECT 1 FROM conversations WHERE user_id = %s AND draft <> '{}' "
                     "AND updated_at > now() - interval '10 minutes'", (user["id"],)).fetchone()
    if busy or not first_time(c, user, "reminder", today):   # don't interrupt someone mid-answer
        return
    if shifts.get(c, user["id"], today) or today.weekday() in user["days_never_worked"]:
        return
    say = bot.reminder(c, user, today)
    whatsapp.queue(c, user, say if can_chat(user, now) else say.outside, once=True, expires=on(today, time(23, 59, 59)))


def deliver(c, user, now):
    """Send the finished fortnight, on its last day at the time they chose."""
    start = shifts.fortnight_of(now.date(), user["fortnight_start"])
    for first in (start, start - timedelta(days=14)):
        due = on(first + timedelta(days=13), user["deliver_at"])
        if not user["deliver"] or not due <= now <= due + LATE or user["wa_linked_at"] >= due:
            continue
        f = shifts.fortnight(c, user, first)
        if all(d["status"] in ("before", "usual_off") for w in f["weeks"] for d in w["days"]):
            continue
        if first_time(c, user, "timesheet", first):
            if can_chat(user, now):
                for say in bot.sheet(c, user, first):
                    whatsapp.queue(c, user, say)
            else:
                whatsapp.queue(c, user, bot.sheet_ready(f))


def run_due():
    now = shifts.now()
    with db.pool.connection() as c:
        people = c.execute(PEOPLE).fetchall()
    for user in people:
        for job in (remind, deliver):
            try:   # one person's problem must not stop anyone else's messages
                with db.pool.connection() as c:
                    # Read again with a lock, in case they've just changed something.
                    user = c.execute(PEOPLE + " AND u.id = %s FOR UPDATE OF u", (user["id"],)).fetchone()
                    if not user:
                        break
                    job(c, user, now)
            except Exception:
                log.exception("%s failed for user %s", job.__name__, user and user["id"])
