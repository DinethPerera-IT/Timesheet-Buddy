"""Handles stored messages one at a time, and sends the replies.

A message is only marked done in the same step that saves the hours and the reply. So if the
server stops halfway, nothing is lost and nothing is saved twice.
"""
import logging
import threading
from datetime import datetime, timedelta

import httpx
from psycopg.types.json import Jsonb

from app import bot, config, db, linking, security, shifts, timesheet

log = logging.getLogger("timesheet.whatsapp")
wake = threading.Event()
QUIET = {"reaction", "system", "unsupported", "ephemeral"}
RETRY_SECONDS = [5, 30, 120, 600]
JOBS_EVERY = timedelta(seconds=20)
# Not u.*: the bot isn't allowed to read emails or passwords.
PERSON = "u.id, u.name, u.initials, u.wa_user_id, u.wa_phone, u.wa_linked_at, u.wa_stopped, u.wa_last_in"
NOT_LINKED = ("Hi, this is Timesheet Buddy. This WhatsApp isn't connected to an account yet. "
              "Log in on the website, then open Account and Connect WhatsApp.")


def read(m):
    """(text, button id) from one message."""
    kind = m.get("type")
    if kind == "text":
        return m["text"]["body"], None
    if kind == "interactive" and m["interactive"].get("type") == "button_reply":
        return "", m["interactive"]["button_reply"]["id"]
    if kind == "button":
        return "", m["button"].get("payload", "")
    return None, None


def find_user(c, wa_user_id, phone):
    cols = (f"SELECT {PERSON}, t.fortnight_start, t.tracking_from, t.days_never_worked, t.remind_at, t.file_format "
            "FROM users u LEFT JOIN settings t ON t.user_id = u.id WHERE ")
    if wa_user_id:
        return c.execute(cols + "u.wa_user_id = %s", (wa_user_id,)).fetchone()
    return c.execute(cols + "u.wa_phone = %s", (phone,)).fetchone() if phone else None


def answer(c, m):
    """Work out the reply to one message. Returns (user id or None, [Say])."""
    wa_user_id, phone = m.get("from_user_id"), m.get("from")
    who = wa_user_id or f"phone:{phone}"
    user = find_user(c, wa_user_id, phone)
    text, button = read(m)
    if text is None:
        if m.get("type") in QUIET:
            return user and user["id"], []
        return user and user["id"], [bot.Say("I can only read text. Send your hours like *8-6 lunch 12:30-1*.")] if user else []

    code = linking.code_in(text)
    if code:
        if not security.allow(c, f"walink:{who}", 5):
            return None, []
        got = linking.link(c, code, who, phone)
        if got == "taken":
            return None, [bot.Say("This WhatsApp is already connected to another account. Disconnect it there first.")]
        if not got:
            return None, [bot.Say("That code isn't right or has expired. Get a new one from the website.")]
        heard_from(c, got)
        return got, [bot.Say("✅ Connected. " + bot.HELP)]
    if not user:
        # At most one reply per 15 minutes, so strangers can't run up messages.
        return None, [bot.Say(NOT_LINKED)] if security.allow(c, f"wahello:{who}", 1) else []
    heard_from(c, user["id"])
    if not user["fortnight_start"]:
        return user["id"], [bot.Say("Finish your timesheet setup on the website first.")]
    if phone and phone != user["wa_phone"]:
        c.execute("UPDATE users SET wa_phone = %s WHERE id = %s", (phone, user["id"]))
    return user["id"], bot.reply(c, user, text, button, small_hours=shifts.now().hour < 4)


def heard_from(c, user_id):
    """Their message lets the bot send ordinary messages for the next 24 hours."""
    c.execute("UPDATE users SET wa_last_in = greatest(wa_last_in, %s) WHERE id = %s", (shifts.now(), user_id))


