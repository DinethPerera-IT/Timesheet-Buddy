import hashlib
import hmac
import itertools
import json
import re
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app import bot, config, db, hook, whatsapp
from conftest import NOON, Person

FULL = {"status": "worked", "start": "08:00", "lunch_from": "12:30", "lunch_to": "13:00", "finish": "18:00"}
OFF = {"status": "off"}
ids = itertools.count(1)
web = TestClient(hook.app)   # without the lifespan, so no worker: the tests run each step themselves


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    for k, v in {"WA_PHONE_ID": "111", "WA_TOKEN": "token", "WA_APP_SECRET": "secret",
                 "WA_VERIFY_TOKEN": "verify-me", "WA_NUMBER": "15550001111"}.items():
        monkeypatch.setattr(config, k, v)


class Meta:
    """Stands in for WhatsApp: posts signed messages and records the replies."""
    def __init__(self):
        self.sent, self.answers, self.files = [], [], []
        self.http = httpx.Client(transport=httpx.MockTransport(self.receive))

    def receive(self, request):
        a = self.answers.pop(0) if self.answers else 200
        if isinstance(a, Exception):
            raise a
        if a == 200 and request.url.path.endswith("/media"):
            self.files.append(request.content)
            return httpx.Response(200, json={"id": f"media{len(self.files)}"})
        if a == 200:
            self.sent.append(json.loads(request.content))
        return httpx.Response(a if isinstance(a, int) else a[0], json={"error": {"code": None if isinstance(a, int) else a[1]}})

    def payload(self, m, phone_id="111"):
        return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [
            {"field": "messages", "value": {"metadata": {"phone_number_id": phone_id}, "messages": [m]}}]}]}

    def post(self, data, secret="secret", raw=None):
        body = raw if raw is not None else json.dumps(data).encode()
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return web.post("/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})

    def work(self):
        while whatsapp.handle_one():
            pass
        while whatsapp.send_one(self.http):
            pass


class Phone:
    def __init__(self, meta, number="6421000001", uid="NZ.1"):
        self.meta, self.number, self.uid = meta, number, uid

    def message(self, text=None, button=None, when=NOON, **extra):
        m = {"id": f"wamid.{next(ids)}", "timestamp": str(int(when.timestamp())), "from_user_id": self.uid}
        if self.number:
            m["from"] = self.number
        if button:
            m |= {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"id": button, "title": "x"}}}
        elif text is not None:
            m |= {"type": "text", "text": {"body": text}}
        return {k: v for k, v in (m | extra).items() if v is not None}

    def say(self, text=None, **kw):
        n = len(self.meta.sent)
        assert self.meta.post(self.meta.payload(self.message(text, **kw))).status_code == 200
        self.meta.work()
        return "\n".join(self.words(s) for s in self.meta.sent[n:])

    @staticmethod
    def words(s):
        return {"text": lambda: s["text"]["body"], "interactive": lambda: s["interactive"]["body"]["text"],
                "document": lambda: s["document"].get("caption", ""), "template": lambda: str(s["template"])}[s["type"]]()

    def buttons(self):
        s = self.meta.sent[-1]
        return {b["reply"]["title"]: b["reply"]["id"] for b in s["interactive"]["action"]["buttons"]} if s["type"] == "interactive" else {}

    def connect(self, person):
        html = person.post("/account/whatsapp", {"action": "code"}).text
        return self.say("Link " + re.search(r"Link ([A-Z0-9]{4}-[A-Z0-9]{4})<", html)[1])


@pytest.fixture
def meta():
    return Meta()


@pytest.fixture
def phone(ana, meta):
    p = Phone(meta)
    assert "Connected" in p.connect(ana)
    return p


def count(table, where="true"):
    with db.pool.connection() as c:
        return c.execute(f"SELECT count(*) AS n FROM {table} WHERE {where}").fetchone()["n"]


# --- the public address ---

def test_set_up_check():
    q = "/whatsapp/webhook?hub.mode=subscribe&hub.challenge=123&hub.verify_token="
    assert web.get(q + "verify-me").text == "123"
    assert web.get(q + "wrong").status_code == 403 and web.get("/whatsapp/webhook").status_code == 403


