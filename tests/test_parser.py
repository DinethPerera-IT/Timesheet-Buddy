"""Reading hours written in plain English. Wrong guesses here become wrong pay, so when a message
is unclear the right answer is to refuse it."""
from datetime import date

import pytest

from app.shift_parser import ShiftError, merge, parse

TUE = date(2026, 12, 22)


@pytest.mark.parametrize("text,start,lf,lt,finish", [
    ("8-6 lunch was taken at 12:30 for 30 min", "08:00", "12:30", "13:00", "18:00"),
    ("8-6 lunch was taken at 12:30", "08:00", "12:30", None, "18:00"),
    ("8-6 lunch 12:30-1", "08:00", "12:30", "13:00", "18:00"),
    ("lunch 12-1, worked 8-6", "08:00", "12:00", "13:00", "18:00"),
    ("I worked from 8am to 6pm and had lunch at 1 for half an hour", "08:00", "13:00", "13:30", "18:00"),
    ("started at 8, finished at 6, lunch at 12:30 for an hour", "08:00", "12:30", "13:30", "18:00"),
    ("0800-1800 lunch 1230-1300", "08:00", "12:30", "13:00", "18:00"),
    ("8.30 till 5.15 no lunch", "08:30", None, None, "17:15"),
    ("5-9 no break", "17:00", None, None, "21:00"),
    ("half past 8 to 5 no lunch", "08:30", None, None, "17:00"),
])
def test_times(text, start, lf, lt, finish):
    p = parse(text, TUE)
    d = merge({}, p)
    assert not p.unclear
    assert (d.get("start"), d.get("lunch_from"), d.get("lunch_to"), d.get("finish")) == (start, lf, lt, finish)


@pytest.mark.parametrize("text,day", [
    ("tuesday off", "2026-12-22"), ("monday off", "2026-12-21"), ("wednesday off", "2026-12-16"),
    ("last tuesday off", "2026-12-15"), ("last monday off", "2026-12-21"),
    ("next monday off", "2026-12-28"), ("next tuesday off", "2026-12-29"), ("this friday off", "2026-12-25"),
    ("tomorrow off", "2026-12-23"), ("yesterday off", "2026-12-21"), ("today off", "2026-12-22"),
    ("mon 21 dec off", "2026-12-21"), ("yesterday (monday) off", "2026-12-21"), ("21/12 monday off", "2026-12-21"),
])
def test_days(text, day):
    p = parse(text, TUE)
    assert p.off and not p.unclear and p.day == date.fromisoformat(day)


@pytest.mark.parametrize("text", [
    "monday 8-6 tuesday 9-5", "monday 8-6 no lunch tuesday 9-5 no lunch", "mon-fri 9-5 no lunch",
    "monday and tuesday 9-5 no lunch", "monday tuesday off", "saturday 8-6 no lunch, sunday off",
    "yesterday and today 9-5 no lunch", "21 dec and 22 dec off", "21/12 and 22/12 off", "wed 21 dec off",
    "all week off", "off next week", "every day 9-5 no lunch", "weekdays 9-5 no lunch", "off this weekend",
])
def test_more_than_one_day_is_refused(text):
    p = parse(text, TUE)
    assert p.many and p.unclear and not p.has_data and not p.off


def test_a_second_shift_is_not_a_lunch():
    with pytest.raises(ShiftError, match="lunch 8 hours"):
        merge({}, parse("8-6 9-5", TUE))
