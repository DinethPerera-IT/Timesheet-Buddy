"""Turns plain-English shift messages into times. No Discord/WhatsApp code here,
so any front end can reuse it.

    "8-6 lunch was taken at 12:30"  ->  start 8, finish 6, lunch_from 12:30
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}

DAY_RE = re.compile(
    r"\b(?:on\s+)?(?:(last|next|this|coming)\s+)?(mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs?(?:day)?)?"
    r"|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b")
DMY_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b")
DMON_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(MONTHS) + r")[a-z]*\b")

# Words that mean several days, or a day this can't work out.
MANY_RE = re.compile(r"\b(?:yesterday|today|tonight|tomorrow|(?:every|each)\s*day|everyday|weekdays?|weekends?"
                     r"|(?:this|last|next|all|whole|the|every)\s+(?:week|fortnight|month))\b")

TIME = r"(?<![\d:.])(\d{1,2}[:.]\d{2}|\d{4}|\d{1,2})\s*(am|pm)?(?![\d:.]*\d)"
TIME_RE = re.compile(TIME)
RANGE_RE = re.compile(TIME + r"\s*(?:-|to|till|til|until)\s*" + TIME)

LUNCH = r"(?:lunch|break|smoko)"
NO_LUNCH_RE = re.compile(
    r"\b(?:no|without(?: a| any)?|skipped(?: my)?|worked through(?: my)?"
    r"|(?:didn'?t|did not) (?:have|take|get)(?: a| any| my)?)\s+" + LUNCH + r"\b")
OFF_RE = re.compile(
    r"\b(?:day off|off|(?:didn'?t|did not|wasn'?t|not) work(?:ing)?|sick|no work)\b")
LUNCH_RE = re.compile(r"\b" + LUNCH + r"\b")
START_RE = re.compile(r"\b(?:start(?:ed)?|began|begin|from|clocked in|in at)\b")
FINISH_RE = re.compile(r"\b(?:finish(?:ed)?|end(?:ed)?|till|til|until|left|clocked (?:off|out)|knocked off)\b")
BACK_RE = re.compile(r"\b(?:back|returned)\b")
FIX_RE = re.compile(r"\b(?:actually|sorry|wrong|mistake|fix|change|edit|correct(?:ion)?|meant|should be)\b")


@dataclass
class Parsed:
    times: dict = field(default_factory=dict)   # field -> list of possible minutes-of-day
    lunch_minutes: int | None = None
    no_lunch: bool = False
    off: bool = False
    day: date | None = None
    is_fix: bool = False
    unclear: bool = False    # numbers we could not place: ask, never guess
    many: bool = False       # more than one day in the message. Also sets unclear

    @property
    def has_data(self):
        return bool(self.times) or self.lunch_minutes is not None or self.no_lunch


def options(num, ampm):
    """Possible minutes-of-day for a written time. '6' could be 6am or 6pm."""
    if re.search(r"[:.]", num):
        h, m = map(int, re.split(r"[:.]", num))
    elif len(num) == 4:
        h, m = int(num[:2]), int(num[2:])
    else:
        h, m = int(num), 0
    if h > 23 or m > 59 or (ampm and not 1 <= h <= 12):
        return None
    if ampm:
        return [(h % 12 + (12 if ampm == "pm" else 0)) * 60 + m]
    if h == 0 or h > 12 or num.startswith("0"):
        return [h * 60 + m]
    return [h % 12 * 60 + m, (h % 12 + 12) * 60 + m]


def _normalise(text):
    t = text.lower().replace("’", "'").replace("–", "-").replace("—", "-")
    t = re.sub(r"\b([ap])\.?\s?m\b\.?", r"\1m", t)
    t = re.sub(r"(\d)([ap])\b(?!m)", r"\1\2m", t)
    t = re.sub(r"\b(?:noon|midday)\b", "12:00pm", t)
    t = re.sub(r"\bhalf past (\d{1,2})\b", r"\1:30", t)
    t = re.sub(r"\bquarter past (\d{1,2})\b", r"\1:15", t)
    t = re.sub(r"\bquarter to (\d{1,2})\b",
               lambda m: f"{(int(m[1]) - 2) % 12 + 1}:45", t)
    return t


def _named_day(m, today):
    """The date for a weekday name. A plain "monday" is the latest one, today included."""
    which, wd = m[1], DAYS[m[2][:3]]
    back = (today.weekday() - wd) % 7
    if which in ("next", "coming"):
        return today + timedelta(days=(wd - today.weekday()) % 7 or 7)
    if which == "this":
        return today + timedelta(days=wd - today.weekday())
    if which == "last" and back == 0:
        return today - timedelta(days=7)
    return today - timedelta(days=back)


def _find_day(t, today):
    """(text without the day, day or None, True if the date is impossible)"""
    for word, days in (("yesterday", -1), ("tomorrow", 1), ("today", 0)):
        m = re.search(rf"\b{word}\b", t)
        if m:
            return t[:m.start()] + " " + t[m.end():], today + timedelta(days=days), False
    for rx in (DMON_RE, DMY_RE):
        m = rx.search(t)
        if m:
            mon = MONTHS[m[2]] if rx is DMON_RE else int(m[2])
            yr = int(m[3]) if rx is DMY_RE and m[3] else None
            try:
                d = date(yr or today.year, mon, int(m[1]))
                # "28 dec" typed in January means last year. "25 dec" typed on the 22nd means
                # a day that hasn't happened yet, which the caller refuses.
                if (d - today).days > 180 and not yr:
                    d = date(today.year - 1, mon, int(m[1]))
            except ValueError:
                return t, None, True
            return t[:m.start()] + " " + t[m.end():], d, False
    m = DAY_RE.search(t)
    if m:
        return t[:m.start()] + " " + t[m.end():], _named_day(m, today), False
    return t, None, False


def _take_day(t, today):
    """(text without the day, day, bad date, more than one day)"""
    t, d, bad = _find_day(t, today)
    if d:   # "wed 23 dec" and "yesterday (monday)" name one day twice, which is fine
        t = DAY_RE.sub(lambda m: " " if DAYS[m[2][:3]] == d.weekday() else m[0], t)
    many = any(rx.search(t) for rx in (MANY_RE, DAY_RE, DMON_RE, DMY_RE)) if not bad else False
    return t, d, bad, many


def _take_duration(t):
    for rx, fn in (
        (r"\b(?:an? )?hour and a half\b", lambda m: 90),
        (r"\bhalf(?: an?)?[ -]hour\b", lambda m: 30),
        (r"\b(\d(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", lambda m: round(float(m[1]) * 60)),
        (r"\b(?:an|one) hour\b", lambda m: 60),
        (r"\b(\d{1,3})\s*-?\s*(?:minutes?|mins?|m)\b", lambda m: int(m[1])),
        (r"(?<![\d:.-])\b(\d{2})(?=\s+" + LUNCH + r"\b)",
         lambda m: int(m[1]) if 24 < int(m[1]) <= 90 else None),
        (r"(?<=lunch )(\d{2})\b(?![:.\d])|(?<=break )(\d{2})\b(?![:.\d])",
         lambda m: int(m[1] or m[2]) if 24 < int(m[1] or m[2]) <= 90 else None),
    ):
        m = re.search(rx, t)
        if m and fn(m) is not None:
            return t[:m.start()] + " " + t[m.end():], fn(m)
    return t, None


def parse(text, today, expect=None):
    """expect = the field we just asked about, so a bare '8' can answer it."""
    p = Parsed()
    t = _normalise(text)
    p.is_fix = bool(FIX_RE.search(t))
    t, p.day, bad, p.many = _take_day(t, today)
    p.unclear = bad or p.many
    if p.many:
        return p

    if NO_LUNCH_RE.search(t):
        p.no_lunch = True
        t = NO_LUNCH_RE.sub(" ", t)
    t, mins = _take_duration(t)
    if mins is not None:
        about_lunch = LUNCH_RE.search(t) or expect in ("lunch_from", "lunch_to")
        if about_lunch and 0 < mins <= 180:
            p.lunch_minutes = mins
        else:
            p.unclear = True

    def put(name, opts):
        if opts is None or name in p.times:
            p.unclear = True
        else:
            p.times[name] = opts

    # --- ranges: "8-6", "12:30 to 1" ---
    ranges = list(RANGE_RE.finditer(t))
    pairs = [(options(m[1], m[2]), options(m[3], m[4])) for m in ranges]
    if len(ranges) > 2 or any(None in pr for pr in pairs):
        p.unclear = True
    elif ranges:
        first_is_lunch = bool(LUNCH_RE.search(t[:ranges[0].start()]))
        if len(ranges) == 1 and not first_is_lunch and LUNCH_RE.search(t[ranges[0].end():]):
            # "12-12:30 lunch": short range and no other times
            a, b = pairs[0]
            gap = min((y - x for x in a for y in b if y > x), default=999)
            others = TIME_RE.search(RANGE_RE.sub(" ", t))
            first_is_lunch = gap <= 90 and not others and p.lunch_minutes is None
        for i, (a, b) in enumerate(pairs):
            is_lunch = first_is_lunch if i == 0 else not first_is_lunch
            names = ("lunch_from", "lunch_to") if is_lunch else ("start", "finish")
            put(names[0], a)
            put(names[1], b)
    t2 = RANGE_RE.sub(lambda m: "|" * len(m[0]), t)

    # --- single times: labelled by the nearest keyword ---
    singles = list(TIME_RE.finditer(t2))
    label_after = False
    sticky_lunch = False
    for i, m in enumerate(singles):
        before = t2[singles[i - 1].end() if i else 0:m.start()].split("|")[-1]
        after = t2[m.end():singles[i + 1].start() if i + 1 < len(singles) else len(t2)].split("|")[0]
        # After a range, "8-6 lunch 12:30": the keyword still sits in `before`.
        name = None if label_after else _label(before, sticky_lunch)
        if name is None:
            name = _label(after, False)
            if name and i == 0:
                label_after = True
        if name is None and len(singles) == 1 and not ranges:
            name = expect
        sticky_lunch = bool(LUNCH_RE.search(before) and START_RE.search(before))
        opts = options(m[1], m[2])
        if name is None:
            p.unclear = True
        else:
            put(name, opts)

    if re.search(r"\d", TIME_RE.sub(" ", t2)):
        p.unclear = True
    if not p.has_data and not p.unclear and OFF_RE.search(t):
        p.off = True
    return p


def _label(s, sticky_lunch):
    if BACK_RE.search(s):
        return "lunch_to"
    lunch, start, finish = (rx.search(s) for rx in (LUNCH_RE, START_RE, FINISH_RE))
    if finish and (lunch or sticky_lunch):
        return "lunch_to"
    if lunch:
        return "lunch_from"
    if finish:
        return "finish"
    if start:
        return "start"
    return None


# --- combining a message with what we already know ---------------------------

class ShiftError(ValueError):
    """Message is safe to show to the user."""


def to_min(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def to_str(n):
    return f"{n // 60:02d}:{n % 60:02d}"


def merge(draft, p):
    """Return a new draft (dict of HH:MM strings) with the parsed message applied."""
    d = dict(draft)
    old_len = None
    if d.get("lunch_from") and d.get("lunch_to"):
        old_len = to_min(d["lunch_to"]) - to_min(d["lunch_from"])

    def known(k):
        return to_min(d[k]) if d.get(k) else None

    if "start" in p.times:
        opts = p.times["start"]
        # Prefer 6am-5:59pm when am/pm was not given.
        opts = sorted(opts, key=lambda x: not 360 <= x < 1080)
        fin = p.times.get("finish") or ([known("finish")] if known("finish") else None)
        if fin:
            opts = [o for o in opts if any(f > o for f in fin)]
        if not opts:
            raise ShiftError("The finish time is before the start time. Overnight shifts aren't supported yet.")
        d["start"] = to_str(opts[0])
    start = known("start")

    if "finish" in p.times:
        opts = [o for o in p.times["finish"] if start is None or o > start]
        after = known("lunch_to") if "lunch_to" not in p.times and "lunch_from" not in p.times else None
        opts = [o for o in opts if after is None or o >= after] or opts
        if not opts:
            raise ShiftError("The finish time is before the start time. Overnight shifts aren't supported yet.")
        d["finish"] = to_str(opts[0] if start is not None else opts[-1])
    finish = known("finish")

    if p.no_lunch:
        d.update(lunch_from=None, lunch_to=None, no_lunch=True)
        d.pop("lunch_minutes", None)
    elif p.lunch_minutes is not None or "lunch_from" in p.times or "lunch_to" in p.times:
        d.pop("no_lunch", None)

    lo, hi = start if start is not None else 0, finish if finish is not None else 1440
    if "lunch_from" in p.times:
        opts = [o for o in p.times["lunch_from"] if lo <= o < hi]
        if not opts:
            raise ShiftError("That lunch time is outside your shift.")
        d["lunch_from"] = to_str(min(opts, key=lambda x: abs(x - 750)))
        if "lunch_to" not in p.times:
            d["lunch_to"] = None
            if p.lunch_minutes is None and old_len:
                d["lunch_to"] = to_str(known("lunch_from") + old_len)
    if "lunch_to" in p.times:
        frm = known("lunch_from")
        opts = [o for o in p.times["lunch_to"] if (frm if frm is not None else lo) < o <= hi]
        if not opts:
            raise ShiftError("Lunch has to end after it starts, and before you finish.")
        d["lunch_to"] = to_str(opts[0])
        d.pop("lunch_minutes", None)
    if p.lunch_minutes is not None:
        d["lunch_minutes"] = p.lunch_minutes
        if "lunch_to" not in p.times:
            d["lunch_to"] = None
    if d.get("lunch_minutes") and d.get("lunch_from") and not d.get("lunch_to"):
        d["lunch_to"] = to_str(known("lunch_from") + d.pop("lunch_minutes"))

    s, f, a, b = (known(k) for k in ("start", "finish", "lunch_from", "lunch_to"))
    if s is not None and f is not None and s >= f:
        raise ShiftError("The finish time is before the start time. Overnight shifts aren't supported yet.")
    for x in (a, b):
        if x is not None and ((s is not None and x < s) or (f is not None and x > f)):
            raise ShiftError("That puts lunch outside your shift.")
    if a is not None and b is not None and a >= b:
        raise ShiftError("Lunch has to end after it starts.")
    if a is not None and b is not None and b - a > 180:
        raise ShiftError(f"That would make lunch {(b - a) // 60} hours long.")
    return d


def missing(d):
    """The next thing we still need, or None when the entry is complete."""
    if not d.get("start"):
        return "start"
    if not d.get("no_lunch"):
        if not d.get("lunch_from"):
            return "lunch_from"
        if not d.get("lunch_to"):
            return "lunch_to"
    if not d.get("finish"):
        return "finish"
    return None


def worked_minutes(d):
    total = to_min(d["finish"]) - to_min(d["start"])
    if d.get("lunch_from") and d.get("lunch_to"):
        total -= to_min(d["lunch_to"]) - to_min(d["lunch_from"])
    return total