def test_forged_messages_are_refused(ana, phone, meta):
    m = meta.payload(phone.message("off"))
    n = count("message_log")
    assert meta.post(m, secret="guess").status_code == 403
    assert web.post("/whatsapp/webhook", json=m).status_code == 403
    assert web.post("/whatsapp/webhook", json=m, headers={"X-Hub-Signature-256": "sha256=é".encode()}).status_code == 403
    assert count("message_log") == n


def test_nothing_else_is_public():
    for url in ("/", "/login", "/signup", "/account", "/account/data.json", "/static/style.css", "/docs", "/openapi.json"):
        assert web.get(url).status_code == 404, url
    assert "Timesheet Buddy privacy" in web.get("/privacy").text


def test_odd_but_signed_messages_do_no_harm(meta):
    for raw in (b"not json", b"[]", b"{}", b'{"entry": null}', b'{"entry": [1]}', b'"x"'):
        assert meta.post(None, raw=raw).status_code == 200, raw
    assert meta.post(meta.payload({"id": "a", "from": "1"}, phone_id="999")).status_code == 200
    assert count("message_log") == 0
    assert web.post("/whatsapp/webhook", content=b"x" * (3 * 1024 * 1024 + 1)).status_code == 413


def test_meta_is_told_to_retry_if_the_message_could_not_be_stored(meta, phone, monkeypatch):
    def down(_):
        raise RuntimeError("database down")
    monkeypatch.setattr(hook, "store", down)
    assert meta.post(meta.payload(phone.message("off"))).status_code == 503


# --- connecting ---

def test_connect_and_disconnect(ana, meta):
    p = Phone(meta)
    assert "isn't connected" in p.say("8-6 no lunch")
    assert p.say("hello?") == ""   # only one reply to a stranger
    assert "Connected" in p.connect(ana)
    assert "ending in 001" in ana.get("/account/whatsapp").text
    ana.post("/account/whatsapp", {"action": "disconnect"})
    p.say("off")
    assert ana.shift("2026-12-22") is None


def test_codes_work_once_and_expire(ana, ben, meta):
    html = ana.post("/account/whatsapp", {"action": "code"}).text
    code = re.search(r"Link ([A-Z0-9-]{9})<", html)[1]
    assert f"https://wa.me/15550001111?text=Link%20{code}" in html
    assert "Connected" in Phone(meta).say(f"link {code.lower().replace('-', ' ')}")
    assert "expired" in Phone(meta, "642", "NZ.2").say(f"Link {code}")
    ben.post("/account/whatsapp", {"action": "code"})
    with db.pool.connection() as c:
        c.execute("UPDATE wa_codes SET expires_at = now() - interval '1 second'")
    assert count("wa_codes") == 1


def test_guessing_codes_is_limited(ana, meta):
    p = Phone(meta)
    html = ana.post("/account/whatsapp", {"action": "code"}).text
    code = re.search(r"Link ([A-Z0-9-]{9})<", html)[1]
    for _ in range(5):
        p.say("Link AAAA-AAAA")
    assert p.say(f"Link {code}") == "" and count("users", "wa_user_id IS NOT NULL") == 0


def test_one_whatsapp_cannot_be_on_two_accounts(ana, ben, phone):
    assert "another account" in phone.connect(ben)
    phone.say("off")
    assert ana.shift("2026-12-22") == OFF and ben.shift("2026-12-22") is None


def test_people_stay_apart(ana, ben, phone, meta):
    other = Phone(meta, "6421000002", "NZ.2")
    other.connect(ben)
    phone.say("8-6 lunch 12:30-1")
    mine = phone.buttons()["Undo"]
    other.say("8-6 lunch 12:30-1")                     # even with exactly the same hours,
    assert "changed since" in other.say(button=mine)   # someone else's undo button does nothing
    assert ben.shift("2026-12-22") == FULL
    other.say("off")
    assert ana.shift("2026-12-22") == FULL and ben.shift("2026-12-22") == OFF
    assert [s["to"] for s in meta.sent[-2:]] == ["6421000002"] * 2


def test_someone_with_a_hidden_number(ana, meta):
    p = Phone(meta, number=None)
    p.connect(ana)
    p.say("off")
    assert ana.shift("2026-12-22") == OFF
    assert meta.sent[-1]["recipient"] == "NZ.1" and "to" not in meta.sent[-1]
    assert "Your WhatsApp is" in ana.get("/account/whatsapp").text


