"""What the bot says. Nothing here knows about WhatsApp's API, so it's easy to test.

reply(c, user, text, button, now) makes any changes and returns a list of Say(text, buttons).
"""
from dataclasses import dataclass, field
from datetime import date, timedelta

from psycopg.types.json import Jsonb

from app import shifts, timesheet
from app.shift_parser import ShiftError, merge, missing, parse, worked_minutes

YES = {"yes", "y", "yep", "yeah", "yup", "ya", "i worked", "worked"}
NO = {"no", "n", "nah", "nope"}
LATER = {"later", "log it later", "not now", "cancel"}
ASK = {
    "start": "What time did you start?",
    "lunch_from": "What time did lunch start? Or say *no lunch*.",
    "lunch_to": "When did lunch end, or how long was it?",
    "finish": "What time did you finish?",
}
HELP = (
    "Text me your hours, like *8-6 lunch 12:30-1*.\n\n"
    "Another day: *monday 9-5 no lunch*\n"
    "Day off: *off*, or *yesterday off*\n"
    "Fix the last one: *finish 5:30*\n"
    "Take it back: *undo*\n"
    "See your fortnight: *hours*\n"
    "Get the files: *timesheet* or *last timesheet*\n"
    "No reminders: *stop*"
)


@dataclass
class Say:
    text: str
    buttons: list = field(default_factory=list)   # up to 3 of (id, title up to 20 letters)
    file: tuple | None = None        # (exports id, "pdf" or "xlsx"), with text as the caption
    template: tuple | None = None    # (name, [values]), for messages outside WhatsApp's 24 hours
    outside: "Say | None" = None     # what to send instead when outside the 24 hours


def nice(d):
    return f"{d:%A} {d.day} {d:%b}"


def short(days):
    more = f" and {len(days) - 5} more" if len(days) > 5 else ""
    return ", ".join(f"{d:%a} {d.day} {d:%b}" for d in days[:5]) + more


# --- remembering the conversation ---

def load(c, user_id):
    r = c.execute("SELECT day, draft, asking, last_day, updated_at > now() - interval '20 hours' AS fresh "
                  "FROM conversations WHERE user_id = %s", (user_id,)).fetchone()
    if not r:
        return {"day": None, "draft": {}, "asking": False, "last_day": None}
    if not r["fresh"]:
        r.update(day=None, draft={}, asking=False)
    return r


def store(c, user_id, day=None, draft=None, asking=False, last_day=None):
    c.execute("""INSERT INTO conversations VALUES (%s, %s, %s, %s, %s, now())
                 ON CONFLICT (user_id) DO UPDATE SET day = EXCLUDED.day, draft = EXCLUDED.draft,
                   asking = EXCLUDED.asking, updated_at = now(),
                   last_day = coalesce(EXCLUDED.last_day, conversations.last_day)""",
              (user_id, day, Jsonb(draft or {}), asking, last_day))


# --- replies ---

def saved(c, user, day, entry):
    history_id = shifts.save(c, user["id"], day, entry, "whatsapp")
    store(c, user["id"], last_day=day)
    text = f"{'✅ Saved' if history_id else '✅ Already saved'} *{nice(day)}*: {shifts.describe(entry)}."
    if entry["status"] == "worked":
        text += f"\n{shifts.hm(worked_minutes(entry))} worked."
    gaps = [d for d in shifts.fortnight(c, user, shifts.today())["missing"] if d != day]
    if gaps:
        text += f"\n\nNot logged yet: {short(gaps)}."
    buttons = [("undo:%d" % history_id, "Undo")] if history_id else []
    if entry["status"] == "worked":
        buttons.append((f"fix:{day}", "Fix it"))
    first = shifts.fortnight_of(day, user["fortnight_start"])
    if history_id and first + timedelta(days=13) <= shifts.today() and timesheet.is_stale(c, user, first):
        text += f"\n\nThat changes your timesheet for {timesheet.dates(first)}, so your last copy is out of date."
        buttons.append((f"sheet:{first}", "Send a new copy"))
    return [Say(text, buttons)]


