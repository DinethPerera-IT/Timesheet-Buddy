"""The only part of Timesheet Buddy that's on the public internet.

It runs in its own container and has two addresses: the one Meta sends messages to, and a
privacy page. It has no login, no website pages and no way to read anyone's hours.
"""
import hashlib
import hmac
import json
import logging
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from psycopg.types.json import Jsonb

from app import config, db, whatsapp

log = logging.getLogger("timesheet.hook")
MAX_BODY = 3 * 1024 * 1024   # the largest Meta sends
_worker = None
_pages = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=select_autoescape())


@asynccontextmanager
async def lifespan(_):
    global _worker
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    need = ("WA_PHONE_ID", "WA_TOKEN", "WA_APP_SECRET", "WA_VERIFY_TOKEN")
    empty = [n for n in need if not getattr(config, n)]
    if empty:
        sys.exit("Set these in .env first: " + ", ".join(empty))
    db.start()
    stop = threading.Event()
    _worker = threading.Thread(target=whatsapp.run, args=(stop,), daemon=True)
    _worker.start()
    yield
    stop.set()
    whatsapp.wake.set()
    _worker.join(20)
    db.pool.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


_last_said = {}


def say_why(reason):
    """Log why a message was dropped, at most once a minute each, so junk can't fill the logs."""
    if time.monotonic() - _last_said.get(reason, -60) >= 60:
        _last_said[reason] = time.monotonic()
        log.warning(reason)


def genuine(body, header):
    """True only if Meta signed this exact body with our app secret."""
    want = "sha256=" + hmac.new(config.WA_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want.encode(), header.encode("latin-1", "replace"))


def store(data):
    new = 0
    with db.pool.connection() as c:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                v = change.get("value", {})
                if change.get("field") != "messages":
                    continue
                if v.get("metadata", {}).get("phone_number_id") != config.WA_PHONE_ID:
                    say_why("Skipped a message for a different phone number ID. Check WA_PHONE_ID (Meta's Test button also causes this)")
                    continue
                for m in v.get("messages", []):
                    if (m.get("from_user_id") or m.get("from")) and m.get("id"):
                        new += c.execute("INSERT INTO message_log (wa_message_id, message) VALUES (%s, %s) "
                                         "ON CONFLICT DO NOTHING", (m["id"], Jsonb(m))).rowcount
                for st in v.get("statuses", []):
                    if st.get("status") == "failed":
                        log.error("A reply wasn't delivered: code %s", [e.get("code") for e in st.get("errors", [])])
    return new


@app.get("/whatsapp/webhook")
def verify(request: Request):
    """Meta calls this once, when the address is set up."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and hmac.compare_digest(
            q.get("hub.verify_token", "").encode(), config.WA_VERIFY_TOKEN.encode()):
        return PlainTextResponse(q.get("hub.challenge", ""))
    say_why("Refused a set-up check: the verify token doesn't match WA_VERIFY_TOKEN")
    return Response(status_code=403)


@app.post("/whatsapp/webhook")
async def receive(request: Request):
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY:
            return Response(status_code=413)
    if not genuine(body, request.headers.get("x-hub-signature-256", "")):
        say_why("Refused a message: the signature doesn't match. Either it isn't from Meta, or WA_APP_SECRET is wrong")
        return Response(status_code=403)
    try:
        data = json.loads(body)
        new = await run_in_threadpool(store, data)
    except (ValueError, AttributeError, TypeError):
        log.error("Meta sent something in a format this app doesn't know")
        return Response(status_code=200)   # a retry would be the same
    except Exception:
        log.exception("Could not store a message, so Meta will send it again")
        return Response(status_code=503)
    if new:
        whatsapp.wake.set()
    return Response(status_code=200)


@app.get("/privacy")
def privacy():
    r = HTMLResponse(_pages.get_template("privacy.html").render(contact=config.CONTACT_EMAIL))
    r.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Cache-Control"] = "no-transform"   # or Cloudflare hides the contact email
    return r


@app.get("/healthz")
def healthz():
    try:
        with db.pool.connection(timeout=3) as c:
            c.execute("SELECT 1")
        ok = _worker is not None and _worker.is_alive()
    except Exception:
        ok = False
    return JSONResponse({"status": "ok" if ok else "not working"}, 200 if ok else 503)