# --- logging hours ---

def test_all_at_once(ana, phone):
    r = phone.say("8-6 lunch 12:30-1")
    assert "Saved" in r and "8am–6pm, lunch 12:30–1pm" in r and "9h 30m" in r
    assert ana.shift("2026-12-22") == FULL and list(phone.buttons()) == ["Undo", "Fix it"]
    assert "On the website" not in ana.get("/day/2026-12-22").text and "By WhatsApp" in ana.get("/day/2026-12-22").text


def test_asks_only_for_what_is_missing(ana, phone):
    assert "how long" in phone.say("8-6 lunch was taken at 12:30")
    assert ana.shift("2026-12-22") is None
    phone.say("30 min")
    assert ana.shift("2026-12-22") == FULL


def test_one_question_at_a_time_with_buttons(ana, phone):
    assert "Did you work today" in phone.say("hi")
    b = phone.buttons()
    assert list(b) == ["I worked", "Day off", "Log it later"]
    phone.say(button=b["I worked"])
    phone.say("9"); phone.say("back"); phone.say("8"); phone.say("12:30"); phone.say("1")
    phone.say("6")
    assert ana.shift("2026-12-22") == FULL


def test_day_off_and_later_buttons(ana, phone):
    phone.say("monday")
    b = phone.buttons()
    assert "stays on your list" in phone.say(button=b["Log it later"]) and ana.shift("2026-12-21") is None
    phone.say(button=b["Day off"])
    assert ana.shift("2026-12-21") == OFF


def test_fix_and_undo(ana, phone):
    phone.say("monday 8-6 lunch 12:30-1")
    assert "Monday 21 Dec" in phone.say("finish 5:30")
    assert ana.shift("2026-12-21") == {**FULL, "finish": "17:30"}
    phone.say(button=phone.buttons()["Undo"])
    assert ana.shift("2026-12-21") == FULL
    assert "nothing to undo" in phone.say("undo")
    phone.say("14 dec off")
    phone.say(button="fix:2026-12-21"); phone.say("lunch at 1")
    assert ana.shift("2026-12-21") == {**FULL, "lunch_from": "13:00", "lunch_to": "13:30"}


@pytest.mark.parametrize("text", ["8 6 12", "6pm-8am no lunch", "8-6 lunch 7-7:30", "25 dec off", "worked 8 hours", "", "🙂", pytest.param("x" * 4000, id="long")])
def test_unclear_messages_save_nothing_and_get_a_reply(ana, phone, text):
    assert phone.say(text) and ana.shift("2026-12-22") is None and count("shifts") == 0


@pytest.mark.parametrize("button", ["off:2026-12-25", "off:nope", "undo:99999999999999999999", "undo:x", "", "off:", "drop:1"])
def test_made_up_buttons_do_nothing(ana, phone, button):
    phone.say(button=button or " ")
    assert count("shifts") == 0


def test_missing_days_and_hours(ana, phone):
    phone.say("14 dec 8-6 lunch 12:30-1")
    r = phone.say("hours")
    assert "Total: 9h 30m" in r and "Tue 15 Dec" in r and "and 2 more" in r


def test_stop_and_start(ana, phone):
    assert "Stopped" in phone.say("STOP")
    assert "You texted “stop”" in ana.get("/account/whatsapp").text
    assert "Saved" in phone.say("off")
    phone.say("start")
    assert count("users", "wa_stopped") == 0


def test_other_kinds_of_message(phone):
    assert "only read text" in phone.say(type="image", image={"id": "1"})
    assert phone.say(type="reaction", reaction={"emoji": "👍"}) == ""


# --- late, repeated and interrupted messages ---

def test_a_late_message_is_saved_to_the_day_it_was_sent(ana, phone):
    phone.say("8-6 lunch 12:30-1", when=NOON - timedelta(days=1))
    assert ana.shift("2026-12-21") == FULL and ana.shift("2026-12-22") is None


def test_just_after_midnight_means_yesterday(ana, phone):
    phone.say("8-6 lunch 12:30-1", when=datetime(2026, 12, 22, 0, 30, tzinfo=config.TZ))
    assert ana.shift("2026-12-21") == FULL and ana.shift("2026-12-22") is None