def ask_day(c, user, day):
    store(c, user["id"], day=day)
    when = "today" if day == shifts.today() else "that day"
    return [Say(f"Did you work {when} ({nice(day)})?\nYou can send it all at once, like *8-6 lunch 12:30-1*.",
                [(f"worked:{day}", "I worked"), (f"off:{day}", "Day off"), ("later", "Log it later")])]


def reminder(c, user, day):
    """The nightly question. Also lists other days that aren't logged."""
    say = ask_day(c, user, day)[0]
    gaps = shifts.fortnight(c, user, day)["missing"]
    if gaps:
        say.text += f"\n\nAlso not logged yet: {short(gaps)}."
    say.outside = Say("", say.buttons, template=("timesheet_reminder", [nice(day), short(gaps) if gaps else "none"]))
    return say


def sheet(c, user, day):
    """The timesheet files for the fortnight that contains `day`."""
    export = timesheet.make(c, user, day)
    data = export["data"]
    text = f"Your timesheet for {timesheet.dates(data['start'])}.\nTotal: {shifts.hm(data['minutes'])}."
    gaps = [d for d in timesheet.not_recorded(data) if d <= shifts.today()]
    if gaps:
        text += f"\n\n⚠️ Not recorded: {short(gaps)}. Send those hours and I'll make a new copy."
    kinds = {"both": ("pdf", "xlsx")}.get(user["file_format"], (user["file_format"],))
    return [Say("" if i else text, file=(export["id"], k)) for i, k in enumerate(kinds)]


def sheet_ready(f):
    return Say("", [(f"sheet:{f['start']}", "Send it")],
               template=("timesheet_ready", [timesheet.dates(f["start"]), shifts.hm(f["minutes"])]))


def hours(c, user):
    f = shifts.fortnight(c, user, shifts.today())
    text = (f"*{f['start'].day} {f['start']:%b} to {f['end'].day} {f['end']:%b}*\n"
            f"Week 1: {shifts.hm(f['weeks'][0]['minutes'])}\nWeek 2: {shifts.hm(f['weeks'][1]['minutes'])}\n"
            f"Total: {shifts.hm(f['minutes'])}")
    text += f"\n\nNot logged yet: {short(f['missing'])}." if f["missing"] else "\n\nNo days missing so far."
    return [Say(text)]


def undo(c, user, history_id=None):
    if history_id is None:
        r = c.execute("SELECT id, source FROM shift_history WHERE user_id = %s ORDER BY id DESC LIMIT 1",
                      (user["id"],)).fetchone()
        if not r or r["source"] in ("undo", "import"):
            return [Say("There's nothing to undo.")]
        history_id = r["id"]
    day = shifts.undo(c, user["id"], history_id)
    if not day:
        return [Say("That day has changed since then, so I left it alone. Send the right hours and I'll save them.")]
    store(c, user["id"], last_day=day)
    return [Say(f"Undone. *{nice(day)}* is now: {shifts.describe(shifts.get(c, user['id'], day)).lower()}.")]


def press(c, user, button):
    """A button tap. The value came from outside, so check it like any other input."""
    kind, _, value = button.partition(":")
    if kind == "undo" and value.isdigit() and len(value) < 18:
        return undo(c, user, int(value))
    if kind == "later":
        store(c, user["id"])
        return [Say("No problem. It stays on your list until you log it.")]
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return [Say(HELP)]
    if day > shifts.today():
        return [Say("That day hasn't happened yet.")]
    if kind == "sheet":
        return sheet(c, user, day) if day >= date(2000, 1, 1) else [Say(HELP)]
    if kind == "off":
        return saved(c, user, day, dict(shifts.OFF))
    if kind == "worked":
        store(c, user["id"], day=day, asking=True)
        return [Say(f"*{nice(day)}*: {ASK['start'].lower()}\nOr send it all, like *8-6 lunch 12:30-1*.")]
    if kind == "fix":
        store(c, user["id"], last_day=day)
        return [Say(f"Send what to change for *{nice(day)}*, like *finish 5:30* or *lunch at 1*.")]
    return [Say(HELP)]


