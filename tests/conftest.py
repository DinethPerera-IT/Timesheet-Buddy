import os
import re
import sys
from datetime import datetime

import pytest

URL = os.environ.get("TEST_DATABASE_URL", "")
if not URL.rsplit("/", 1)[-1].startswith("timesheet_test"):
    raise SystemExit("Set TEST_DATABASE_URL to a database called timesheet_test. The tests empty it.")
os.environ["DATABASE_URL"] = URL
os.environ["PUBLIC_URL"] = "https://buddy.test"

import secrets  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

from app import config, db, security, shifts  # noqa: E402
from app.main import app  # noqa: E402

NOON = datetime(2026, 12, 22, 12, tzinfo=config.TZ)   # a Tuesday
TODAY = NOON.date()
PASSWORD = "correct horse battery"


class Person:
    """A browser for one person."""
    def __init__(self, email=None, setup=True, **settings):
        self.http = TestClient(app, base_url="https://buddy.test", headers={"origin": "https://buddy.test"})
        self.email = email
        if email:
            with db.pool.connection() as c:
                invite = security.new_invite(c)
            r = self.http.post("/signup", data={"invite": invite, "email": email, "password": PASSWORD, "again": PASSWORD})
            assert r.status_code == 200 and "Set up your timesheet" in r.text
            if setup:
                r = self.post("/setup", {"name": "Test Person", "initials": "tp", "start": "2026-12-14", **settings})
                assert "14 Dec to 27 Dec" in r.text

    @property
    def csrf(self):
        return re.search(r'name="csrf" value="([^"]+)"', self.http.get("/setup").text)[1]

    def get(self, url):
        return self.http.get(url)

    def post(self, url, data=None, **kw):
        return self.http.post(url, data={"csrf": self.csrf, **(data or {})}, **kw)

    @property
    def id(self):
        with db.pool.connection() as c:
            return c.execute("SELECT id FROM users WHERE email = %s", (self.email,)).fetchone()["id"]

    def shift(self, day):
        with db.pool.connection() as c:
            return shifts.get(c, self.id, datetime.fromisoformat(day).date())


class RealAccess:
    """Gives each part of the app a connection as its own database user, as on the server.
    So if a page or the bot needs something db.ALLOWED doesn't give it, its test fails."""
    PART = {"app.main": "web", "app.hook": "bot", "app.whatsapp": "bot", "app.jobs": "bot"}

    def __init__(self, admin, pools):
        self.admin, self.pools = admin, pools

    def connection(self, *a, **kw):
        part = self.PART.get(sys._getframe(1).f_globals["__name__"])
        return (self.pools[part] if part else self.admin).connection(*a, **kw)


@pytest.fixture(scope="session", autouse=True)
def database():
    admin = db.pool
    admin.open(wait=True)
    db.migrate()
    db.migrate()   # running it twice must be harmless
    # Not the real names: the tests share a database server with the real app.
    users = {p: (f"timesheet_test_{p}", secrets.token_hex(24)) for p in ("web", "bot")}
    db.set_up_users(users)
    db.set_up_users(users)
    pools = {p: ConnectionPool(make_conninfo(URL, user=u, password=pw), min_size=1, max_size=10, open=True,
                               kwargs={"row_factory": dict_row}) for p, (u, pw) in users.items()}
    db.pool = RealAccess(admin, pools)
    yield
    for p in pools.values():
        p.close()
    db.pool = admin
    with admin.connection() as c:
        for name, _ in users.values():
            c.execute(f"DROP OWNED BY {name}; DROP ROLE {name}")
    admin.close()


@pytest.fixture(autouse=True)
def clean(database, monkeypatch):
    with db.pool.connection() as c:
        c.execute("TRUNCATE users, invites, attempts, message_log, outbox RESTART IDENTITY CASCADE")
    monkeypatch.setattr(config, "TEMPLATE", "/nowhere/template.xlsx")
    monkeypatch.setattr(shifts, "now", lambda: shifts._clock.get() or NOON)


@pytest.fixture
def ana():
    return Person("ana@example.com")


@pytest.fixture
def ben():
    return Person("ben@example.com")
