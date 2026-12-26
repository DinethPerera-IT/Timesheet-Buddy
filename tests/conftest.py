import os
import re
from datetime import datetime

import pytest

URL = os.environ.get("TEST_DATABASE_URL", "")
if not URL.rsplit("/", 1)[-1].startswith("timesheet_test"):
    raise SystemExit("Set TEST_DATABASE_URL to a database called timesheet_test. The tests empty it.")
os.environ["DATABASE_URL"] = URL
os.environ["PUBLIC_URL"] = "https://buddy.test"

from fastapi.testclient import TestClient  # noqa: E402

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


@pytest.fixture(scope="session", autouse=True)
def database():
    db.pool.open(wait=True)
    db.migrate()
    db.migrate()   # running it twice must be harmless
    yield
    db.pool.close()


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