def reply(c, user, text, button=None, small_hours=False):
    """small_hours: it's just after midnight, so hours without a day mean yesterday."""
    if button:
        return press(c, user, button)
    low = " ".join(text.strip().lower().rstrip(".!").split())
    now = shifts.today()

    if low in ("stop", "unsubscribe"):
        c.execute("UPDATE users SET wa_stopped = true WHERE id = %s", (user["id"],))
        return [Say("Stopped. I won't message you first any more, so no reminders and no timesheets. You can still text me your hours, "
                    "or send *start* to turn them back on.")]
    if low == "start":
        c.execute("UPDATE users SET wa_stopped = false WHERE id = %s", (user["id"],))
        c.execute("UPDATE settings SET remind = true WHERE user_id = %s", (user["id"],))
        return [Say(f"Reminders are on. I'll ask at {shifts.clock(user['remind_at'].strftime('%H:%M'))} on days you "
                    "haven't logged. Change the time on the website, under WhatsApp.")]
    if low in ("help", "?"):
        return [Say(HELP)]
    if low in ("hours", "missing", "total"):
        return hours(c, user)
    if low in ("timesheet", "my timesheet", "send timesheet", "this timesheet", "pdf", "excel"):
        return sheet(c, user, now)
    if low in ("last timesheet", "previous timesheet", "old timesheet"):
        return sheet(c, user, now - timedelta(days=14))
    if low == "undo":
        return undo(c, user)
    if low in LATER:
        return press(c, user, "later")

    s = load(c, user["id"])
    step = missing(s["draft"]) if s["day"] and (s["draft"] or s["asking"]) else None
    if low == "back" and step:
        d = dict(s["draft"])
        filled = [k for k in shifts.TIMES if d.get(k)]
        if not d.pop("no_lunch", None) and filled:
            d.pop(filled[-1])
        d.pop("lunch_minutes", None)
        store(c, user["id"], day=s["day"], draft=d, asking=True)
        return [Say(ASK[missing(d)])]
    if s["day"] and not step:
        if low in YES:
            return press(c, user, f"worked:{s['day']}")
        if low in NO:
            return saved(c, user, s["day"], dict(shifts.OFF))
    if step == "lunch_from" and low in NO | {"none"}:
        low = "no lunch"

    p = parse(low[:300], now, expect=step)
    if p.many:
        return [Say("That has more than one day in it, so I haven't saved anything.\n"
                    "Send each day on its own, like *monday 9-5 no lunch*.")]
    if p.unclear:
        return [Say("Some of those numbers aren't clear, so I haven't saved anything.\n"
                    + (ASK[step] if step else "Try *8-6 lunch 12:30-1*."))]
    if p.day and p.day > now:
        return [Say("That day hasn't happened yet.")]

    default = now - timedelta(days=1) if small_hours else now
    full = "start" in p.times and "finish" in p.times
    if p.day:
        day = p.day
    elif s["day"]:
        day = s["day"]
    elif p.has_data and s["last_day"] and (p.is_fix or not full):
        day = s["last_day"]
    else:
        day = default

    if p.off:
        return saved(c, user, day, dict(shifts.OFF))
    if not p.has_data:
        if step:
            return [Say("I didn't catch that. " + ASK[step])]
        if p.day or s["day"]:
            return ask_day(c, user, day)
        if shifts.get(c, user["id"], default) is None:
            return ask_day(c, user, default)
        return [Say(HELP)]

    base = s["draft"] if s["day"] == day else shifts.as_draft(shifts.get(c, user["id"], day))
    try:
        draft = merge(base, p)
        need = missing(draft)
        if not need:
            entry = shifts.worked(*(draft.get(k) for k in ("start", "finish", "lunch_from", "lunch_to")))
            return saved(c, user, day, entry)
    except ShiftError as e:
        return [Say(f"{e} Nothing saved, so try again.")]
    store(c, user["id"], day=day, draft=draft, asking=True)
    return [Say(f"Got it for *{nice(day)}*. {ASK[need]}")]
