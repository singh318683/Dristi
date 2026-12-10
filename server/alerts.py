"""Owner alerts by email. Never blocks or fails the request that triggered it.

Uses ALERT_SMTP_HOST / ALERT_SMTP_PORT / ALERT_SMTP_USER / ALERT_SMTP_PASSWORD /
ALERT_SMTP_FROM. Each falls back to the SMTP_* variable of the same name that the
sign-in link already uses. Nothing is sent when no host is set.
ALERT_EMAIL_TO picks the inbox (default: the support address below).
"""
from __future__ import annotations

import logging
import os
import smtplib
import threading
from email.message import EmailMessage

log = logging.getLogger("drishti.alerts")

DEFAULT_TO = "info@ikshana-solutions.com"
SEND_TIMEOUT = 6  # seconds, for each SMTP step
WAIT_LIMIT = 8    # seconds the request waits for the mail at most


def _env(name: str) -> str:
    return (os.environ.get("ALERT_" + name) or os.environ.get(name) or "").strip()


def configured() -> bool:
    return bool(_env("SMTP_HOST"))


def recipient() -> str:
    return (os.environ.get("ALERT_EMAIL_TO") or "").strip() or DEFAULT_TO


def _line(value: str) -> str:
    return " ".join(str(value or "").split())[:200]


def _deliver(subject: str, body: str) -> None:
    host = _env("SMTP_HOST")
    port = int(_env("SMTP_PORT") or "587")
    user = _env("SMTP_USER")
    password = os.environ.get("ALERT_SMTP_PASSWORD") or os.environ.get("SMTP_PASSWORD") or ""
    sender = _env("SMTP_FROM") or user or "noreply@localhost"
    msg = EmailMessage()
    msg["Subject"] = _line(subject)
    msg["From"] = sender
    msg["To"] = recipient()
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=SEND_TIMEOUT) as smtp:
        if port != 25:
            smtp.starttls()
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


def send(subject: str, body: str) -> bool:
    """Try to send. Returns True only when the mail was handed to the server.

    Any error is logged (without the password) and swallowed. The call returns after
    WAIT_LIMIT seconds even if the mail server hangs.
    """
    if not configured():
        return False
    result = {"ok": False}

    def work() -> None:
        try:
            _deliver(subject, body)
            result["ok"] = True
        except Exception as err:  # noqa: BLE001 - an alert must never break the request
            log.warning("alert email failed: %s", type(err).__name__)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(WAIT_LIMIT)
    return result["ok"]


def report_alert(report_id: str, astrologer_name: str, astrologer_id: str, session_id: str,
                 reason: str, created: str, device: str) -> bool:
    base = (os.environ.get("APP_PUBLIC_URL") or "").rstrip("/")
    lines = [
        "A new report came in on Drishti live astrologers.",
        "",
        "Astrologer: " + (_line(astrologer_name) or "(unknown)") + " (" + _line(astrologer_id) + ")",
        "Session: " + (_line(session_id) or "(none)"),
        "Reason: " + str(reason or "").strip()[:300],
        "Time (UTC): " + _line(created),
        "Reported from device: " + _line(device)[:8] + "...",
        "Report id: " + _line(report_id),
        "",
        "Review it on the admin page: " + (base + "/#admin" if base else "open your site and add #admin to the address"),
    ]
    return send("Drishti report: " + (_line(astrologer_name) or "astrologer"), "\n".join(lines) + "\n")
