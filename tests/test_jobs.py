"""Reminders, timesheet files and Sunday delivery."""
import io
import re
from datetime import date, datetime, timedelta

import httpx
import openpyxl
import pytest
from pypdf import PdfReader

from app import cli, config, db, jobs, shifts, timesheet, whatsapp
from test_whatsapp import Meta, Phone, count, meta, phone, settings  # noqa: F401  (fixtures)

LAST = "2026-12-27"   # the last day of the test fortnight, a Sunday


@pytest.fixture
def at(monkeypatch):
    """Set the time to 'YYYY-MM-DD HH:MM', NZ time."""
    def go(text):
        t = datetime.fromisoformat(text).replace(tzinfo=config.TZ)
        monkeypatch.setattr(shifts, "now", lambda: shifts._clock.get() or t)
        return t
    return go


def sql(q, *a):
    with db.pool.connection() as c:
        cur = c.execute(q, a)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def ready(ana, phone, meta):  # noqa: F811
    """Connected two weeks ago, last wrote at noon on the 22nd."""
    sql("UPDATE users SET wa_linked_at = '2026-12-10'")
    meta.sent.clear()
    return ana


def run(meta):  # noqa: F811
    """What the worker does. Returns just the new messages."""
    n = len(meta.sent)
    jobs.run_due()
    meta.work()
    return meta.sent[n:]


# --- reminders ---

def test_one_reminder_at_the_chosen_time(ready, meta, at):  # noqa: F811
    at("2026-12-22 19:59")
    assert run(meta) == []
    at("2026-12-22 20:00")
    m, = run(meta)
    text = Phone.words(m)
    assert "Did you work today (Tuesday 22 Dec)?" in text and "Also not logged yet: Mon 14 Dec" in text
    assert [b["reply"]["title"] for b in m["interactive"]["action"]["buttons"]] == ["I worked", "Day off", "Log it later"]
    for t in ("20:01", "21:00", "23:59"):
        at(f"2026-12-22 {t}")
        assert run(meta) == []


def test_the_reply_goes_to_the_day_asked_about(ready, phone, meta, at):  # noqa: F811
    t = at("2026-12-22 20:00")
    run(meta)
    t = at("2026-12-23 07:30")   # answering the next morning
    phone.say("8-6 lunch 12:30-1", when=t)
    assert ready.shift("2026-12-22")["finish"] == "18:00" and ready.shift("2026-12-23") is None


@pytest.mark.parametrize("why", ["logged", "off", "never works", "stopped", "turned off", "not connected", "just connected"])
def test_no_reminder_when(ready, phone, meta, at, why):  # noqa: F811
    {"logged": lambda: phone.say("8-6 lunch 12:30-1"), "off": lambda: phone.say("off"),
     "never works": lambda: sql("UPDATE settings SET days_never_worked = '{1}'"),
     "stopped": lambda: phone.say("stop"), "turned off": lambda: sql("UPDATE settings SET remind = false"),
     "not connected": lambda: ready.post("/account/whatsapp", {"action": "disconnect"}),
     "just connected": lambda: sql("UPDATE users SET wa_linked_at = '2026-12-22 20:30+13'")}[why]()
    at("2026-12-22 20:31")
    assert run(meta) == []


def test_a_late_reminder_only_goes_out_the_same_day(ready, meta, at):  # noqa: F811
    at("2026-12-22 23:50")   # the server was off at 8pm
    assert len(run(meta)) == 1
    at("2026-12-24 07:00")   # off all of the 23rd
    assert run(meta) == []


def test_someone_mid_answer_is_not_interrupted(ready, phone, meta, at):  # noqa: F811
    phone.say("monday 8-6")   # now being asked about lunch
    at("2026-12-22 20:00")
    assert run(meta) == []
    sql("UPDATE conversations SET updated_at = now() - interval '11 minutes'")
    assert len(run(meta)) == 1


def test_after_24_hours_it_uses_an_approved_template(ready, phone, meta, at):  # noqa: F811
    at("2026-12-23 20:00")   # last wrote at noon on the 22nd
    m, = run(meta)
    t = m["template"]
    assert m["type"] == "template" and t["name"] == "timesheet_reminder"
    values = [p["text"] for p in t["components"][0]["parameters"]]
    assert values[0] == "Wednesday 23 Dec" and values[1].startswith("Mon 14 Dec")
    assert not any(re.search(r"\n|\t|    ", v) for v in values)   # WhatsApp refuses these
    # Tapping a template's button arrives as a different kind of message.
    off = next(c["parameters"][0]["payload"] for c in t["components"] if c.get("index") == "1")
    meta.post(meta.payload({**phone.message(when=shifts.now()), "type": "button", "button": {"payload": off, "text": "Day off"}}))
    meta.work()
    assert ready.shift("2026-12-23") == {"status": "off"}