def message_body(m, say):
    """One message in the format Meta expects. A file is only named here, and made when it's sent."""
    to = {"to": m["from"]} if m.get("from") else {"recipient": m["from_user_id"]}
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", **to}
    if say.file:
        return {**body, "type": "document", "file": list(say.file), "caption": say.text[:1024]}
    if say.template:
        name, values = say.template
        return {**body, "type": "template", "template": {"name": name, "language": {"code": "en"}, "components": [
            {"type": "body", "parameters": [{"type": "text", "text": v} for v in values]},
            *({"type": "button", "sub_type": "quick_reply", "index": str(i),
               "parameters": [{"type": "payload", "payload": b}]} for i, (b, _) in enumerate(say.buttons))]}}
    if not say.buttons:
        return {**body, "type": "text", "text": {"body": say.text[:4096]}}
    return {**body, "type": "interactive", "interactive": {
        "type": "button", "body": {"text": say.text[:1024]},
        "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t[:20]}} for i, t in say.buttons[:3]]}}}


def queue(c, user, say, once=False, expires=None):
    """Queue a message the person didn't just ask for."""
    uid = user["wa_user_id"]
    who = {"from": user["wa_phone"], "from_user_id": uid if not uid.startswith("phone:") else None}
    c.execute("INSERT INTO outbox (user_id, body, once, expires_at) VALUES (%s, %s, %s, %s)",
              (user["id"], Jsonb(message_body(who, say)), once, expires))


def handle_one():
    """Handle the oldest waiting message. False when there are none."""
    with db.pool.connection() as c:
        row = c.execute("SELECT id, message, attempts FROM message_log WHERE done_at IS NULL "
                        "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
        if not row:
            return False
        m, user_id = row["message"], None
        try:
            with c.transaction():
                # "Today" is the day the message was sent, even if it arrives late after an outage.
                sent = datetime.fromtimestamp(int(m["timestamp"]), config.TZ)
                with shifts.at(sent):
                    user_id, says = answer(c, m)
                for say in says:
                    c.execute("INSERT INTO outbox (user_id, body) VALUES (%s, %s)", (user_id, Jsonb(message_body(m, say))))
        except Exception:
            log.exception("Could not handle message %s", row["id"])
            if row["attempts"] < 2:
                c.execute("UPDATE message_log SET attempts = attempts + 1 WHERE id = %s", (row["id"],))
                return True
            try:
                sorry = bot.Say("Something went wrong, so I haven't saved that. Try again, or use the website.")
                c.execute("INSERT INTO outbox (body) VALUES (%s)", (Jsonb(message_body(m, sorry)),))
            except Exception:   # never let one bad message hold up everyone else's
                log.exception("Could not queue an apology for message %s", row["id"])
        c.execute("UPDATE message_log SET done_at = now(), user_id = %s WHERE id = %s", (user_id, row["id"]))
    return True


def attach(c, http, body):
    """Make the file and upload it. Returns (body with the file attached, None) or (None, failed reply)."""
    export_id, kind = body["file"]
    export = c.execute("SELECT * FROM exports WHERE id = %s", (export_id,)).fetchone()
    name = timesheet.filename(export["data"], kind)
    r = http.post(f"{config.WA_API}/{config.WA_PHONE_ID}/media", headers={"Authorization": f"Bearer {config.WA_TOKEN}"},
                  data={"messaging_product": "whatsapp", "type": timesheet.MIME[kind]},
                  files={"file": (f"timesheet.{kind}", timesheet.render(export, kind), timesheet.MIME[kind])})
    if not r.is_success:
        return None, r
    doc = {"id": r.json()["id"], "filename": name, **({"caption": body["caption"]} if body["caption"] else {})}
    return {**{k: v for k, v in body.items() if k not in ("file", "caption")}, "document": doc}, None


def send_one(http):
    """Send the oldest message that's due. False when there are none."""
    with db.pool.connection() as c:
        row = c.execute("SELECT *, expires_at < %s AS too_late FROM outbox WHERE done_at IS NULL AND next_at <= now() "
                        "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED", (shifts.now(),)).fetchone()
        if not row:
            return False
        if row["too_late"] or (row["once"] and row["started_at"]):
            # Started but never finished: it may have been sent just before a crash, so don't repeat it.
            c.execute("UPDATE outbox SET done_at = now(), failed = true WHERE id = %s", (row["id"],))
            log.warning("Skipped message %s: %s", row["id"], "too late" if row["too_late"] else "it may already have been sent")
            return True
        if row["once"]:
            c.execute("UPDATE outbox SET started_at = now() WHERE id = %s", (row["id"],))
            c.commit()
        again = True
        try:
            body, r = row["body"], None
            if "file" in body:
                body, r = attach(c, http, body)
            r = r or http.post(f"{config.WA_API}/{config.WA_PHONE_ID}/messages", json=body,
                               headers={"Authorization": f"Bearer {config.WA_TOKEN}"})
            if r.is_success:
                c.execute("UPDATE outbox SET done_at = now() WHERE id = %s", (row["id"],))
                return True
            try:
                code = r.json()["error"]["code"]
            except (ValueError, KeyError, TypeError):
                code = None
            log.error("WhatsApp refused message %s: HTTP %s, code %s%s", row["id"], r.status_code, code, WHY.get(code, ""))
            again = r.status_code >= 500 or r.status_code == 429 or code in (4, 190, 130429, 131056)
        except httpx.HTTPError as e:
            log.error("Could not reach WhatsApp for message %s: %s", row["id"], type(e).__name__)
            # If the connection was made, WhatsApp may have it already.
            again = not row["once"] or isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
        except Exception:
            log.exception("Could not build message %s", row["id"])
        if again and row["attempts"] < len(RETRY_SECONDS):
            c.execute("UPDATE outbox SET attempts = attempts + 1, started_at = NULL, next_at = now() + make_interval(secs => %s) "
                      "WHERE id = %s", (RETRY_SECONDS[row["attempts"]], row["id"]))
        else:
            c.execute("UPDATE outbox SET done_at = now(), failed = true WHERE id = %s", (row["id"],))
    return True


WHY = {190: " (WA_TOKEN has expired or is wrong)", 131047: " (more than 24 hours since they last wrote)",
       132001: " (the template isn't approved yet. Run scripts/whatsapp-templates.sh)",
       131042: " (WhatsApp needs a payment method)", 131030: " (add this number to Meta's test list)"}


def tidy():
    with db.pool.connection() as c:
        c.execute("DELETE FROM attempts WHERE at < now() - interval '1 day'")
        c.execute("UPDATE message_log SET message = NULL WHERE message IS NOT NULL AND done_at < now() - interval '30 days'")
        c.execute("DELETE FROM outbox WHERE done_at < now() - interval '30 days'")
        c.execute("DELETE FROM wa_codes WHERE expires_at < now()")


def run(stop):
    """The worker. Wakes for each new message, and checks every few seconds anyway."""
    from app import jobs   # it needs this file too
    last_tidy = last_jobs = None
    with httpx.Client(timeout=15) as http:
        while not stop.is_set():
            wake.wait(5)
            wake.clear()
            try:
                if last_jobs is None or datetime.now() - last_jobs > JOBS_EVERY:
                    last_jobs = datetime.now()
                    jobs.run_due()
                while not stop.is_set() and handle_one():
                    while send_one(http):
                        pass
                while not stop.is_set() and send_one(http):
                    pass
                if last_tidy is None or datetime.now() - last_tidy > timedelta(hours=1):
                    tidy()
                    last_tidy = datetime.now()
            except Exception:   # for example, the database restarting
                log.exception("The WhatsApp worker hit a problem and will keep going")
                stop.wait(5)
