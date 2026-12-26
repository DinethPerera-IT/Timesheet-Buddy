"""What a stranger, or a curious friend, might try once the website is public."""
import asyncio
import re
import threading

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import config, db, hook, mailer, main, security
from app.main import app
from conftest import PASSWORD, Person

SITE = {"origin": "https://buddy.test"}


def visitor(address=None, **kw):
    return TestClient(app, base_url="https://buddy.test", headers=SITE | ({"CF-Connecting-IP": address} if address else {}), **kw)


def routes(method):
    return sorted({r.path for r in app.routes if method in getattr(r, "methods", ())})


# --- without an account ---

OPEN = {"/healthz", "/signup", "/login", "/forgot", "/reset", "/privacy"}


def fill_in(path):
    return re.sub(r"{(\w+)}", lambda m: {"day": "2026-12-14", "name": "2026-12-14.pdf"}[m[1]], path)


@pytest.mark.parametrize("path", [p for p in routes("GET") if p not in OPEN])
def test_every_page_needs_a_login(path):
    r = visitor(follow_redirects=False).get(fill_in(path))
    assert r.status_code == 303 and r.headers["location"] == "/login"


@pytest.mark.parametrize("path", [p for p in routes("POST") if p not in OPEN])
def test_every_change_needs_a_login_and_our_own_form(ana, path):
    assert visitor(follow_redirects=False).post(fill_in(path)).headers.get("location") == "/login"
    # Logged in, but sent without the page's hidden token, or from another website.
    assert ana.http.post(fill_in(path), data={}).status_code == 403
    assert ana.http.post(fill_in(path), data={"csrf": ana.csrf}, headers={"origin": "https://evil.test"}).status_code == 403


def test_no_account_without_an_invite(monkeypatch):
    worked = []
    monkeypatch.setattr(security, "hash_password", lambda p: worked.append(p))
    r = visitor().post("/signup", data={"invite": "guess", "email": "a@b.nz", "password": PASSWORD, "again": PASSWORD})
    assert "need an invite" in r.text and not worked   # and it never got as far as the slow step


def test_a_fake_reset_link_does_no_slow_work(monkeypatch):
    monkeypatch.setattr(security, "hash_password", lambda p: pytest.fail("did the slow step"))
    visitor().post("/reset", data={"token": "guess", "password": PASSWORD, "again": PASSWORD})