def test_templates_match_what_the_bot_sends():
    for t, buttons in zip(cli.TEMPLATES, (3, 1)):
        body, btns = t["components"]
        n = len(set(re.findall(r"{{\d}}", body["text"])))
        assert n == len(body["example"]["body_text"][0]) == 2 and len(btns["buttons"]) == buttons
        assert not re.match(r"\s*{{", body["text"]) and not re.search(r"}}\s*$", body["text"])   # Meta refuses these
        assert all(len(b["text"]) <= 25 for b in btns["buttons"])


def test_a_reminder_that_might_have_been_sent_is_not_sent_again(ready, meta, at):  # noqa: F811
    at("2026-12-22 20:00")
    meta.answers = [httpx.ReadTimeout("no answer")]
    assert run(meta) == []
    sql("UPDATE outbox SET next_at = now()")
    assert run(meta) == [] and count("outbox", "once AND failed") == 1


def test_a_crash_while_sending_a_reminder_does_not_repeat_it(ready, meta, at):  # noqa: F811
    at("2026-12-22 20:00")
    jobs.run_due()
    sql("UPDATE outbox SET started_at = now() WHERE done_at IS NULL")   # the server died right here
    assert run(meta) == []


def test_a_reminder_is_retried_when_it_clearly_did_not_go(ready, meta, at):  # noqa: F811
    at("2026-12-22 20:00")
    meta.answers = [httpx.ConnectError("offline"), 503]
    assert run(meta) == []
    for _ in range(2):
        sql("UPDATE outbox SET next_at = now()")
        got = run(meta)
    assert len(got) == 1


