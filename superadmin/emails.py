# instructors/emails.py
import logging

import requests
from django.conf import settings

BREVO_ENDPOINT = "https://api.brevo.com/v3/smtp/email"

logger = logging.getLogger(__name__)


class BrevoEmailError(Exception):
    pass


def send_admin_otp_email(to_email: str, otp: str, ttl_minutes: int) -> None:
    """
    Raises BrevoEmailError on any failure so the view can respond 502
    and record `email_error` on the challenge row.
    """
    api_key = getattr(settings, "BREVO_API_KEY", "")
    if not api_key:
        raise BrevoEmailError("BREVO_API_KEY is not configured.")

    payload = {
        "sender": {
            "name": getattr(settings, "BREVO_SENDER_NAME", "Gocyn"),
            "email": getattr(settings, "BREVO_SENDER_EMAIL", "no-reply@gocyn.com"),
        },
        "to": [{"email": to_email}],
        "subject": f"Your Gocyn admin code: {otp}",
        "htmlContent": (
            f"<div style='font-family:Arial,sans-serif;max-width:480px;margin:auto;"
            f"padding:24px;border:1px solid #e5e7eb'>"
            f"<h2 style='color:#1e40af;margin:0 0 12px'>Gocyn Partner Admin</h2>"
            f"<p style='color:#374151;font-size:14px'>Your one-time login code is:</p>"
            f"<div style='font-size:32px;letter-spacing:8px;font-weight:800;"
            f"color:#111827;padding:16px 0;text-align:center;background:#f3f4f6;"
            f"border-radius:6px'>{otp}</div>"
            f"<p style='color:#6b7280;font-size:12px;margin-top:16px'>"
            f"This code expires in <b>{ttl_minutes} minutes</b>. "
            f"If you didn't try to log in, change your password immediately.</p>"
            f"</div>"
        ),
    }

    try:
        res = requests.post(
            BREVO_ENDPOINT,
            headers={
                "accept": "application/json",
                "api-key": api_key,
                "content-type": "application/json",
            },
            json=payload,
            timeout=10,
        )
    except requests.RequestException as exc:
        raise BrevoEmailError(f"Network error: {exc}") from exc

    if res.status_code >= 400:
        logger.error(
            "Brevo send failed status=%s body=%s",
            res.status_code,
            res.text[:500],
        )
        raise BrevoEmailError(
            f"Brevo responded {res.status_code}: {res.text[:200]}"
        )
