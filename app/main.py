"""The website."""
import ipaddress
import json
import re
import sys
from contextlib import asynccontextmanager
from datetime import date, time, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import BackgroundTasks, Depends, FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg.errors import UniqueViolation
from starlette.exceptions import HTTPException

from app import config, db, form, linking, mailer, security, shifts, timesheet
from app.shift_parser import ShiftError

HERE = Path(__file__).parent
COOKIE = "__Host-session" if config.SECURE_COOKIE else "session"
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MAX_FORM = 64 * 1024
SLOW_DOWN = "Too many tries. Wait 15 minutes, then try again."


@asynccontextmanager
async def lifespan(_):
    if not config.SECURE_COOKIE and config.HOST not in ("localhost", "127.0.0.1"):
        sys.exit("PUBLIC_URL has to start with https://, or logins could be read on the way.")
    db.start()
    with db.pool.connection() as c:
        db.cleanup(c)
    yield
    db.pool.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(hm=shifts.hm, clock=shifts.clock, describe=shifts.describe, WEEKDAYS=WEEKDAYS)
# A line may break after an en dash, which splits "2–2:30pm" in two. A word joiner stops that.
templates.env.filters["together"] = lambda s: s.replace("–", "–\u2060")
templates.env.filters["day"] = lambda d, f="%A": f"{d:{f}} {d.day} {d:%b}"


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.url.path != "/healthz":
        # Send people who use http, or an old address, to the right one.
        wrong = request.url.hostname != config.HOST or (config.SECURE_COOKIE and request.url.scheme == "http")
        if wrong and request.method in ("GET", "HEAD"):
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"{config.ORIGIN}/{request.url.path.lstrip('/')}{query}", 307)
    # Forms may only be sent from our own pages (stops forged requests from other sites).
    if request.method not in ("GET", "HEAD"):
        source = request.headers.get("origin") or request.headers.get("referer") or ""
        u = urlsplit(source)
        if f"{u.scheme}://{u.netloc}".lower() != config.ORIGIN:
            return Response("This form was sent from an unexpected address. "
                            "Open Timesheet Buddy at its usual address and try again.", 403,
                            media_type="text/plain")
    r = await call_next(request)
    r.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    r.headers["X-Robots-Tag"] = "noindex, nofollow"
    if config.SECURE_COOKIE:
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
    if not request.url.path.startswith("/static/"):
        # no-transform stops Cloudflare editing pages. It hides email addresses using a script, which our
        # own rules block, so people would see "[email protected]" instead of their address.
        r.headers["Cache-Control"] = "no-store, no-transform"
    return r


class SmallForms:
    """Refuse forms over 64 KB before anything else looks at them, however they're sent."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD"):
            return await self.app(scope, receive, send)
        body, more = b"", True
        while more:
            part = await receive()
            if part["type"] == "http.disconnect":
                return
            body, more = body + part.get("body", b""), part.get("more_body", False)
            if len(body) > MAX_FORM:
                return await Response("That's too big.", 413, media_type="text/plain")(scope, receive, send)
        sent = False

        async def again():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await self.app(scope, again, send)


app.add_middleware(SmallForms)


# --- helpers ---

class GoTo(Exception):
    def __init__(self, url):
        self.url = url


@app.exception_handler(GoTo)
def go_to(_, e):
    return RedirectResponse(e.url, 303)


@app.exception_handler(HTTPException)
def http_error(request, e):
    text = {404: "That page doesn't exist.", 403: "This page is out of date. Go back, reload it and try again."}
    return page(request, "message.html", None, status=e.status_code, title="Something's not right",
                text=text.get(e.status_code, "That didn't work. Go back and try again."))


def page(request, name, user, status=200, **ctx):
    return templates.TemplateResponse(request, name, {"user": user, **ctx}, status_code=status)


def conn():
    with db.pool.connection() as c:
        yield c


# "function" scope saves to the database before the reply is sent. Otherwise the browser could
# load the next page before the change exists.
DB = Depends(conn, scope="function")


def signed_in(request: Request, c=DB):
    user = security.user_for_session(c, request.cookies.get(COOKIE))
    if not user:
        raise GoTo("/login")
    return user


def ready(user=Depends(signed_in)):
    if not user["fortnight_start"]:
        raise GoTo("/setup")
    return user


def form_from(user=Depends(signed_in), csrf: str = Form("")):
    """Use on every signed-in form: checks the hidden token that only our pages contain."""
    if not security.same(csrf, user["csrf"]):
        raise HTTPException(403)
    return user


def ready_form(user=Depends(form_from)):
    return ready(user)


def log_in(c, user_id, url="/"):
    r = RedirectResponse(url, 303)
    r.set_cookie(COOKIE, security.start_session(c, user_id), max_age=30 * 86400, path="/",
                 httponly=True, samesite="lax", secure=config.SECURE_COOKIE)
    return r


def limited(keys):
    """Counted in its own transaction, so failed tries are always remembered."""
    with db.pool.connection() as c:
        return not all([security.allow(c, k, n) for k, n in keys])


def ip(request):
    """The visitor's address, for counting tries. Home connections get a whole IPv6 block, so count that as one."""
    text = request.headers.get(config.VISITOR_IP_HEADER, "") if config.VISITOR_IP_HEADER else request.client and request.client.host
    try:
        a = ipaddress.ip_address(text or "")
    except ValueError:
        return "unknown"
    return str(ipaddress.ip_network((a, 64), strict=False)) if a.version == 6 else str(a)


