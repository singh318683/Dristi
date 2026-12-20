"""Owner alerts by email. Never blocks or fails the request that triggered it.

Uses ALERT_SMTP_HOST / ALERT_SMTP_PORT / ALERT_SMTP_USER / ALERT_SMTP_PASSWORD /
ALERT_SMTP_FROM. Each falls back to the SMTP_* variable of the same name that the
sign-in link already uses. Nothing is sent when no host is set.
ALERT_EMAIL_TO picks the inbox (default: the support address below).
"""
from __future__ import annotations

import logging
import os
import re
import smtplib
import ssl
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


def _password() -> str:
    """SMTP password with surrounding spaces/newlines removed.

    A pasted Vercel value can carry a trailing newline. Gmail app passwords are shown
    as four groups of four letters; the spaces between groups are dropped, any other
    password is kept as typed (after the outer strip).
    """
    raw = os.environ.get("ALERT_SMTP_PASSWORD") or os.environ.get("SMTP_PASSWORD") or ""
    password = raw.strip()
    compact = "".join(password.split())
    if "gmail" in _env("SMTP_HOST").lower() and len(compact) == 16 and compact.isalpha() and compact != password:
        return compact
    return password


def _port() -> int:
    raw = _env("SMTP_PORT") or "587"
    try:
        return int(raw)
    except ValueError:
        raise ValueError("SMTP port is not a number") from None


def _safe_text(err: BaseException, password: str) -> str:
    text = " ".join(str(err).split())[:300]
    if password:
        text = text.replace(password, "[redacted]")
        compact = "".join(password.split())
        if compact and compact != password:
            text = text.replace(compact, "[redacted]")
    return text


def _ehlo(smtp) -> None:
    # Python's smtplib already sends EHLO before STARTTLS and before login; this keeps
    # the order explicit. Test doubles without ehlo() are left alone.
    fn = getattr(smtp, "ehlo", None)
    if callable(fn):
        fn()


class _StageError(Exception):
    def __init__(self, stage: str, err: BaseException):
        super().__init__(stage)
        self.stage = stage
        self.err = err


def _session(msg: EmailMessage, host: str, port: int, user: str, password: str, implicit_tls: bool) -> None:
    """One SMTP conversation. Raises _StageError naming the step that failed."""
    stage = "connect"
    smtp = None
    try:
        context = ssl.create_default_context()
        if implicit_tls:
            smtp = smtplib.SMTP_SSL(host, port, timeout=SEND_TIMEOUT, context=context)
        else:
            smtp = smtplib.SMTP(host, port, timeout=SEND_TIMEOUT)
        stage = "ehlo"
        _ehlo(smtp)
        if not implicit_tls and port != 25:
            stage = "starttls"
            try:
                smtp.starttls(context=context)
            except TypeError:
                smtp.starttls()  # a test double with the old signature
            stage = "ehlo"
            _ehlo(smtp)
        if user:
            stage = "login"
            smtp.login(user, password)
        stage = "send_message"
        smtp.send_message(msg)
    except Exception as err:  # noqa: BLE001 - re-raised with the stage
        raise _StageError(stage, err) from err
    finally:
        if smtp is not None:
            try:
                smtp.close()
            except Exception:  # noqa: BLE001
                pass


_CONNECTION_ERRORS = (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError)


def _send_message(msg: EmailMessage, host: str, port: int, user: str, password: str) -> None:
    """Deliver msg. Port 465 uses implicit TLS (SMTP_SSL). If port 587 drops the
    connection, retry once over implicit TLS on port 465 of the same host.

    Failures are logged with the step, host, port, exception class and message.
    The password is never logged.
    """
    try:
        _session(msg, host, port, user, password, implicit_tls=(port == 465))
        return
    except _StageError as first:
        err = first.err
        log.warning("alert email failed at %s via %s:%s: %s: %s",
                    first.stage, host, port, type(err).__name__, _safe_text(err, password))
        retry = port == 587 and first.stage in ("connect", "ehlo", "starttls") and isinstance(err, _CONNECTION_ERRORS)
        if not retry:
            raise err
    log.warning("alert email retrying via %s:465 with implicit TLS", host)
    try:
        _session(msg, host, 465, user, password, implicit_tls=True)
    except _StageError as second:
        err2 = second.err
        log.warning("alert email retry failed at %s via %s:465: %s: %s",
                    second.stage, host, type(err2).__name__, _safe_text(err2, password))
        raise err2


