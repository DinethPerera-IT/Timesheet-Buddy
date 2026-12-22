"""Database connection pool and migrations."""
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import config

pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"row_factory": dict_row})


def migrate():
    """Run each new file in migrations/ once, in order, all or nothing."""
    with pool.connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(720431)")
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
        done = {r["name"] for r in c.execute("SELECT name FROM schema_migrations")}
        for f in sorted((Path(__file__).parent / "migrations").glob("*.sql")):
            if f.name not in done:
                c.execute(f.read_text())
                c.execute("INSERT INTO schema_migrations VALUES (%s)", (f.name,))


def cleanup(c):
    """Delete expired logins, links and old login attempts."""
    c.execute("DELETE FROM sessions WHERE expires_at < now()")
    c.execute("DELETE FROM password_resets WHERE expires_at < now()")
    c.execute("DELETE FROM invites WHERE expires_at < now()")
    c.execute("DELETE FROM attempts WHERE at < now() - interval '1 day'")