def password_tries(request, email):
    """Limits for guessing one person's password. The tightest one also counts the visitor's address,
    so a stranger can't lock someone out by guessing badly on purpose."""
    who, email = ip(request), email[:254]
    return [(f"login:{email}|{who}", 10), (f"login-ip:{who}", 40), (f"login-all:{email}", 200)]


def parse_day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise HTTPException(404) from None


# --- accounts ---

@app.get("/healthz")
def healthz():
    try:
        with db.pool.connection(timeout=3) as c:
            c.execute("SELECT 1")
        return {"status": "ok"}
    except Exception:
        return JSONResponse({"status": "database unavailable"}, 503)


@app.get("/signup")
def signup_form(request: Request, invite: str = "", c=DB):
    if not security.invite_ok(c, invite):
        return page(request, "message.html", None, status=403, title="You need an invite",
                    text="This invite link has been used, has expired, or is incomplete. "
                         "Ask the person who invited you for a new one.")
    return page(request, "signup.html", None, invite=invite)


@app.post("/signup")
def signup(request: Request, invite: str = Form(""), email: str = Form(""), password: str = Form(""),
           again: str = Form("")):
    email = email.strip().lower()
    if limited([(f"signup:{ip(request)}", 20)]):
        problem = SLOW_DOWN
    elif not EMAIL_RE.fullmatch(email) or len(email) > 254:
        problem = "Enter a valid email address."
    else:
        problem = security.password_problem(password, again)
    if not problem:
        with db.pool.connection() as c:   # before the slow password step, so strangers can't keep it busy
            if not security.invite_ok(c, invite):
                raise GoTo("/signup")
        hashed = security.hash_password(password)
        try:
            with db.pool.connection() as c:
                if not security.use_invite(c, invite):
                    raise GoTo("/signup")
                uid = c.execute("INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
                                (email, hashed)).fetchone()["id"]
                return log_in(c, uid, "/setup")
        except UniqueViolation:   # the invite is not used up, because everything rolls back
            problem = "That email already has an account. Log in instead."
    return page(request, "signup.html", None, 400, invite=invite, email=email, problem=problem)


@app.get("/login")
def login_form(request: Request, done: str = ""):
    return page(request, "login.html", None, note={
        "reset": "Password changed. Log in with your new one.",
        "deleted": "Your account and all its data have been deleted."}.get(done))


@app.post("/login")
def login(request: Request, email: str = Form(""), password: str = Form("")):
    email = email.strip().lower()
    if limited(password_tries(request, email)):
        return page(request, "login.html", None, 429, email=email, problem=SLOW_DOWN)
    with db.pool.connection() as c:
        u = c.execute("SELECT id, password_hash FROM users WHERE email = %s", (email,)).fetchone()
    if not security.check_password(u and u["password_hash"], password):
        return page(request, "login.html", None, 400, email=email,
                    problem="That email and password don't match.")
    with db.pool.connection() as c:
        db.cleanup(c)
        c.execute("DELETE FROM attempts WHERE key = %s", (f"login:{email}|{ip(request)}",))
        return log_in(c, u["id"])


@app.post("/logout")
def logout(request: Request, user=Depends(form_from), c=DB):
    security.end_session(c, request.cookies[COOKIE])
    r = RedirectResponse("/login", 303)
    r.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=config.SECURE_COOKIE)
    return r


@app.get("/forgot")
def forgot_form(request: Request):
    if not mailer.ready():
        return page(request, "message.html", None, title="Forgot your password?",
                    text="Ask the person who invited you for a reset link.")
    return page(request, "forgot.html", None)


