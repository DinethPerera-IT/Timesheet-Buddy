"""Settings, all read from the environment (see .env.example)."""
import os
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

DATABASE_URL = os.environ.get("DATABASE_URL", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/")
_u = urlsplit(PUBLIC_URL)
ORIGIN = f"{_u.scheme}://{_u.netloc}".lower()
SECURE_COOKIE = _u.scheme == "https"
TZ = ZoneInfo("Pacific/Auckland")

SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "")