def test_a_burst_of_guesses_is_still_limited(ana):
    codes, gate = [], threading.Barrier(24)

    def guess():
        v = visitor()
        gate.wait()
        codes.append(v.post("/login", data={"email": ana.email, "password": "wrong password"}).status_code)
    ts = [threading.Thread(target=guess) for _ in range(24)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert codes.count(400) == 10 and codes.count(429) == 14


def test_a_stranger_cannot_lock_someone_out(ana, monkeypatch):
    monkeypatch.setattr(config, "VISITOR_IP_HEADER", "CF-Connecting-IP")
    for _ in range(60):
        bad = visitor("203.0.113.9").post("/login", data={"email": ana.email, "password": "wrong password"})
    assert bad.status_code == 429
    ok = visitor("198.51.100.7").post("/login", data={"email": ana.email, "password": PASSWORD})
    assert "14 Dec to 27 Dec" in ok.text


def test_whose_address_is_counted(monkeypatch):
    class R:
        def __init__(self, **h):
            self.headers, self.client = {k.replace("_", "-"): v for k, v in h.items()}, type("C", (), {"host": "10.0.0.1"})
    assert main.ip(R(CF_Connecting_IP="1.2.3.4")) == "10.0.0.1"   # ignored unless we're behind Cloudflare
    monkeypatch.setattr(config, "VISITOR_IP_HEADER", "CF-Connecting-IP")
    assert main.ip(R(CF_Connecting_IP="1.2.3.4", X_Forwarded_For="9.9.9.9")) == "1.2.3.4"
    assert main.ip(R(CF_Connecting_IP="2001:db8:1:2:3::4")) == main.ip(R(CF_Connecting_IP="2001:db8:1:2:9::9"))
    assert main.ip(R()) == main.ip(R(CF_Connecting_IP="junk' OR 1=1")) == "unknown"


def test_existing_emails_are_not_given_away(ana, monkeypatch):
    monkeypatch.setattr(mailer, "ready", lambda: True)
    monkeypatch.setattr(mailer, "send_reset", lambda *a: None)
    page = lambda url, email: visitor().post(url, data={"email": email, "password": "wrong password"}).text.replace(email, "")
    assert page("/login", ana.email) == page("/login", "nobody@example.com")
    assert page("/forgot", ana.email) == page("/forgot", "nobody@example.com")


@pytest.mark.parametrize("how", ["one piece", "many pieces"])
def test_huge_forms_are_refused(ana, how):
    big = b"csrf=x&text=" + b"a" * 200_000
    body = big if how == "one piece" else (big[i:i + 1000] for i in range(0, len(big), 1000))
    r = ana.http.post("/type", content=body, headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


@pytest.mark.parametrize("url", ["/day/2026-12-14'--", "/day/../../etc/passwd", "/static/../config.py", "/static/%2e%2e/config.py",
                                 "/timesheet/..%2f..%2fconfig.pdf", "/?day=<script>", "/docs", "/openapi.json"])
def test_odd_addresses(ana, url):
    r = ana.get(url)
    assert r.status_code in (404, 422, 400) and "DATABASE_URL" not in r.text and "Traceback" not in r.text and "<script>" not in r.text


def test_a_silly_change_number(ana):
    assert "Saved" not in ana.get("/?saved=99999999999999999999").text
    assert ana.post("/undo", {"change": "99999999999999999999"}).status_code == 403


def test_old_and_unsafe_addresses_go_to_the_right_one():
    c = TestClient(app, base_url="http://buddy.test", follow_redirects=False)
    assert c.get("/login?done=x").headers["location"] == "https://buddy.test/login?done=x"
    old = TestClient(app, base_url="https://old.ts.net:8444", follow_redirects=False)
    assert old.get("https://old.ts.net:8444//evil.test/x").headers["location"] == "https://buddy.test/evil.test/x"
    assert old.get("/healthz").status_code == 200


def test_browser_protections(ana):
    h = ana.get("/").headers
    assert "default-src 'none'" in h["content-security-policy"] and "frame-ancestors 'none'" in h["content-security-policy"]
    assert "max-age" in h["strict-transport-security"] and "noindex" in h["x-robots-tag"] and h["cache-control"] == "no-store, no-transform"


def test_it_will_not_start_without_https(monkeypatch):
    monkeypatch.setattr(config, "SECURE_COOKIE", False)
    monkeypatch.setattr(config, "HOST", "timesheets.example.com")
    with pytest.raises(SystemExit, match="https"):
        asyncio.run(main.lifespan(app).__aenter__())


# --- with an account, after someone else's hours ---

def test_a_friend_cannot_reach_your_hours(ana, ben):
    ana.post("/day/2026-12-14", {"action": "save", "start": "08:07", "finish": "16:43"})
    with db.pool.connection() as c:
        change = c.execute("SELECT max(id) AS n FROM shift_history").fetchone()["n"]
    for path in (fill_in(p) for p in routes("GET")):
        assert "8:07" not in ben.get(path).text, path
    assert "8:07" not in ben.get(f"/?day=2026-12-14&saved={change}").text
    assert ben.post("/undo", {"change": change}).status_code == 403
    ben.post("/day/2026-12-14", {"action": "clear"})
    ben.post("/account/delete", {"current": PASSWORD})
    assert ana.shift("2026-12-14")["start"] == "08:07"


def test_someone_elses_form_token_does_not_work(ana, ben):
    assert ben.http.post("/type", data={"csrf": ana.csrf, "text": "off"}).status_code == 403


def test_logging_out_ends_the_session(ana):
    cookie = dict(ana.http.cookies)
    ana.post("/logout")
    again = visitor(cookies=cookie, follow_redirects=False)
    assert again.get("/").headers["location"] == "/login"


# --- if the public bot were ever broken into ---

@pytest.mark.parametrize("q", [
    "SELECT email FROM users", "SELECT password_hash FROM users", "SELECT * FROM users", "SELECT * FROM sessions",
    "SELECT * FROM invites", "SELECT * FROM password_resets", "INSERT INTO invites VALUES ('x', now())",
    "INSERT INTO sessions VALUES ('x', 1, 'x', now())", "UPDATE users SET password_hash = 'x'", "DELETE FROM users",
    "DROP TABLE shifts", "CREATE TABLE mine (x int)", "COPY users TO PROGRAM 'id'", "SELECT pg_read_file('/etc/passwd')",
    "DELETE FROM shift_history", "CREATE ROLE me SUPERUSER"])
def test_the_bot_cannot(ana, q):
    with db.pool.pools["bot"].connection() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(q)
    assert ana.get("/").status_code == 200


@pytest.mark.parametrize("q", ["DELETE FROM shift_history", "UPDATE shift_history SET new_value = NULL", "SELECT * FROM outbox",
                               "DROP TABLE users", "COPY users TO PROGRAM 'id'", "SELECT * FROM pg_authid"])
def test_the_website_cannot(q):
    with db.pool.pools["web"].connection() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(q)


def test_only_three_public_bot_addresses():
    assert {r.path for r in hook.app.routes} == {"/whatsapp/webhook", "/privacy", "/healthz"}


def test_an_out_of_date_database_stops_it_starting(monkeypatch, tmp_path):
    (tmp_path / "999_new.sql").write_text("SELECT 1")
    monkeypatch.setattr(db, "MIGRATIONS", tmp_path)
    monkeypatch.setattr(db.pool, "open", lambda **k: None, raising=False)
    with pytest.raises(SystemExit, match="999_new.sql.*update.sh"):
        db.start()