@app.post("/forgot")
def forgot(request: Request, tasks: BackgroundTasks, email: str = Form("")):
    if not mailer.ready():
        return forgot_form(request)
    email = email.strip().lower()
    if limited([(f"forgot:{email[:254]}", 3), (f"forgot-ip:{ip(request)}", 15)]):
        return page(request, "forgot.html", None, 429, problem=SLOW_DOWN)
    with db.pool.connection() as c:
        u = c.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
        token = security.new_reset(c, u["id"]) if u else None
    if token:   # sent after the reply, so timing doesn't reveal who has an account
        tasks.add_task(mailer.send_reset, email, f"{config.PUBLIC_URL}/reset?token={token}")
    r = page(request, "message.html", None, title="Check your email",
             text="If that email has an account, a reset link is on its way. It works for one hour.")
    r.background = tasks
    return r


@app.get("/reset")
def reset_form(request: Request, token: str = "", c=DB):
    if not security.reset_ok(c, token):
        raise GoTo("/forgot")
    return page(request, "reset.html", None, token=token)


@app.post("/reset")
def reset(request: Request, token: str = Form(""), password: str = Form(""), again: str = Form("")):
    if limited([(f"reset-ip:{ip(request)}", 20)]):
        return page(request, "reset.html", None, 429, token=token, problem=SLOW_DOWN)
    problem = security.password_problem(password, again)
    if problem:
        return page(request, "reset.html", None, 400, token=token, problem=problem)
    with db.pool.connection() as c:
        if not security.reset_ok(c, token):
            raise GoTo("/forgot")
    hashed = security.hash_password(password)
    with db.pool.connection() as c:
        uid = security.use_reset(c, token)
        if not uid:
            raise GoTo("/forgot")
        c.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hashed, uid))
        c.execute("DELETE FROM sessions WHERE user_id = %s", (uid,))   # log out everywhere
    return RedirectResponse("/login?done=reset", 303)


@app.get("/privacy")
def privacy(request: Request):
    return templates.TemplateResponse(request, "privacy.html", {"contact": config.CONTACT_EMAIL})


# --- setup and account ---

def branch_choice(c, user):
    t, r = form.template(), c.execute("SELECT branch FROM settings WHERE user_id = %s", (user["id"],)).fetchone()
    return {"branches": t[1], "branch": (r and r["branch"]) or t[2]} if t else {"branches": ()}


@app.get("/setup")
def setup_form(request: Request, user=Depends(signed_in), c=DB):
    now = shifts.today()
    start = shifts.fortnight_of(now, user["fortnight_start"]) if user["fortnight_start"] else None
    return page(request, "setup.html", user, start=start, monday=now - timedelta(days=now.weekday()), **branch_choice(c, user))


@app.post("/setup")
def setup(request: Request, user=Depends(form_from), c=DB, name: str = Form(""),
          initials: str = Form(""), start: str = Form(""), never: list[int] = Form([]), branch: str = Form("")):
    name, initials = " ".join(name.split()), "".join(initials.split()).upper()
    never = sorted({d for d in never if 0 <= d <= 6})
    try:
        start_day = date.fromisoformat(start)
    except ValueError:
        start_day = None
    now = shifts.today()
    if not 1 <= len(name) <= 80:
        problem = "Enter your name."
    elif not 1 <= len(initials) <= 5:
        problem = "Enter your initials, up to 5 letters."
    elif not start_day or abs((start_day - now).days) > 400:
        problem = "Choose the first day of a fortnight from the past year."
    elif form.template() and start_day.weekday() != 0:
        problem = "Your timesheet form runs Monday to Sunday, so choose a Monday."
    elif branch and branch not in form.branches():
        problem = "Choose a branch from the list."
    elif len(never) == 7:
        problem = "Leave at least one day you might work."
    else:
        c.execute("UPDATE users SET name = %s, initials = %s WHERE id = %s", (name, initials, user["id"]))
        c.execute("""INSERT INTO settings (user_id, fortnight_start, tracking_from, days_never_worked, branch)
                     VALUES (%s, %s, %s, %s, %s) ON CONFLICT (user_id) DO UPDATE
                     SET fortnight_start = EXCLUDED.fortnight_start,
                         days_never_worked = EXCLUDED.days_never_worked,
                         branch = EXCLUDED.branch""",
                  (user["id"], start_day, shifts.fortnight_of(now, start_day), never, branch))
        return RedirectResponse("/", 303)
    shown = {**user, "name": name, "initials": initials, "days_never_worked": never}
    return page(request, "setup.html", shown, 400, start=start_day, problem=problem,
                monday=now - timedelta(days=now.weekday()), **{**branch_choice(c, user), **({"branch": branch} if branch else {})})