def test_two_workers_send_one_reminder(ready, meta, at):  # noqa: F811
    import threading
    at("2026-12-22 20:00")
    ts = [threading.Thread(target=jobs.run_due) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert count("outbox", "once") == 1


def test_one_persons_problem_does_not_stop_the_others(ready, ben, meta, at, monkeypatch):  # noqa: F811
    Phone(meta, "6421000002", "NZ.2").connect(ben)
    sql("UPDATE users SET wa_linked_at = '2026-12-10'")
    real = jobs.bot.reminder
    monkeypatch.setattr(jobs.bot, "reminder", lambda c, u, d: 1 / 0 if u["id"] == ready.id else real(c, u, d))
    at("2026-12-22 20:00")
    assert [m["to"] for m in run(meta)] == ["6421000002"]


# --- timesheets ---

def fill(person):
    for text in ("14 dec 8-6 lunch 12:30-1", "15 dec 8:10-5:05 no lunch", "16 dec off", "21 dec 9:30-9 lunch 2-2:30"):
        person.post("/type", {"text": text})


def test_files_match_the_website(ready, meta):  # noqa: F811
    fill(ready)
    page = ready.get("/").text
    assert "29h 25m" in page and "Download PDF" in page
    pdf = ready.get("/timesheet/2026-12-14.pdf")
    words = " ".join(PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text().split())
    assert pdf.headers["content-type"] == "application/pdf" and len(PdfReader(io.BytesIO(pdf.content)).pages) == 1
    for w in ("Test Person (TP)", "14 Dec to 27 Dec 2026", "8:10am", "18:25", "11:00", "29:25", "Not recorded", "Day off"):
        assert w in words, w
    x = ready.get("/timesheet/2026-12-14.xlsx").content
    shown, formulas = (openpyxl.load_workbook(io.BytesIO(x), data_only=v).active for v in (True, False))
    total = next(r for r in range(1, 60) if shown.cell(r, 1).value == "Total hours")
    assert shown.cell(total, 6).value == timedelta(hours=29, minutes=25)
    assert str(formulas.cell(total, 6).value).startswith("=")
    assert count("exports") == 1   # both files came from one saved copy


def test_awkward_names_are_safe(ana):
    ana.post("/setup", {"name": '=1+1 "Māia" / Ünal', "initials": "MŪ", "start": "2026-12-14"})
    r = ana.get("/timesheet/2026-12-14.xlsx")
    assert openpyxl.load_workbook(io.BytesIO(r.content)).active["A2"].value.startswith("=1+1") is True
    assert openpyxl.load_workbook(io.BytesIO(r.content)).active["A2"].data_type != "f"
    assert "Māia" in PdfReader(io.BytesIO(ana.get("/timesheet/2026-12-14.pdf").content)).pages[0].extract_text()
    ana.post("/setup", {"name": "W" * 80, "initials": "WWWWW", "start": "2026-12-14"})
    assert ana.get("/timesheet/2026-12-14.pdf").status_code == 200


@pytest.mark.parametrize("url", ["2026-12-14.doc", "nope.pdf", "2027-01-20.pdf", "1900-01-01.pdf", "2026-12-14"])
def test_bad_timesheet_addresses(ana, url):
    assert ana.get(f"/timesheet/{url}").status_code == 404


def test_timesheets_are_private(ana, ben):
    fill(ana)
    words = PdfReader(io.BytesIO(ben.get("/timesheet/2026-12-14.pdf").content)).pages[0].extract_text()
    assert "29:25" not in words
    ben.http.cookies.clear()
    assert "Log in" in ben.get("/timesheet/2026-12-14.pdf").text


def test_sent_on_the_last_day(ready, phone, meta, at):  # noqa: F811
    fill(ready)
    phone.say("off", when=at(f"{LAST} 12:00"))
    at(f"{LAST} 20:29")
    assert run(meta) == []
    at(f"{LAST} 20:30")
    a, b = run(meta)
    assert a["document"] == {"id": "media1", "filename": "Timesheet Test-Person 2026-12-14.pdf", "caption": a["document"]["caption"]}
    assert "Total: 29h 25m." in a["document"]["caption"] and "Not recorded: Thu 17 Dec" in a["document"]["caption"]
    assert b["document"] == {"id": "media2", "filename": "Timesheet Test-Person 2026-12-14.xlsx"}
    assert b"%PDF" in meta.files[0] and b"PK" in meta.files[1]
    for t in (f"{LAST} 20:31", "2026-12-28 09:00", "2027-01-03 20:30"):
        at(t)
        assert not [m for m in run(meta) if m["type"] == "document"]
    at("2027-01-10 20:30")
    assert run(meta)   # and again a fortnight later


@pytest.mark.parametrize("when,sent", [("2026-12-28 07:00", True), ("2026-12-30 20:00", True), ("2026-12-31 07:00", False)])
def test_a_late_timesheet_still_goes_out(ready, meta, at, when, sent):  # noqa: F811
    sql("UPDATE settings SET remind = false")
    fill(ready)
    at(when)
    assert len(run(meta)) == sent


def test_after_24_hours_the_timesheet_needs_one_tap(ready, phone, meta, at):  # noqa: F811
    sql("UPDATE settings SET remind = false")
    fill(ready)
    t = at(f"{LAST} 20:30")
    m, = run(meta)
    assert m["template"]["name"] == "timesheet_ready" and "29h 25m" in str(m)
    tap = m["template"]["components"][1]["parameters"][0]["payload"]
    meta.post(meta.payload({**phone.message(when=t), "type": "button", "button": {"payload": tap, "text": "Send it"}}))
    meta.work()
    assert [x["type"] for x in meta.sent[-2:]] == ["document", "document"]


def test_choosing_one_format_and_asking_for_it(ready, phone, meta):  # noqa: F811
    fill(ready)
    sql("UPDATE settings SET file_format = 'pdf'")
    assert "Total: 29h 25m." in phone.say("timesheet")
    assert [m["document"]["filename"][-3:] for m in meta.sent if m["type"] == "document"] == ["pdf"]
    assert "30 Nov to 13 Dec 2026" in phone.say("last timesheet")


def test_changed_hours_mean_an_out_of_date_copy(ready, phone, meta, at):  # noqa: F811
    fill(ready)
    phone.say("timesheet")
    assert "out of date" not in phone.say("8-6 lunch 12:30-1")   # normal, mid-fortnight
    phone.say("off", when=at(f"{LAST} 12:00"))
    sql("UPDATE settings SET remind = false")
    at(f"{LAST} 20:30")
    run(meta)
    assert "changed since your last copy" not in ready.get("/").text
    t = at("2026-12-28 09:00")
    said = phone.say("17 dec 8-6 lunch 12:30-1", when=t)
    assert "out of date" in said and "changed since your last copy" in ready.get("/?day=2026-12-14").text
    phone.say(button=phone.buttons()["Send a new copy"], when=t)
    assert meta.sent[-1]["type"] == "document" and count("exports") == 3
    assert "changed since your last copy" not in ready.get("/?day=2026-12-14").text


def test_a_failed_upload_is_retried(ready, phone, meta):  # noqa: F811
    fill(ready)
    sql("UPDATE settings SET file_format = 'pdf'")
    meta.answers = [500, 200, 503]   # the upload fails, then works but the message fails
    phone.say("timesheet")
    for _ in range(2):
        sql("UPDATE outbox SET next_at = now()")
        meta.work()
    assert [m["type"] for m in meta.sent] == ["document"]


# --- settings ---

def test_message_settings(ready, phone, meta, at):  # noqa: F811
    form = {"remind": "1", "remind_at": "18:15", "deliver_at": "19:00", "file_format": "xlsx"}
    phone.say("stop")
    page = ready.post("/account/messages", form).text
    assert "Saved." in page and 'value="18:15"' in page and "You texted" not in page
    s = sql("SELECT * FROM settings")[0]
    assert (s["remind"], s["deliver"], s["file_format"]) == (True, False, "xlsx")
    for bad in ({"remind_at": "03:00"}, {"remind_at": "x"}, {"deliver_at": ""}, {"file_format": "exe"}):
        assert "Choose times between" in ready.post("/account/messages", form | bad).text
    assert "I'll ask at 6:15pm" in phone.say("start")
    at("2026-12-22 18:15")
    assert len(run(meta)) == 1


def test_my_data_includes_the_settings(ready):
    assert ready.get("/account/data.json").json()["message_settings"]["remind_at"] == "20:00:00"


def test_an_unsendable_apology_does_not_block_the_queue(ready, phone, meta, monkeypatch):  # noqa: F811
    real, body = whatsapp.answer, whatsapp.message_body
    monkeypatch.setattr(whatsapp, "answer", lambda c, m: 1 / 0 if m.get("text", {}).get("body") == "bad" else real(c, m))
    monkeypatch.setattr(whatsapp, "message_body", lambda m, s: 1 / 0 if "went wrong" in s.text else body(m, s))
    phone.say("bad")
    assert "Text me your hours" in phone.say("help")


def test_two_days_in_one_message(ready, phone, meta):  # noqa: F811
    assert "more than one day" in phone.say("monday 8-6 tuesday 9-5")
    assert "hasn't happened yet" in phone.say("tomorrow off")
    assert "more than one day" in ready.post("/type", {"text": "mon-fri 9-5 no lunch"}).text
    assert count("shifts") == 0


# --- setting up the templates ---

def test_creating_templates(monkeypatch, capsys):
    monkeypatch.setattr(config, "WA_ACCOUNT_ID", "999")
    made = []

    def meta_says(r):
        assert r.url.path.endswith("/999/message_templates") and r.headers["authorization"] == "Bearer token"
        if r.method == "GET":
            return httpx.Response(200, json={"data": [{"name": "timesheet_ready", "status": "APPROVED", "category": "UTILITY"}]})
        made.append(r)
        return httpx.Response(200, json={"id": "1", "status": "PENDING", "category": "UTILITY"})
    cli.templates(httpx.Client(transport=httpx.MockTransport(meta_says)))
    assert len(made) == 1 and b"timesheet_reminder" in made[0].content
    assert "timesheet_ready: approved, utility" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="bad token"):
        cli.templates(httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(401, json={"error": {"message": "bad token"}}))))


def test_a_queued_reminder_is_dropped_after_midnight(ready, meta, at):  # noqa: F811
    at("2026-12-22 23:58")
    jobs.run_due()
    at("2026-12-23 00:01")   # WhatsApp was unreachable until now
    meta.work()
    assert meta.sent == [] and count("outbox", "failed") == 1


def test_a_reminder_is_marked_started_before_it_is_sent(ready, meta, at, monkeypatch):  # noqa: F811
    seen, real = [], meta.receive
    http = httpx.Client(transport=httpx.MockTransport(
        lambda r: (seen.append(count("outbox", "started_at IS NOT NULL AND done_at IS NULL")), real(r))[1]))
    monkeypatch.setattr(meta, "http", http)
    at("2026-12-22 20:00")
    run(meta)
    assert seen == [1]
