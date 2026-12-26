import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import db, mailer, security
from conftest import PASSWORD, Person


def invite():
    with db.pool.connection() as c:
        return security.new_invite(c)


def sign_up(token, email, pw=PASSWORD, again=None):
    return Person().http.post("/signup", data={"invite": token, "email": email, "password": pw, "again": again or pw})


def test_sign_up_needs_an_unused_invite(ana):
    assert Person().get("/signup").status_code == 403
    assert "You need an invite" in sign_up("made-up", "x@example.com").text
    t = invite()
    assert "Set up your timesheet" in sign_up(t, "cat@example.com").text
    assert "You need an invite" in sign_up(t, "dan@example.com").text


def test_one_invite_makes_one_account_even_at_the_same_moment():
    t = invite()
    with ThreadPoolExecutor(5) as ex:
        out = list(ex.map(lambda i: "Set up your timesheet" in sign_up(t, f"u{i}@example.com").text, range(5)))
    assert sum(out) == 1


def test_a_failed_sign_up_does_not_use_the_invite(ana):
    t = invite()
    assert "already has an account" in sign_up(t, "ANA@example.com").text
    assert "at least 10" in sign_up(t, "new@example.com", "short").text
    assert "match" in sign_up(t, "new@example.com", again="something else").text
    assert "Set up your timesheet" in sign_up(t, "new@example.com").text


def test_log_in_and_out(ana):
    p = Person()
    assert "don't match" in p.http.post("/login", data={"email": "ana@example.com", "password": "wrong"}).text.replace("&#39;", "'")
    assert "don't match" in p.http.post("/login", data={"email": "no@example.com", "password": "wrong"}).text.replace("&#39;", "'")
    assert "14 Dec" in p.http.post("/login", data={"email": " Ana@Example.com ", "password": PASSWORD}).text
    old = p.http.cookies.get("__Host-session")
    p.post("/logout")
    p.http.cookies.set("__Host-session", old, domain="buddy.test")
    assert p.get("/").url.path == "/login"   # the old cookie is dead, not just forgotten


def test_cookie_is_locked_down(ana):
    r = Person().http.post("/login", data={"email": ana.email, "password": PASSWORD}, follow_redirects=False)
    c = r.headers["set-cookie"].lower()
    assert all(x in c for x in ("httponly", "secure", "samesite=lax", "path=/"))


def test_guessing_is_limited(ana):
    p = Person()
    codes = [p.http.post("/login", data={"email": ana.email, "password": "nope"}).status_code for _ in range(12)]
    assert codes == [400] * 10 + [429] * 2
    assert p.http.post("/login", data={"email": ana.email, "password": PASSWORD}).status_code == 429


@pytest.mark.parametrize("url", ["/", "/day/2026-12-21", "/account", "/account/data.json", "/setup"])
def test_pages_need_a_log_in(url):
    assert Person().get(url).url.path == "/login"


def test_forged_forms_are_refused(ana):
    d = {"csrf": ana.csrf, "text": "8-6 no lunch"}
    assert ana.http.post("/type", data=d, headers={"origin": "https://evil.test"}).status_code == 403
    assert ana.http.post("/type", data=d, headers={"origin": "null"}).status_code == 403
    assert ana.http.post("/type", data={"text": "8-6 no lunch"}).status_code == 403
    assert ana.http.post("/type", data={**d, "csrf": "wrong"}).status_code == 403
    assert ana.shift("2026-12-22") is None


def test_password_reset(ana, monkeypatch):
    assert "Ask the person who invited you" in ana.http.post("/forgot", data={"email": ana.email}).text   # no email set up
    monkeypatch.setattr(mailer, "ready", lambda: True)
    sent = []
    monkeypatch.setattr(mailer, "send_reset", lambda to, link: sent.append((to, link)))
    p = Person()
    a = p.http.post("/forgot", data={"email": ana.email})
    b = p.http.post("/forgot", data={"email": "nobody@example.com"})
    assert a.text == b.text and len(sent) == 1 and sent[0][0] == ana.email
    token = re.search(r"https://buddy\.test/reset\?token=(.+)", sent[0][1])[1]
    new = {"token": token, "password": "a brand new password", "again": "a brand new password"}
    assert "Password changed" in p.http.post("/reset", data=new).text
    assert ana.get("/").url.path == "/login"                      # logged out everywhere
    assert p.http.post("/reset", data=new).url.path == "/forgot"  # works once
    assert "14 Dec" in p.http.post("/login", data={"email": ana.email, "password": "a brand new password"}).text


def test_change_password_logs_out_other_devices(ana):
    other = Person()
    other.http.post("/login", data={"email": ana.email, "password": PASSWORD})
    d = {"password": "another long one", "again": "another long one"}
    assert ana.post("/account/password", {"current": "wrong", **d}).status_code == 400
    assert "Password changed" in ana.post("/account/password", {"current": PASSWORD, **d}).text
    assert other.get("/").url.path == "/login"


def test_delete_removes_everything(ana, ben):
    ana.post("/type", {"text": "8-6 no lunch"})
    ben.post("/type", {"text": "9-5 no lunch"})
    assert ana.post("/account/delete", {"current": "wrong"}).status_code == 400
    assert "have been deleted" in ana.post("/account/delete", {"current": PASSWORD}).text
    with db.pool.connection() as c:
        for t in ("users", "settings", "shifts", "shift_history", "sessions"):
            assert c.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"] == 1, t


def test_no_secrets_in_the_database(ana):
    with db.pool.connection() as c:
        rows = str(c.execute("SELECT * FROM users").fetchall()) + str(c.execute("SELECT * FROM sessions").fetchall())
    assert PASSWORD not in rows and ana.http.cookies.get("__Host-session") not in rows
