"""Password reset code delivery for SmartMail.

When SMTP settings are present in the environment the code is emailed through
``smtplib``. Otherwise the code is written to the server terminal so local
development and testing work without a mail account.
"""

import logging
import os
import smtplib
from email.message import EmailMessage

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 15


def _setting(name, default=""):
    return (os.environ.get(name) or default).strip()


def smtp_is_configured():
    return bool(
        _setting("SMTP_HOST")
        and (_setting("SMTP_FROM") or _setting("SMTP_USERNAME"))
    )


def send_password_reset_code(email, code, expires_minutes):
    """Deliver a reset code. Returns True when it was handed off successfully."""
    if smtp_is_configured():
        return _send_with_smtp(email, code, expires_minutes)

    logger.warning(
        "PASSWORD RESET CODE for %s: %s (valid for %d minutes). "
        "Set SMTP_HOST/SMTP_FROM in .env to deliver reset codes by email.",
        email,
        code,
        expires_minutes,
    )
    return True


def _send_with_smtp(email, code, expires_minutes):
    host = _setting("SMTP_HOST")
    try:
        port = int(_setting("SMTP_PORT", "587") or 587)
    except ValueError:
        port = 587
    username = _setting("SMTP_USERNAME")
    password = _setting("SMTP_PASSWORD")
    sender = _setting("SMTP_FROM", username)
    use_tls = _setting("SMTP_USE_TLS", "true").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }

    message = EmailMessage()
    message["Subject"] = "Your SmartMail password reset code"
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "Your SmartMail password reset code is "
        f"{code}.\n\n"
        f"It expires in {expires_minutes} minutes. If you did not request a "
        "password reset, you can ignore this email."
    )

    try:
        with smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            if use_tls:
                server.starttls()
            if username and password:
                server.login(username, password)
            server.send_message(message)
        return True
    except Exception as exc:
        logger.error("Failed to send password reset email to %s: %s", email, exc)
        return False