@app.get("/account")
def account(request: Request, user=Depends(ready), done: str = ""):
    return page(request, "account.html", user, note="Password changed." if done == "password" else None)


@app.post("/account/password")
def change_password(request: Request, user=Depends(form_from), c=DB, current: str = Form(""),
                    password: str = Form(""), again: str = Form("")):
    if limited(password_tries(request, user['email'])):
        return page(request, "account.html", user, 429, problem=SLOW_DOWN)
    stored = c.execute("SELECT password_hash FROM users WHERE id = %s", (user["id"],)).fetchone()
    problem = security.password_problem(password, again)
    if not security.check_password(stored["password_hash"], current):
        problem = "Your current password isn't right."
    if problem:
        return page(request, "account.html", user, 400, problem=problem)
    c.execute("UPDATE users SET password_hash = %s WHERE id = %s", (security.hash_password(password), user["id"]))
    c.execute("DELETE FROM sessions WHERE user_id = %s", (user["id"],))
    return log_in(c, user["id"], "/account?done=password")


def show_whatsapp(request, c, user, **ctx):
    linked = c.execute("SELECT wa_phone, wa_stopped FROM users WHERE id = %s AND wa_user_id IS NOT NULL",
                       (user["id"],)).fetchone()
    chosen = c.execute("SELECT remind, remind_at, deliver, deliver_at, file_format FROM settings WHERE user_id = %s",
                       (user["id"],)).fetchone()
    return page(request, "whatsapp.html", user, linked=linked, number=config.WA_NUMBER, **{"chosen": chosen, **ctx})


@app.get("/account/whatsapp")
def whatsapp_page(request: Request, user=Depends(ready), c=DB, done: str = ""):
    return show_whatsapp(request, c, user, note="Saved." if done == "saved" else None)


@app.post("/account/whatsapp")
def whatsapp_change(request: Request, user=Depends(ready_form), c=DB, action: str = Form("")):
    if action == "disconnect":
        linking.unlink(c, user["id"])
        return RedirectResponse("/account/whatsapp", 303)
    return show_whatsapp(request, c, user, code=linking.new_code(c, user["id"]))


def evening(text):
    """Reminders ask about the day just finishing, so only afternoon and evening times make sense."""
    try:
        t = time.fromisoformat(text[:5])
    except ValueError:
        return None
    return t if time(12) <= t <= time(23, 30) else None


@app.post("/account/messages")
def message_settings(request: Request, user=Depends(ready_form), c=DB, remind: str = Form(""), remind_at: str = Form(""),
                     deliver: str = Form(""), deliver_at: str = Form(""), file_format: str = Form("")):
    new = {"remind": bool(remind), "remind_at": evening(remind_at), "deliver": bool(deliver),
           "deliver_at": evening(deliver_at), "file_format": file_format}
    if not new["remind_at"] or not new["deliver_at"] or file_format not in ("pdf", "xlsx", "both"):
        return show_whatsapp(request, c, user, problem="Choose times between midday and 11:30pm.")
    c.execute("""UPDATE settings SET remind = %(remind)s, remind_at = %(remind_at)s, deliver = %(deliver)s,
                 deliver_at = %(deliver_at)s, file_format = %(file_format)s WHERE user_id = %(id)s""", {**new, "id": user["id"]})
    if new["remind"] or new["deliver"]:   # turning something on here undoes an earlier "stop"
        c.execute("UPDATE users SET wa_stopped = false WHERE id = %s", (user["id"],))
    return RedirectResponse("/account/whatsapp?done=saved", 303)


