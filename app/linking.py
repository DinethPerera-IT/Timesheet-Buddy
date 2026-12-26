"""Connecting a WhatsApp number to an account.

The website shows a code, and the person sends it from their own WhatsApp. That proves the
number is theirs, and it means the bot never messages someone who didn't ask.
"""
import re
import secrets

from app.security import _hash

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I/L, which look alike
CODE_RE = re.compile(rf"^\s*(?:link|connect)\s+([{ALPHABET}]{{4}})[\s-]?([{ALPHABET}]{{4}})\s*$", re.I)


def new_code(c, user_id):
    code = "".join(secrets.choice(ALPHABET) for _ in range(8))
    c.execute("""INSERT INTO wa_codes VALUES (%s, %s, now() + interval '15 minutes')
                 ON CONFLICT (user_id) DO UPDATE SET code_hash = EXCLUDED.code_hash,
                                                     expires_at = EXCLUDED.expires_at""",
              (user_id, _hash(code)))
    return f"{code[:4]}-{code[4:]}"


def code_in(text):
    m = CODE_RE.match(text)
    return (m[1] + m[2]).upper() if m else None


def link(c, code, wa_user_id, phone):
    """Returns the user id, "taken" if this WhatsApp belongs to another account, or None."""
    r = c.execute("SELECT user_id FROM wa_codes WHERE code_hash = %s AND expires_at > now() FOR UPDATE",
                  (_hash(code),)).fetchone()
    if not r:
        return None
    if c.execute("SELECT 1 FROM users WHERE wa_user_id = %s AND id <> %s", (wa_user_id, r["user_id"])).fetchone():
        return "taken"
    c.execute("DELETE FROM wa_codes WHERE user_id = %s", (r["user_id"],))
    c.execute("UPDATE users SET wa_user_id = %s, wa_phone = %s, wa_linked_at = now(), wa_stopped = false "
              "WHERE id = %s", (wa_user_id, phone, r["user_id"]))
    return r["user_id"]


def unlink(c, user_id):
    c.execute("UPDATE users SET wa_user_id = NULL, wa_phone = NULL, wa_linked_at = NULL, wa_last_in = NULL, "
              "wa_stopped = false WHERE id = %s", (user_id,))
    c.execute("DELETE FROM wa_codes WHERE user_id = %s", (user_id,))
    c.execute("DELETE FROM conversations WHERE user_id = %s", (user_id,))
