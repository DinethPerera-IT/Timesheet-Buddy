"""Settings, all read from the environment (see .env.example)."""
import os
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

DATABASE_URL = os.environ.get("DATABASE_URL", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/")
_u = urlsplit(PUBLIC_URL)
ORIGIN = f"{_u.scheme}://{_u.netloc}".lower()
SECURE_COOKIE = _u.scheme == "https"
TEMPLATE = os.environ.get("TIMESHEET_TEMPLATE") or str(Path(__file__).resolve().parent.parent / "private/timesheet-template.xlsx")
TZ = ZoneInfo("Pacific/Auckland")

SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "")

# WhatsApp. The website only needs the number. Only the bot container gets the secrets.
WA_NUMBER = "".join(ch for ch in os.environ.get("WA_NUMBER", "") if ch.isdigit())
WA_ACCOUNT_ID = os.environ.get("WA_ACCOUNT_ID", "")   # only for setting up templates
WA_PHONE_ID = os.environ.get("WA_PHONE_ID", "")
WA_TOKEN = os.environ.get("WA_TOKEN", "")
WA_APP_SECRET = os.environ.get("WA_APP_SECRET", "")
WA_VERIFY_TOKEN = os.environ.get("WA_VERIFY_TOKEN", "")
WA_API = os.environ.get("WA_API", "https://graph.facebook.com/v27.0").rstrip("/")
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "")
