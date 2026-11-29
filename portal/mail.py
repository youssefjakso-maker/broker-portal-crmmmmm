"""Broker Portal — mail infrastructure (Gmail SMTP).

Foundation for the email features (password reset, follow-up reminders).
Settings are read from the environment on every call, never at import
time, so tests can change them with monkeypatch.setenv. No sender
address or credential is hard-coded, and the password is never logged.
"""
import os
import smtplib
from email.message import EmailMessage

from .core import _feature_enabled


class MailError(Exception):
    """Raised for any mail failure; callers decide what to do with it."""


def _mail_settings():
    user = (os.environ.get("BROKER_PORTAL_MAIL_USER") or "").strip()
    password = os.environ.get("BROKER_PORTAL_MAIL_PASSWORD") or ""
    mail_from = (os.environ.get("BROKER_PORTAL_MAIL_FROM") or "").strip() or user
    return user, password, mail_from


def mail_enabled() -> bool:
    """True only when the `email` feature flag is on and user + password are set."""
    user, password, _mail_from = _mail_settings()
    return bool(_feature_enabled("email") and user and password)


def send_mail(to: str, subject: str, body_text: str, sender_name: str = "Broker Portal") -> None:
    """Send one plain-text message via Gmail SMTP.

    Raises MailError("mail not configured") when mail is disabled or
    unconfigured, and MailError (never a raw smtplib exception) on any
    SMTP/network failure. The body is bilingual: callers pass the Arabic
    text first, then the English text.
    """
    user, password, mail_from = _mail_settings()
    if not mail_enabled():
        raise MailError("mail not configured")

    try:
        msg = EmailMessage()
        msg["From"] = f"{sender_name} <{mail_from}>"
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body_text)

        with smtplib.SMTP("smtp.gmail.com", 587) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError, ValueError) as exc:
        raise MailError(f"failed to send mail to {to}: {exc}") from exc
