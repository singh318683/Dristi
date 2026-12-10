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


def _deliver(subject: str, body: str, to: str = "", default_from: str = "", reply_to: str = "") -> None:
    host = _env("SMTP_HOST")
    port = int(_env("SMTP_PORT") or "587")
    user = _env("SMTP_USER")
    password = os.environ.get("ALERT_SMTP_PASSWORD") or os.environ.get("SMTP_PASSWORD") or ""
    sender = _env("SMTP_FROM") or default_from or user or "noreply@localhost"
    msg = EmailMessage()
    msg["Subject"] = _line(subject)
    msg["From"] = sender
    msg["To"] = to or recipient()
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=SEND_TIMEOUT) as smtp:
        if port != 25:
            smtp.starttls()
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


def send(subject: str, body: str, to: str = "", default_from: str = "", reply_to: str = "",
         wait: float = WAIT_LIMIT) -> bool:
    """Try to send. Returns True only when the mail was handed to the server.

    Any error is logged (without the password) and swallowed. The call returns after
    "wait" seconds (WAIT_LIMIT unless given) even if the mail server hangs. "to" defaults
    to the owner inbox.
    """
    if not configured():
        return False
    result = {"ok": False}

    def work() -> None:
        try:
            _deliver(subject, body, to, default_from, reply_to)
            result["ok"] = True
        except Exception as err:  # noqa: BLE001 - an alert must never break the request
            log.warning("alert email failed: %s", type(err).__name__)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(wait)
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


JOIN_URL = "https://dristi-six.vercel.app/join"
APPROVAL_WAIT = 4  # seconds an approval waits for the mail at most


def approval_email(email: str, name: str) -> bool:
    """Tell an astrologer they were approved (or reinstated). Does nothing without SMTP.

    The sign-in link always points at the website page, because the Drishti apps only
    offer sign-in and the free trial and plans are chosen on the web.
    """
    email = _line(email)
    if not configured() or "@" not in email:
        return False
    who = _line(name) or "there"
    body = "\n".join([
        "Hi " + who + ",",
        "",
        "Good news: your Drishti astrologer account is approved.",
        "",
        "Next steps:",
        "1. Sign in at " + JOIN_URL + " to start your free 90-day trial or choose a plan.",
        "2. Then go online from the Drishti app (Astrologer > Sign in).",
        "",
        "\u0928\u092e\u0938\u094d\u0924\u0947, \u0906\u092a\u0915\u093e \u0926\u0943\u0937\u094d\u091f\u093f \u091c\u094d\u092f\u094b\u0924\u093f\u0937\u0940 \u0916\u093e\u0924\u093e \u0938\u094d\u0935\u0940\u0915\u0943\u0924 \u0939\u094b \u0917\u092f\u093e \u0939\u0948\u0964 "
        "\u092a\u0939\u0932\u0947 " + JOIN_URL + " \u092a\u0930 \u0938\u093e\u0907\u0928 \u0907\u0928 \u0915\u0930\u0915\u0947 \u0928\u093f\u0903\u0936\u0941\u0932\u094d\u0915 90 \u0926\u093f\u0928 \u0915\u093e \u092a\u0930\u0940\u0915\u094d\u0937\u0923 \u0936\u0941\u0930\u0942 \u0915\u0930\u0947\u0902 \u092f\u093e \u092f\u094b\u091c\u0928\u093e \u091a\u0941\u0928\u0947\u0902, "
        "\u092b\u093f\u0930 \u0926\u0943\u0937\u094d\u091f\u093f \u0910\u092a \u0938\u0947 \u0911\u0928\u0932\u093e\u0907\u0928 \u0939\u094b\u0902\u0964",
        "",
        "Drishti by Ikshana Solutions",
    ]) + "\n"
    return send("You're approved on Drishti", body, to=email, default_from=DEFAULT_TO, reply_to=DEFAULT_TO,
                wait=APPROVAL_WAIT)
