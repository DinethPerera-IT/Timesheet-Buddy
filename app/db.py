"""Database connection pool, migrations, and what each part of the app is allowed to touch."""
import sys
from pathlib import Path

from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from app import config

pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row})


MIGRATIONS = Path(__file__).parent / "migrations"

# The website and the bot each have their own database user, with only the access listed here.
# The bot is reached by strangers' messages, so it can't see emails, passwords, logins or invites.
ALLOWED = {
    "web": """
        GRANT SELECT, INSERT, UPDATE, DELETE ON users, settings, shifts, sessions, invites, password_resets,
              attempts, wa_codes TO {who};
        GRANT SELECT, INSERT ON shift_history, exports TO {who};
        GRANT SELECT, DELETE ON conversations TO {who};
        GRANT SELECT ON message_log, schema_migrations TO {who};""",
    "bot": """
        GRANT SELECT (id, name, initials, wa_user_id, wa_phone, wa_linked_at, wa_stopped, wa_last_in),
              UPDATE (wa_user_id, wa_phone, wa_linked_at, wa_stopped, wa_last_in) ON users TO {who};
        GRANT SELECT, UPDATE (remind) ON settings TO {who};
        GRANT SELECT, INSERT, UPDATE, DELETE ON shifts, conversations, message_log, outbox, wa_codes, attempts TO {who};
        GRANT SELECT, INSERT ON shift_history, exports, job_runs TO {who};
        GRANT SELECT ON schema_migrations TO {who};""",
}


def set_up_users(users):
    """users: {"web": (name, password), "bot": (name, password)}. Safe to run again."""
    with pool.connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(720432)")
        db_name = sql.Identifier(c.info.dbname)
        for part, (name, password) in users.items():
            who = sql.Identifier(name)
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone():
                c.execute(sql.SQL("CREATE ROLE {}").format(who))
            c.execute(sql.SQL("ALTER ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(who, sql.Literal(password)))
            c.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(who))
            c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db_name, who))
            c.execute(sql.SQL(ALLOWED[part]).format(who=who))


def start():
    """Connect, and refuse to run on a database that hasn't been updated for this version."""
    try:
        pool.open(wait=True, timeout=30)
        with pool.connection() as c:
            done = {r["name"] for r in c.execute("SELECT name FROM schema_migrations")}
    except Exception as e:
        reason = "no answer, or the wrong password" if isinstance(e, PoolTimeout) else type(e).__name__
        sys.exit(f"Can't use the database ({reason}). Run scripts/update.sh.")
    if new := sorted(f.name for f in MIGRATIONS.glob("*.sql") if f.name not in done):
        sys.exit(f"The database needs updating first ({', '.join(new)}). Run scripts/update.sh.")


def migrate():
    """Run each new file in migrations/ once, in order, all or nothing."""
    with pool.connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(720431)")
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
        done = {r["name"] for r in c.execute("SELECT name FROM schema_migrations")}
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if f.name not in done:
                c.execute(f.read_text())
                c.execute("INSERT INTO schema_migrations VALUES (%s)", (f.name,))


def cleanup(c):
    """Delete expired logins, links and old login attempts."""
    c.execute("DELETE FROM sessions WHERE expires_at < now()")
    c.execute("DELETE FROM password_resets WHERE expires_at < now()")
    c.execute("DELETE FROM invites WHERE expires_at < now()")
    c.execute("DELETE FROM attempts WHERE at < now() - interval '1 day'")
