"""Finish an invited application in tests that are not about invites themselves.

The open form is closed. These helpers create an invite, pin the 6-digit email
code, and submit it, so the rest of the suite can still sign an astrologer up.
"""
import os
from contextlib import contextmanager

VERIFY_CODE = "246810"


class _SinkSMTP:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, *args, **kwargs):
        pass

    def send_message(self, msg):
        pass


@contextmanager
def _known_code():
    import alerts
    import connect_store as store
    old = store.issue_verification_code
    store.issue_verification_code = lambda: VERIFY_CODE
    installed = False
    old_smtp = None
    saved = {}
    keys = ("ALERT_SMTP_HOST", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD")
    if not alerts.configured():
        installed = True
        for key in keys:
            saved[key] = os.environ.get(key)
        os.environ["ALERT_SMTP_HOST"] = "smtp.test"
        os.environ["ALERT_SMTP_USER"] = "sender@test"
        os.environ["ALERT_SMTP_PASSWORD"] = "test-password"
        old_smtp = alerts.smtplib.SMTP
        alerts.smtplib.SMTP = _SinkSMTP
    try:
        yield
    finally:
        store.issue_verification_code = old
        if installed:
            alerts.smtplib.SMTP = old_smtp
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def apply_invited(client, payload, headers=None, admin_token="admin-test-token"):
    """Return the response that creates the astrologer account."""
    admin = {"Authorization": "Bearer " + admin_token}
    created = client.post("/api/connect/admin/invites", headers=admin, json={
        "email": payload["email"], "name": payload.get("name") or "",
    })
    if created.status_code != 200:
        return created
    body = dict(payload)
    body["invite_code"] = created.json()["code"]
    kwargs = {"headers": headers} if headers else {}
    with _known_code():
        started = client.post("/api/connect/apply", json=body, **kwargs)
        if started.status_code != 200 or not (started.json() or {}).get("verification_required"):
            return started
        body["verification_code"] = VERIFY_CODE
        return client.post("/api/connect/apply", json=body, **kwargs)
