"""Sends email through any SMTP service, such as Brevo."""
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app import config

log = logging.getLogger("timesheet.mail")


def send_reset(to, link):
    if not (config.SMTP_HOST and config.MAIL_FROM):
        log.warning("Password reset asked for, but email isn't set up. Use the reset-link command.")
        return
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Reset your Timesheet Buddy password", config.MAIL_FROM, to
    m.set_content(f"Use this link within an hour to choose a new password:\n\n{link}\n\n"
                  "If you didn't ask for this, ignore this email. Your password stays the same.\n")
    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as s:
            s.starttls(context=ssl.create_default_context())
            if config.SMTP_USER:
                s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(m)
    except (OSError, smtplib.SMTPException) as e:
        log.error("Could not send the reset email: %s", type(e).__name__)
