"""The hours rules: fortnights, missing days, saving, history and undo.

A shift is a small dict, the same shape in the database history, the website and the bot:
    {"status": "worked", "start": "08:00", "lunch_from": "12:30", "lunch_to": "13:00", "finish": "18:00"}
    {"status": "off"}
    None  -> not logged
Every function takes user_id, and every query filters by it.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta

from psycopg.types.json import Jsonb

from app import config
from app.shift_parser import ShiftError, merge, missing, parse, to_min, to_str, worked_minutes

OFF = {"status": "off"}
TIMES = ("start", "lunch_from", "lunch_to", "finish")


_clock = ContextVar("clock", default=None)


@contextmanager
def at(moment):
    """Treat `moment` as now. Used for messages that arrive late."""
    token = _clock.set(moment)
    try:
        yield
    finally:
        _clock.reset(token)


def now():
    return _clock.get() or datetime.now(config.TZ)


def today():
    return now().date()


def fortnight_of(day, anchor):
    """First day of the fortnight that contains `day`. Works before the anchor too."""
    return anchor + timedelta(days=(day - anchor).days // 14 * 14)


def hm(minutes):
    return f"{minutes // 60}h {minutes % 60:02d}m"


def clock(t):
    """'12:30' -> '12:30pm', '08:00' -> '8am'"""
    h, m = map(int, t.split(":"))
    return f"{(h - 1) % 12 + 1}{f':{m:02d}' if m else ''}{'am' if h < 12 else 'pm'}"


def span(a, b):
    """'12:30', '13:00' -> '12:30–1pm'. Keeps the first am/pm only when they differ."""
    x, y = clock(a), clock(b)
    return f"{x[:-2] if x[-2:] == y[-2:] else x}–{y}"


def worked(start, finish, lunch_from=None, lunch_to=None):
    """Check typed times and build a shift. Raises ShiftError with a message to show."""
    def clean(label, v):
        if not v:
            return None
        try:
            return datetime.strptime(v.strip(), "%H:%M").strftime("%H:%M")
        except ValueError:
            raise ShiftError(f"{label} isn't a valid time.") from None

    s, f = clean("Start", start), clean("Finish", finish)
    a, b = clean("Lunch start", lunch_from), clean("Lunch end", lunch_to)
    if not s or not f:
        raise ShiftError("Enter both a start and a finish time.")
    if s >= f:
        raise ShiftError("Finish has to be after start, on the same day.")
    if bool(a) != bool(b):
        raise ShiftError("Enter both lunch times, or leave both empty.")
    if a and a >= b:
        raise ShiftError("Lunch has to end after it starts.")
    if a and (a < s or b > f):
        raise ShiftError("Lunch has to be inside your shift.")
    return {"status": "worked", "start": s, "lunch_from": a, "lunch_to": b, "finish": f}


def describe(entry):
    if entry is None:
        return "Not logged"
    if entry["status"] == "off":
        return "Day off"
    lunch = f"lunch {span(entry['lunch_from'], entry['lunch_to'])}" if entry["lunch_from"] else "no lunch"
    return f"{span(entry['start'], entry['finish'])}, {lunch}"


# --- database ---

def _from_row(r):
    if r is None:
        return None
    if r["status"] == "off":
        return dict(OFF)
    t = lambda v: v.strftime("%H:%M") if v else None
    return {"status": "worked", "start": t(r["start_time"]), "lunch_from": t(r["lunch_start"]),
            "lunch_to": t(r["lunch_end"]), "finish": t(r["finish_time"])}


def get(c, user_id, day):
    return _from_row(c.execute("SELECT * FROM shifts WHERE user_id = %s AND work_date = %s",
                               (user_id, day)).fetchone())


def between(c, user_id, first, last):
    rows = c.execute("SELECT * FROM shifts WHERE user_id = %s AND work_date BETWEEN %s AND %s",
                     (user_id, first, last))
    return {r["work_date"]: _from_row(r) for r in rows}


def save(c, user_id, day, new, source):
    """Save, replace or clear (new=None) one day. Returns the history id, or None if unchanged."""
    # Lock this user's row, so two changes at once can't both think they are first.
    c.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
    old = get(c, user_id, day)
    if old == new:
        return None
    if new is None:
        c.execute("DELETE FROM shifts WHERE user_id = %s AND work_date = %s", (user_id, day))
    else:
        c.execute(
            """INSERT INTO shifts VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (user_id, work_date) DO UPDATE SET status = EXCLUDED.status,
                 start_time = EXCLUDED.start_time, lunch_start = EXCLUDED.lunch_start,
                 lunch_end = EXCLUDED.lunch_end, finish_time = EXCLUDED.finish_time""",
            (user_id, day, new["status"], *(new.get(k) for k in TIMES)))
    j = lambda v: None if v is None else Jsonb(v)
    return c.execute("INSERT INTO shift_history (user_id, work_date, old_value, new_value, source) "
                     "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                     (user_id, day, j(old), j(new), source)).fetchone()["id"]


def change(c, user_id, history_id):
    return c.execute("SELECT * FROM shift_history WHERE id = %s AND user_id = %s",
                     (history_id, user_id)).fetchone()


def undo(c, user_id, history_id):
    """Put a day back to how it was before one change. Returns its date, or None if the
    change isn't this user's or the day has been changed again since."""
    c.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))
    h = change(c, user_id, history_id)
    if not h or get(c, user_id, h["work_date"]) != h["new_value"]:
        return None
    save(c, user_id, h["work_date"], h["old_value"], "undo")
    return h["work_date"]


def history(c, user_id, day):
    return c.execute("SELECT * FROM shift_history WHERE user_id = %s AND work_date = %s "
                     "ORDER BY id DESC LIMIT 50", (user_id, day)).fetchall()


# --- the fortnight page ---

def fortnight(c, user, day):
    """Everything the page needs. status is one of:
    worked, off, usual_off, missing, today, upcoming, before"""
    this_day = today()
    start = fortnight_of(day, user["fortnight_start"])
    first = c.execute("SELECT min(work_date) AS d FROM shifts WHERE user_id = %s",
                      (user["id"],)).fetchone()["d"]
    tracking = min(first or user["tracking_from"], user["tracking_from"])
    entries = between(c, user["id"], start, start + timedelta(days=13))

    days = []
    for i in range(14):
        d = start + timedelta(days=i)
        e = entries.get(d)
        if e:
            status = e["status"]
        elif d.weekday() in user["days_never_worked"]:
            status = "usual_off"
        elif d > this_day:
            status = "upcoming"
        elif d == this_day:
            status = "today"
        elif d < tracking:
            status = "before"
        else:
            status = "missing"
        days.append({"date": d, "entry": e, "status": status, "is_today": d == this_day,
                     "minutes": worked_minutes(e) if status == "worked" else 0})

    # One time scale for the whole page, so shift lengths can be compared by eye.
    shifts = [d["entry"] for d in days if d["status"] == "worked"]
    lo = min([6] + [to_min(e["start"]) // 60 for e in shifts])
    hi = max([20] + [-(-to_min(e["finish"]) // 60) for e in shifts])
    pct = lambda t: round((to_min(t) - lo * 60) / ((hi - lo) * 60) * 100, 2)
    for d in days:
        if d["status"] == "worked":
            e = d["entry"]
            spans = ([(e["start"], e["lunch_from"]), (e["lunch_to"], e["finish"])]
                     if e["lunch_from"] else [(e["start"], e["finish"])])
            d["bars"] = [(pct(a), round(pct(b) - pct(a), 2)) for a, b in spans if a != b]
    ticks = [(round((h - lo) / (hi - lo) * 100, 2), f"{(h - 1) % 12 + 1}{'am' if h < 12 else 'pm'}")
             for h in range(lo - lo % 3 + 3, hi, 3)]

    weeks = [days[:7], days[7:]]
    return {"start": start, "end": start + timedelta(days=13), "ticks": ticks,
            "weeks": [{"days": w, "minutes": sum(d["minutes"] for d in w)} for w in weeks],
            "minutes": sum(d["minutes"] for d in days),
            "missing": [d["date"] for d in days if d["status"] == "missing"],
            "prev": start - timedelta(days=14) if start > tracking else None,
            "next": start + timedelta(days=14) if start + timedelta(days=14) <= this_day else None,
            "is_current": start <= this_day <= start + timedelta(days=13)}


# --- typing a shift in words, using the same parser as the bot ---

MANY = "That has more than one day in it, so nothing was saved. Send each day on its own, like monday 9-5 no lunch."
ASK = {"start": "Add your start and finish times, like 8-6.",
       "finish": "Add your finish time, like 8-6.",
       "lunch_from": "Add when lunch was, like lunch 12:30-1, or say no lunch.",
       "lunch_to": "Add how long lunch was, like lunch 12:30-1 or 30 min lunch."}


def as_draft(entry):
    """A saved shift in the form the parser can change one detail of."""
    if not entry or entry["status"] != "worked":
        return {}
    d = {k: entry[k] for k in TIMES if entry[k]}
    return d if "lunch_from" in d else {**d, "no_lunch": True}


def from_text(c, user_id, text):
    """Read something like 'monday 8-6 lunch 12:30-1'. Returns (date, shift) or raises ShiftError."""
    p = parse(text, today())
    if p.many:
        raise ShiftError(MANY)
    if p.unclear:
        raise ShiftError("Some of those numbers aren't clear, so nothing was saved. Try 8-6 lunch 12:30-1.")
    day = p.day or today()
    if day > today():
        raise ShiftError("That day hasn't happened yet.")
    if p.off:
        return day, dict(OFF)
    if not p.has_data:
        raise ShiftError("Type your hours, like 8-6 lunch 12:30-1, or monday off.")
    draft = merge(as_draft(get(c, user_id, day)), p)
    need = missing(draft)
    if need:
        raise ShiftError(f"Nothing saved for {day:%A} {day.day} {day:%b} yet. {ASK[need]}")
    return day, worked(*(draft.get(k) for k in ("start", "finish", "lunch_from", "lunch_to")))
