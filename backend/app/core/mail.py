"""Outbound email (invitations, password reset). Never logs message bodies: they carry
one-time links."""

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import Settings

log = logging.getLogger("datacore.mail")


def mail_configured(settings: Settings) -> bool:
    return bool(settings.smtp_host)


def _send(settings: Settings, to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.mail_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    assert settings.smtp_host
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_username and settings.smtp_password:
            smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        smtp.send_message(msg)


async def send_mail(settings: Settings, to: str, subject: str, body: str) -> bool:
    """Returns True if handed to the SMTP server. Failures are logged without content."""
    if not mail_configured(settings):
        return False
    try:
        await asyncio.to_thread(_send, settings, to, subject, body)
        return True
    except (OSError, smtplib.SMTPException) as exc:
        log.warning("mail_send_failed", extra={"error_type": type(exc).__name__})
        return False