def _deliver(subject: str, body: str, to: str = "", default_from: str = "", reply_to: str = "") -> None:
    host = _env("SMTP_HOST")
    port = _port()
    user = _env("SMTP_USER")
    password = _password()
    sender = _env("SMTP_FROM") or default_from or user or "noreply@localhost"
    msg = EmailMessage()
    msg["Subject"] = _line(subject)
    msg["From"] = sender
    msg["To"] = to or recipient()
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    _send_message(msg, host, port, user, password)


def send(subject: str, body: str, to: str = "", default_from: str = "", reply_to: str = "",
         wait: float | None = None) -> bool:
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
    worker.join(WAIT_LIMIT if wait is None else wait)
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
VERIFY_WAIT = 10   # seconds a verification code waits for the mail at most (may include a 465 retry)

# Canonical public site. dristi-six.vercel.app keeps working; invite links and the
# invite-only notice use this origin unless DRISHTI_PUBLIC_URL overrides it.
# The value is an origin only (no path). A trailing /join is stripped.
DEFAULT_PUBLIC_URL = "https://drishti.ikshana-solutions.com"
_ORIGIN = re.compile(r"^https?://[A-Za-z0-9._:-]+$")


def public_base() -> str:
    """Origin used in invite links and the invite-only notice. Never a path."""
    raw = (os.environ.get("DRISHTI_PUBLIC_URL") or "").strip().rstrip("/")
    if raw.endswith("/join"):
        raw = raw[: -len("/join")].rstrip("/")
    if not raw:
        return DEFAULT_PUBLIC_URL
    if "://" not in raw:
        raw = "https://" + raw
    if not _ORIGIN.match(raw):
        return DEFAULT_PUBLIC_URL
    return raw


def join_page_url(code: str = "") -> str:
    url = public_base() + "/join"
    if code:
        url += "?code=" + code
    return url


def invite_letter(name: str, email: str, code: str, days: int = 14) -> tuple[str, str]:
    """Subject and plain-text body of the invite the admin page also shows."""
    who = _line(name) or "there"
    link = join_page_url(code)
    page = join_page_url()
    subject = "Your Drishti astrologer invite"
    body = "\n".join([
        "Hi " + who + ",",
        "",
        "You're invited to apply as a live astrologer on Drishti.",
        "",
        "Your invite code is " + code + ".",
        "It works only for " + _line(email) + ", and it lasts " + str(int(days)) + " days.",
        "You can open the page as often as you like before you apply.",
        "",
        "Enter your email address and this code at:",
        link,
        "",
        "If you would rather not tap a link, open this page and type the code yourself:",
        page,
        "",
        "A forwarded copy of this email will not work for anyone else. The code is locked to the email address above.",
        "",
        "Drishti by Ikshana Solutions",
    ]) + "\n"
    return subject, body


def send_invite(email: str, name: str, code: str, days: int = 14) -> bool:
    """Mail the invite. Returns False when mail is not configured or the send fails. Never raises."""
    email = _line(email)
    if not configured() or "@" not in email:
        return False
    subject, body = invite_letter(name, email, code, days)
    return send(subject, body, to=email, default_from=DEFAULT_TO, reply_to=DEFAULT_TO, wait=APPROVAL_WAIT)


def verification_letter(name: str, code: str) -> tuple[str, str]:
    who = _line(name) or "there"
    subject = "Your Drishti verification code"
    body = "\n".join([
        "Hi " + who + ",",
        "",
        "Your Drishti verification code is " + code + ".",
        "",
        "Enter this code on the application page to finish signing up. It expires in 15 minutes.",
        "If you did not ask for it, you can ignore this email.",
        "",
        "Drishti by Ikshana Solutions",
    ]) + "\n"
    return subject, body


def send_verification(email: str, name: str, code: str) -> bool:
    """Mail the 6-digit code. The code is never logged. Returns False when it was not sent."""
    email = _line(email)
    if not configured() or "@" not in email or not code:
        return False
    subject, body = verification_letter(name, code)
    return send(subject, body, to=email, default_from=DEFAULT_TO, reply_to=DEFAULT_TO, wait=VERIFY_WAIT)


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


ADMIN_URL = "https://dristi-six.vercel.app/admin"
APPLICATION_WAIT = 4     # seconds an application waits for the mail at most
PHOTO_INLINE_MAX = 150 * 1024  # bytes; a bigger photo is only mentioned
_PHOTO_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def smtp_ready() -> bool:
    """True when host, user and password are all set (ALERT_SMTP_* or SMTP_*). Values are never returned."""
    password = _password()
    return bool(_env("SMTP_HOST") and _env("SMTP_USER") and password.strip())


def _zone_time(created: str, zone_name: str, label: str) -> str:
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    text = str(created or "").strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
    except ValueError:
        return text or "(unknown)"
    local = moment.astimezone(ZoneInfo(zone_name))
    hour = local.strftime("%I").lstrip("0")
    return local.strftime("%a %d %b %Y, ") + hour + local.strftime(":%M %p ") + label


