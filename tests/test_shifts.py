import io
import json
from datetime import date

import psycopg
import pytest

from app import cli, db, shifts
from app.shift_parser import ShiftError
from conftest import Person

FULL = {"status": "worked", "start": "08:00", "lunch_from": "12:30", "lunch_to": "13:00", "finish": "18:00"}
OFF = {"status": "off"}


def row(html, label):
    """The part of the page for one day."""
    return html.split(f'<span class="date">{label}</span>')[1].split("</li>")[0]


# --- keeping people apart ---

def test_people_cannot_see_or_change_each_others_hours(ana, ben):
    ana.post("/type", {"text": "8-6 lunch 12:30-1"})
    change = shifts_history(ana)[0]["id"]
    assert "Not logged yet" in ben.get("/day/2026-12-22").text and "8am" not in ben.get("/").text
    assert "Saved" not in ben.get(f"/?saved={change}").text
    assert ben.post("/undo", {"change": change}).status_code == 403
    ben.post("/day/2026-12-22", {"action": "off"})
    assert ana.shift("2026-12-22") == FULL and ben.shift("2026-12-22") == OFF
    data = ben.get("/account/data.json").json()
    assert data["shifts"] == {"2026-12-22": OFF} and "ana" not in json.dumps(data)


def shifts_history(p, day="2026-12-22"):
    with db.pool.connection() as c:
        return shifts.history(c, p.id, date.fromisoformat(day))


# --- logging ---

@pytest.mark.parametrize("text,day,want", [
    ("8-6 lunch 12:30-1", "2026-12-22", FULL),
    ("yesterday 8-6 lunch was at 12:30 for 30 min", "2026-12-21", FULL),
    ("18/12 8-6 no lunch", "2026-12-18", {**FULL, "lunch_from": None, "lunch_to": None}),
    ("friday off", "2026-12-18", OFF),
])
def test_type_hours(ana, text, day, want):
    r = ana.post("/type", {"text": text})
    assert r.status_code == 200 and "Saved" in r.text and ana.shift(day) == want


@pytest.mark.parametrize("text", ["8-6", "8-6 lunch 12:30", "8 6 12", "hello", "6pm-8am no lunch", "8-6 lunch 7-7:30",
                                  "25 dec 8-6 no lunch", "finish 5:30"])
def test_unclear_or_impossible_hours_save_nothing(ana, text):
    r = ana.post("/type", {"text": text})
    assert r.status_code == 400 and f'value="{text}"' in r.text and shifts_history(ana) == []
    assert ana.shift("2026-12-22") is None


def test_fix_one_detail(ana):
    ana.post("/type", {"text": "8-6 lunch 12:30-1"})
    ana.post("/type", {"text": "finish 5:30"})
    assert ana.shift("2026-12-22") == {**FULL, "finish": "17:30"}


@pytest.mark.parametrize("bad", [
    {"start": "08:00"}, {"finish": "18:00"}, {}, {"start": "18:00", "finish": "08:00"}, {"start": "08:00", "finish": "08:00"},
    {"start": "08:00", "finish": "18:00", "lunch_from": "12:00"},
    {"start": "08:00", "finish": "18:00", "lunch_from": "13:00", "lunch_to": "12:00"},
    {"start": "08:00", "finish": "18:00", "lunch_from": "07:00", "lunch_to": "09:00"},
    {"start": "08:00", "finish": "18:00", "lunch_from": "17:30", "lunch_to": "18:30"},
    {"start": "nope", "finish": "18:00"}, {"start": "08:00", "finish": "24:30"},
])
def test_day_page_checks_times(ana, bad):
    assert ana.post("/day/2026-12-21", bad).status_code == 400
    assert ana.shift("2026-12-21") is None


def test_the_database_itself_refuses_bad_shifts(ana):
    for bad in ({**FULL, "finish": "07:00"}, {**FULL, "lunch_to": None}, {**FULL, "start": None}, {**FULL, "status": "off"}):
        with pytest.raises(psycopg.errors.CheckViolation), db.pool.connection() as c:
            shifts.save(c, ana.id, date(2026, 12, 21), bad, "website")


def test_future_and_nonsense_days(ana):
    for d in ("2026-12-23", "1999-01-01", "abc", "2026-02-30"):
        assert ana.get(f"/day/{d}").status_code == 404
        assert ana.post(f"/day/{d}", {"action": "off"}).status_code == 404
    assert ana.get("/?day=9999-12-31").status_code == 404


def test_script_in_a_name_is_shown_as_text(ana):
    ana.post("/setup", {"name": "<script>x</script>", "initials": "x", "start": "2026-12-14"})
    assert "<script>" not in ana.get("/account").text


# --- missing days ---