@app.get("/account/data.json")
def download(user=Depends(signed_in), c=DB):
    rows = shifts.between(c, user["id"], date.min, date.max)
    hist = c.execute("SELECT work_date, old_value, new_value, source, changed_at FROM shift_history "
                     "WHERE user_id = %s ORDER BY id", (user["id"],)).fetchall()
    keep = ("email", "name", "initials", "fortnight_start", "days_never_worked")
    wa = c.execute("SELECT wa_phone, wa_user_id, wa_linked_at, wa_stopped FROM users WHERE id = %s", (user["id"],)).fetchone()
    texts = c.execute("SELECT received_at, message FROM message_log WHERE user_id = %s AND message IS NOT NULL ORDER BY id",
                      (user["id"],)).fetchall()
    chosen = c.execute("SELECT remind, remind_at, deliver, deliver_at, file_format FROM settings WHERE user_id = %s", (user["id"],)).fetchone()
    data = {"account": {k: user[k] for k in keep}, "whatsapp": wa, "message_settings": chosen, "messages": texts,
            "shifts": {d.isoformat(): e for d, e in sorted(rows.items())}, "history": hist}
    return Response(json.dumps(data, indent=2, default=str), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="timesheet-buddy-data.json"'})


@app.post("/account/delete")
def delete_account(request: Request, user=Depends(form_from), c=DB, current: str = Form("")):
    if limited(password_tries(request, user['email'])):
        return page(request, "account.html", user, 429, problem=SLOW_DOWN)
    stored = c.execute("SELECT password_hash FROM users WHERE id = %s", (user["id"],)).fetchone()
    if not security.check_password(stored["password_hash"], current):
        return page(request, "account.html", user, 400, problem="That password isn't right, so nothing was deleted.")
    c.execute("DELETE FROM users WHERE id = %s", (user["id"],))   # everything else follows
    r = RedirectResponse("/login?done=deleted", 303)
    r.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=config.SECURE_COOKIE)
    return r


# --- timesheet ---

def show_fortnight(request, c, user, day, status=200, **ctx):
    f = shifts.fortnight(c, user, day)
    stale = f["end"] <= shifts.today() and timesheet.is_stale(c, user, f["start"])
    return page(request, "fortnight.html", user, status, f=f, today=shifts.today(), stale=stale, **ctx)


@app.get("/")
def home(request: Request, user=Depends(ready), c=DB, day: str = "", saved: int = 0):
    d = parse_day(day) if day else shifts.today()
    if not date(2000, 1, 1) <= d <= shifts.today() + timedelta(days=13):
        raise HTTPException(404)
    return show_fortnight(request, c, user, d, saved=shifts.change(c, user["id"], saved) if saved else None)


@app.get("/timesheet/{name}")
def timesheet_file(name: str, user=Depends(ready), c=DB):
    day, _, kind = name.partition(".")
    d = parse_day(day)
    if kind not in timesheet.MIME or not date(2000, 1, 1) <= d <= shifts.today():
        raise HTTPException(404)
    export = timesheet.make(c, user, d)
    filename = quote(timesheet.filename(export["data"], kind))
    return Response(timesheet.render(export, kind), media_type=timesheet.MIME[kind],
                    headers={"Content-Disposition": f"attachment; filename=\"timesheet.{kind}\"; filename*=UTF-8''{filename}"})


def saved_url(day, history_id):
    return f"/?day={day}" + (f"&saved={history_id}" if history_id else "")


@app.post("/type")
def type_hours(request: Request, user=Depends(ready_form), c=DB, text: str = Form("")):
    try:
        day, entry = shifts.from_text(c, user["id"], text[:200])
    except ShiftError as e:
        return show_fortnight(request, c, user, shifts.today(), 400, typed=text[:200], problem=str(e))
    return RedirectResponse(saved_url(day, shifts.save(c, user["id"], day, entry, "website")), 303)


@app.post("/undo")
def undo(user=Depends(ready_form), c=DB, change: int = Form(0)):
    day = shifts.undo(c, user["id"], change)
    if not day:
        raise HTTPException(403)
    return RedirectResponse(f"/?day={day}", 303)


def loggable(text):
    d = parse_day(text)
    if not date(2000, 1, 1) <= d <= shifts.today():
        raise HTTPException(404)
    return d


@app.get("/day/{day}")
def day_form(request: Request, day: str, user=Depends(ready), c=DB):
    d = loggable(day)
    entry = shifts.get(c, user["id"], d)
    return page(request, "day.html", user, day=d, entry=entry, form=entry or {},
                history=shifts.history(c, user["id"], d), tz=config.TZ)


@app.post("/day/{day}")
def day_save(request: Request, day: str, user=Depends(ready_form), c=DB, action: str = Form("save"),
             start: str = Form(""), finish: str = Form(""), lunch_from: str = Form(""), lunch_to: str = Form("")):
    d = loggable(day)
    try:
        new = {"off": lambda: dict(shifts.OFF), "clear": lambda: None}.get(
            action, lambda: shifts.worked(start, finish, lunch_from, lunch_to))()
    except ShiftError as e:
        return page(request, "day.html", user, 400, day=d, entry=shifts.get(c, user["id"], d), problem=str(e),
                    form={"start": start, "finish": finish, "lunch_from": lunch_from, "lunch_to": lunch_to},
                    history=shifts.history(c, user["id"], d), tz=config.TZ)
    return RedirectResponse(saved_url(d, shifts.save(c, user["id"], d, new, "website")), 303)