def applied_times(created: str) -> tuple[str, str]:
    return _zone_time(created, "America/New_York", "ET"), _zone_time(created, "Asia/Kolkata", "IST")


def decode_photo(photo: str):
    """(subtype, bytes) for a data:image/... photo, or None."""
    import base64
    text = str(photo or "").strip()
    if not text.startswith("data:image/") or "," not in text:
        return None
    header, encoded = text.split(",", 1)
    mime = header[5:].split(";", 1)[0].lower()
    if mime not in _PHOTO_TYPES or ";base64" not in header:
        return None
    try:
        raw = base64.b64decode(encoded, validate=False)
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    return mime.split("/", 1)[1], raw


def _deliver_with_photo(subject: str, body: str, to: str, photo_bytes: bytes, subtype: str) -> None:
    """Plain-text body plus an HTML copy that shows the photo inline (cid)."""
    import html as html_lib
    host = _env("SMTP_HOST")
    port = _port()
    user = _env("SMTP_USER")
    password = _password()
    sender = _env("SMTP_FROM") or user or "noreply@localhost"
    msg = EmailMessage()
    msg["Subject"] = _line(subject)
    msg["From"] = sender
    msg["To"] = to or recipient()
    msg.set_content(body)
    q = chr(34)
    html_body = ("<div style=" + q + "font-family:Arial,sans-serif;white-space:pre-wrap" + q + ">" + html_lib.escape(body)
                 + "</div><p><img src=" + q + "cid:drishti-photo" + q + " alt=" + q + "Photo" + q
                 + " style=" + q + "max-width:240px;border-radius:12px" + q + "></p>")
    msg.add_alternative(html_body, subtype="html")
    msg.get_payload()[1].add_related(photo_bytes, "image", subtype, cid="<drishti-photo>")
    _send_message(msg, host, port, user, password)


def send_with_photo(subject: str, body: str, photo: str = "", wait: float | None = None) -> bool:
    """Like send(), but attaches a small photo. Any error is swallowed; returns after at most "wait" seconds."""
    if not configured():
        return False
    decoded = decode_photo(photo) if photo else None
    if not decoded or len(decoded[1]) > PHOTO_INLINE_MAX:
        return send(subject, body, wait=APPLICATION_WAIT if wait is None else wait)
    result = {"ok": False}

    def work() -> None:
        try:
            _deliver_with_photo(subject, body, "", decoded[1], decoded[0])
            result["ok"] = True
        except Exception as err:  # noqa: BLE001
            log.warning("application email failed: %s", type(err).__name__)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(APPLICATION_WAIT if wait is None else wait)
    return result["ok"]


def _join(values) -> str:
    if isinstance(values, str):
        try:
            import json
            values = json.loads(values or "[]")
        except ValueError:
            return _line(values)
    return ", ".join(_line(v) for v in (values or []) if str(v or "").strip())


def application_email(details: dict) -> bool:
    """Tell the owner about a new astrologer application. Never raises. Does nothing without SMTP."""
    try:
        if not configured():
            return False
        et, ist = applied_times(details.get("created", ""))
        photo = details.get("photo") or ""
        decoded = decode_photo(photo) if photo else None
        if not photo:
            photo_line = "Photo: none"
        elif decoded and len(decoded[1]) <= PHOTO_INLINE_MAX:
            photo_line = "Photo: attached"
        else:
            photo_line = "Photo: photo attached in portal"
        hours = (details.get("hours_label") or "").strip() or "Not set"
        rate = details.get("rate_label") or ""
        lines = [
            "A new astrologer applied on Drishti.",
            "",
            "Name: " + (_line(details.get("name")) or "(none)"),
            "Email: " + (_line(details.get("email")) or "(none)"),
            "Languages: " + (_join(details.get("languages")) or "(none)"),
            "Specialties: " + (_join(details.get("specialties")) or "(none)"),
            "Years of experience: " + str(details.get("years", "")),
            "Rate: " + (_line(rate) or "(none)"),
            "Usual hours: " + _line(hours),
            photo_line,
            "Applied: " + et + " / " + ist,
            "",
            "Bio:",
            str(details.get("bio") or "").strip()[:1000] or "(none)",
            "",
            "Review and approve it on the admin page: " + ADMIN_URL,
        ]
        name = _line(details.get("name")) or "astrologer"
        return send_with_photo("New Drishti astrologer application: " + name, "\n".join(lines) + "\n", photo)
    except Exception as err:  # noqa: BLE001 - the email must never fail an application
        log.warning("application email skipped: %s", type(err).__name__)
        return False