def test_missing_is_not_a_day_off():
    p = Person("cat@example.com", never=["6"])
    p.post("/type", {"text": "monday 14 dec 8-6 lunch 12:30-1"})
    p.post("/type", {"text": "15 dec off"})
    html = p.get("/").text
    assert "9h 30m" in row(html, "Mon 14") and "Day off" in row(html, "Tue 15")
    assert "Not logged" in row(html, "Wed 16") and "Usual day off" in row(html, "Sun 20")
    assert "Log today" in row(html, "Tue 22")
    assert "5 days not logged yet" in html   # Wed to Sat, and Mon 21
    assert "Not logged" not in row(html, "Wed 23")


def test_days_before_joining_are_not_missing(ana):
    f = ana.get("/?day=2026-12-01").text
    assert "not logged yet" not in f and "Before you started" in f


def test_fortnights_repeat_both_ways():
    a = date(2026, 12, 14)
    assert shifts.fortnight_of(date(2026, 12, 27), a) == a
    assert shifts.fortnight_of(date(2026, 12, 28), a) == date(2026, 12, 28)
    assert shifts.fortnight_of(date(2026, 12, 13), a) == date(2026, 11, 30)


def test_totals(ana):
    ana.post("/type", {"text": "14 dec 8-6 lunch 12:30-1"})
    ana.post("/type", {"text": "9-5:15 no lunch"})
    html = ana.get("/").text
    assert '<p class="total">17h 45m</p>' in html and "8h 15m" in row(html, "Tue 22")


# --- history and undo ---

def test_history_and_undo(ana):
    ana.post("/day/2026-12-21", {"start": "08:00", "finish": "18:00", "lunch_from": "12:30", "lunch_to": "13:00"})
    ana.post("/day/2026-12-21", {"start": "08:00", "finish": "18:00", "lunch_from": "12:30", "lunch_to": "13:00"})
    assert len(shifts_history(ana, "2026-12-21")) == 1   # saving the same thing isn't a change
    ana.post("/day/2026-12-21", {"action": "off"})
    first, second = [h["id"] for h in reversed(shifts_history(ana, "2026-12-21"))]
    assert ana.post("/undo", {"change": first}).status_code == 403   # out of date, so refused
    ana.post("/undo", {"change": second})
    assert ana.shift("2026-12-21") == FULL
    ana.post("/day/2026-12-21", {"action": "clear"})
    assert ana.shift("2026-12-21") is None
    assert [h["source"] for h in shifts_history(ana, "2026-12-21")] == ["website", "undo", "website", "website"]
    assert "Undone" in ana.get("/day/2026-12-21").text


# --- importing from the Discord bot ---

def test_import(ana, monkeypatch, capsys):
    bot = {"2026-12-14": {k: v for k, v in FULL.items() if k != "status"}, "2026-12-15": None,
           "2026-12-16": {"start": "8:00", "finish": "17:00", "lunch_from": None, "lunch_to": None},
           "2026-12-17": {"start": "18:00", "finish": "08:00"}, "oops": None, "2026-12-18": "text"}
    def run(*extra):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(bot)))
        cli.main(["import-hours", "ana@example.com", *extra])
        return capsys.readouterr().out
    assert "Would save: 3" in run() and ana.shift("2026-12-14") is None
    assert "Saved: 3   Already the same: 0   Skipped: 3" in run("--save")
    assert ana.shift("2026-12-14") == FULL and ana.shift("2026-12-15") == OFF
    assert "Saved: 0   Already the same: 3" in run("--save")


def test_worked_messages():
    with pytest.raises(ShiftError, match="after start"):
        shifts.worked("18:00", "08:00")


def test_health(ana):
    assert ana.get("/healthz").json() == {"status": "ok"}


def test_dates_around_new_year():
    from app.shift_parser import parse
    assert parse("28 dec off", date(2027, 1, 3)).day == date(2026, 12, 28)
    assert parse("25 dec off", date(2026, 12, 22)).day == date(2026, 12, 25)
    assert parse("2/1 off", date(2027, 1, 3)).day == date(2027, 1, 2)


def test_import_reads_midnight_lunch_as_no_lunch(ana):
    old = {"start": "08:00", "finish": "13:00", "lunch_from": "00:00", "lunch_to": "00:00"}
    with db.pool.connection() as c:
        assert cli.import_hours(c, ana.id, {"2026-12-20": old}) == (1, 0, [])
    assert ana.shift("2026-12-20") == {"status": "worked", "start": "08:00", "lunch_from": None,
                                       "lunch_to": None, "finish": "13:00"}
    half = {**old, "lunch_to": "00:30"}
    with db.pool.connection() as c:
        saved, _, bad = cli.import_hours(c, ana.id, {"2026-12-19": half})
    assert saved == 0 and len(bad) == 1
    with pytest.raises(ShiftError):
        shifts.worked("08:00", "13:00", "00:00", "00:00")
