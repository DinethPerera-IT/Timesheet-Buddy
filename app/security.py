"""Passwords, logins, invite and reset links, and attempt limits."""
import hashlib
import hmac
import secrets
import threading

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_slots = threading.Semaphore(4)   # hashing is memory-hungry, so limit how many run at once
_DUMMY = _hasher.hash(secrets.token_hex(16))
MIN_PASSWORD, MAX_PASSWORD = 10, 200


def hash_password(password):
    with _slots:
        return _hasher.hash(password)


def check_password(stored, password):
    """stored may be None. It still does the work, so timing doesn't reveal who has an account."""
    if len(password) > MAX_PASSWORD:
        return False
    with _slots:
        try:
            _hasher.verify(stored or _DUMMY, password)
        except (VerificationError, InvalidHashError):
            return False
    return stored is not None


def password_problem(password, again):
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters for your password."
    if len(password) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters for your password."
    if password != again:
        return "The two passwords don't match."
    return None


def _hash(token):
    return hashlib.sha256(token.encode()).digest()


def same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


# --- sessions ---

def start_session(c, user_id):
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES (%s, %s, %s, now() + interval '30 days')",
              (_hash(token), user_id, secrets.token_urlsafe(24)))
    return token


def user_for_session(c, token):
    if not token:
        return None
    return c.execute(
        """SELECT u.id, u.email, u.name, u.initials, s.csrf,
                  t.fortnight_start, t.tracking_from, t.days_never_worked
           FROM sessions s JOIN users u ON u.id = s.user_id
           LEFT JOIN settings t ON t.user_id = u.id
           WHERE s.token_hash = %s AND s.expires_at > now()""", (_hash(token),)).fetchone()


def end_session(c, token):
    c.execute("DELETE FROM sessions WHERE token_hash = %s", (_hash(token),))


# --- invite and reset links ---

def new_invite(c):
    token = secrets.token_urlsafe(24)
    c.execute("INSERT INTO invites VALUES (%s, now() + interval '7 days')", (_hash(token),))
    return token


def invite_ok(c, token):
    return bool(c.execute("SELECT 1 FROM invites WHERE token_hash = %s AND used_at IS NULL "
                          "AND expires_at > now()", (_hash(token),)).fetchone())


def use_invite(c, token):
    """True once per invite, even if two people press the button together."""
    return bool(c.execute("UPDATE invites SET used_at = now() WHERE token_hash = %s "
                          "AND used_at IS NULL AND expires_at > now() RETURNING 1",
                          (_hash(token),)).fetchone())


def new_reset(c, user_id):
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM password_resets WHERE user_id = %s", (user_id,))
    c.execute("INSERT INTO password_resets VALUES (%s, %s, now() + interval '1 hour')",
              (_hash(token), user_id))
    return token


def reset_ok(c, token):
    return bool(c.execute("SELECT 1 FROM password_resets WHERE token_hash = %s "
                          "AND expires_at > now()", (_hash(token),)).fetchone())


def use_reset(c, token):
    r = c.execute("DELETE FROM password_resets WHERE token_hash = %s AND expires_at > now() "
                  "RETURNING user_id", (_hash(token),)).fetchone()
    return r and r["user_id"]


# --- attempt limits ---

def allow(c, key, limit):
    """Record one attempt. False once there are more than `limit` in 15 minutes."""
    # One at a time for each key, or a burst of tries could all be counted before any is saved.
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
    c.execute("INSERT INTO attempts (key) VALUES (%s)", (key,))
    n = c.execute("SELECT count(*) AS n FROM attempts WHERE key = %s "
                  "AND at > now() - interval '15 minutes'", (key,)).fetchone()["n"]
    return n <= limit