def test_a_repeated_delivery_counts_once(ana, phone, meta):
    data = meta.payload(phone.message("8-6 lunch 12:30-1"))
    n = len(meta.sent)
    for _ in range(3):
        assert meta.post(data).status_code == 200
        meta.work()
    assert len(meta.sent) == n + 1 and count("shift_history") == 1


def test_a_crash_halfway_loses_nothing_and_repeats_nothing(ana, phone, meta, monkeypatch):
    real, fails = bot.reply, iter([True, False])
    def flaky(*a, **k):
        out = real(*a, **k)          # the hours have been changed...
        if next(fails):
            raise RuntimeError       # ...then it stops before finishing
        return out
    monkeypatch.setattr(bot, "reply", flaky)
    assert phone.say("8-6 lunch 12:30-1").count("Saved") == 1
    assert ana.shift("2026-12-22") == FULL and count("shift_history") == 1


def test_a_message_that_always_fails_does_not_block_others(ana, phone, monkeypatch):
    real = bot.reply
    monkeypatch.setattr(bot, "reply", lambda c, u, text, *a, **k: 1 / 0 if text == "bad" else real(c, u, text, *a, **k))
    assert "haven't saved" in phone.say("bad")
    assert "Saved" in phone.say("off")


def test_replies_are_retried_only_when_it_could_help(phone, meta):
    def again():
        with db.pool.connection() as c:
            c.execute("UPDATE outbox SET next_at = now()")
        meta.work()
    meta.answers = [500, httpx.ConnectError("x"), (401, 190)]
    assert phone.say("off") == ""
    again(); again()
    assert count("outbox", "done_at IS NULL") == 1
    again()
    assert "Saved" in phone.words(meta.sent[-1])
    meta.answers = [(400, 131030)]
    phone.say("off")
    assert count("outbox", "failed") == 1 and count("outbox", "done_at IS NULL") == 0


def test_buttons_fit_whatsapps_limits(phone, meta):
    for t in ("hi", "8-6 lunch 12:30-1", "off", "help", "hours"):
        phone.say(t)
    for s in meta.sent:
        if s["type"] == "interactive":
            b = [x["reply"] for x in s["interactive"]["action"]["buttons"]]
            assert 1 <= len(b) <= 3 and all(0 < len(x["title"]) <= 20 for x in b) and len(s["interactive"]["body"]["text"]) <= 1024


# --- privacy ---

def test_old_messages_are_cleared(phone):
    phone.say("off")
    with db.pool.connection() as c:
        c.execute("UPDATE message_log SET done_at = now() - interval '31 days'")
        c.execute("UPDATE outbox SET done_at = now() - interval '31 days'")
    whatsapp.tidy()
    assert count("message_log", "message IS NOT NULL") == 0 and count("message_log") > 0 and count("outbox") == 0


def test_deleting_an_account_removes_its_messages(ana, phone):
    phone.say("off")
    assert len(ana.get("/account/data.json").json()["messages"]) >= 1
    ana.post("/account/delete", {"current": "correct horse battery"})
    assert count("message_log") == 0 and count("outbox") == 0 and count("conversations") == 0


def test_nothing_private_in_the_logs(ana, phone, meta, caplog):
    meta.answers = [(400, 131030)]
    phone.say("9-5 no lunch")
    assert "9-5" not in caplog.text and "642100" not in caplog.text and "token" not in caplog.text.replace("WA_TOKEN", "")


def test_no_setup_yet(meta):
    p = Person("new@example.com", setup=False)
    ph = Phone(meta)
    assert p.get("/account/whatsapp").url.path == "/setup"
    assert "isn't connected" in ph.say("off")


def test_dropped_messages_say_why_without_details(meta, phone, caplog):
    hook._last_said.clear()
    m = phone.message("9-5 no lunch")
    for _ in range(3):
        meta.post(meta.payload(m), secret="guess")
        meta.post(meta.payload(m, phone_id="999"))
    assert caplog.text.count("signature doesn't match") == 1 and caplog.text.count("different phone number ID") == 1
    assert "9-5" not in caplog.text and "642100" not in caplog.text


def test_slogan_is_on_the_front_pages(ana):
    for html in (Person().get("/login").text,):
        words = " ".join(re.sub("<[^>]+>", " ", html).split())
        assert "Always forgetting to log your hours? Same here. This is built for you :)" in words
