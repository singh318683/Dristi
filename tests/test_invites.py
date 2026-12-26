"""Astrologer sign-up is invite-only, and each invite is locked to one email."""
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.dirname(__file__))
import alerts  # noqa: E402
import app  # noqa: E402
import connect_store as store  # noqa: E402
from apply_flow import VERIFY_CODE, _known_code  # noqa: E402

ADMIN = {"Authorization": "Bearer admin-test-token"}
EMAIL = "meera@example.com"
OTHER = "other@example.com"
ANDROID = {"X-Drishti-Shell": "android"}
IOS = {"X-Drishti-Shell": "ios"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.delenv("DRISHTI_PUBLIC_URL", raising=False)
    for name in ("ALERT_SMTP_HOST", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "never-in-logs")
    return FakeSMTP


def application(email=EMAIL, **extra):
    body = {
        "email": email, "password": "correct-horse", "name": "Meera Sharma",
        "specialties": ["career"], "languages": ["Hindi"], "years": 8, "bio": "Timing.", "rate_cents": 150,
    }
    body.update(extra)
    return body


def create(client, email=EMAIL, name="Meera"):
    res = client.post("/api/connect/admin/invites", headers=ADMIN, json={"email": email, "name": name})
    assert res.status_code == 200, res.text
    return res.json()


def text_of(msg):
    return msg.get_body(preferencelist=("plain",)).get_content()


def test_admin_creates_a_short_code_a_link_and_the_email(client, smtp):
    assert client.post("/api/connect/admin/invites", json={"email": EMAIL}).status_code == 401
    got = create(client, name="Meera Sharma")
    assert re.fullmatch(r"DRS-\d{4}", got["code"])
    assert got["link"] == "https://drishti.ikshana-solutions.com/join?code=" + got["code"]
    assert got["status"] == "sent" and got["email"] == EMAIL and got["email_sent"] is True
    assert got["email_subject"] == "Your Drishti astrologer invite"
    assert got["email_text"] == alerts.invite_letter("Meera Sharma", EMAIL, got["code"], 14)[1]
    assert len(smtp.sent) == 1
    msg = smtp.sent[0]
    assert msg["To"] == EMAIL
    assert msg["Subject"] == "Your Drishti astrologer invite"
    body = text_of(msg)
    assert body == got["email_text"]
    for needle in (got["code"], got["link"], "https://drishti.ikshana-solutions.com/join", EMAIL, "14 days",
                   "forwarded", "You do not have to" if False else "type the code yourself"):
        assert needle in body, needle
    assert "never-in-logs" not in body
    assert VERIFY_CODE not in body
    listed = client.get("/api/connect/admin/invites", headers=ADMIN).json()["invites"]
    assert listed[0]["code"] == got["code"] and listed[0]["status"] == "sent"
    assert "verify_hash" not in str(listed)


def test_code_only_skips_the_email_and_sending_still_works(client, smtp):
    quiet = client.post("/api/connect/admin/invites", headers=ADMIN, json={
        "email": "quiet@example.com", "name": "Quiet", "send_email": False,
    })
    assert quiet.status_code == 200, quiet.text
    held = quiet.json()
    assert held["email_sent"] is False
    assert re.fullmatch(r"DRS-\d{4}", held["code"])
    assert held["link"] == "https://drishti.ikshana-solutions.com/join?code=" + held["code"]
    assert held["code"] in held["email_text"] and "quiet@example.com" in held["email_text"]
    assert smtp.sent == []
    opened = client.post("/api/connect/invite/check", json={"email": "quiet@example.com", "code": held["code"]})
    assert opened.status_code == 200 and opened.json()["ok"] is True

    sent = client.post("/api/connect/admin/invites", headers=ADMIN, json={
        "email": "loud@example.com", "name": "Loud", "send_email": True,
    })
    assert sent.status_code == 200 and sent.json()["email_sent"] is True
    assert len(smtp.sent) == 1
    assert smtp.sent[0]["To"] == "loud@example.com"
    assert sent.json()["code"] in text_of(smtp.sent[0])

    js = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    assert 'id="invCodeOnly" checked' in js
    assert "Create code only — don't email it" in js
    assert "send_email: !codeOnly" in js


def test_the_code_unlocks_the_form_without_a_link(client):
    got = create(client)
    typed = " " + got["code"].lower().replace("-", " ") + " "
    res = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": typed})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True and body["email"] == EMAIL and body["code"] == got["code"]
    again = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]})
    assert again.status_code == 200
    listed = client.get("/api/connect/admin/invites", headers=ADMIN).json()["invites"]
    assert listed[0]["status"] == "opened"
    page = client.get("/join").text
    assert 'id="gateCode"' in page and "You do not have to open the link." in page
    assert 'id="inviteGate"' in open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()


def test_a_forwarded_invite_or_the_wrong_email_is_rejected(client, smtp):
    got = create(client)
    smtp.sent.clear()
    mismatch = client.post("/api/connect/invite/check", json={"email": OTHER, "code": got["code"]})
    assert mismatch.status_code == 400 and mismatch.json()["detail"] == "invite_mismatch"
    applied = client.post("/api/connect/apply", json=application(OTHER, invite_code=got["code"]))
    assert applied.status_code == 400 and applied.json()["detail"] == "invite_mismatch"
    assert smtp.sent == []
    wrong_code = "DRS-0000" if got["code"] != "DRS-0000" else "DRS-0001"
    unknown = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": wrong_code})
    assert unknown.status_code == 400 and unknown.json()["detail"] == "invite_invalid"
    # The real owner can still open it after those rejections.
    assert client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]}).status_code == 200


def test_invite_expires_after_14_days(client, monkeypatch):
    start = datetime(2026, 3, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: start)
    got = create(client)
    assert datetime.fromisoformat(got["expires"]) - start == timedelta(days=14)
    monkeypatch.setattr(store, "now", lambda: start + timedelta(days=13, hours=23))
    assert client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]}).status_code == 200
    monkeypatch.setattr(store, "now", lambda: start + timedelta(days=14, seconds=1))
    expired = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]})
    assert expired.status_code == 400 and expired.json()["detail"] == "invite_expired"
    refused = client.post("/api/connect/apply", json=application(invite_code=got["code"]))
    assert refused.status_code == 400 and refused.json()["detail"] == "invite_expired"
    listed = client.get("/api/connect/admin/invites", headers=ADMIN).json()["invites"]
    assert listed[0]["status"] == "expired"


def test_an_invite_stops_working_after_the_application(client):
    got = create(client)
    with _known_code():
        started = client.post("/api/connect/apply", json=application(invite_code=got["code"]))
        assert started.status_code == 200 and started.json()["verification_required"] is True
        assert VERIFY_CODE not in started.text
        wrong = client.post("/api/connect/apply", json=application(invite_code=got["code"], verification_code="000000"))
        assert wrong.status_code == 400 and wrong.json()["detail"] == "bad_verification"
        assert client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"] == []
        done = client.post("/api/connect/apply", json=application(invite_code=got["code"], verification_code=VERIFY_CODE))
    assert done.status_code == 200 and done.json()["status"] == "pending"
    used = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]})
    assert used.status_code == 409 and used.json()["detail"] == "invite_used"
    again = client.post("/api/connect/apply", json=application(invite_code=got["code"], verification_code=VERIFY_CODE))
    assert again.status_code == 409 and again.json()["detail"] == "invite_used"
    login = client.post("/api/connect/astro/login", json={"email": EMAIL, "password": "correct-horse"})
    assert login.status_code == 200 and login.json()["status"] == "pending"
    listed = client.get("/api/connect/admin/invites", headers=ADMIN).json()["invites"]
    assert listed[0]["status"] == "applied"


def test_the_open_form_is_closed_and_names_the_public_page(client, monkeypatch):
    closed = client.post("/api/connect/apply", json=application())
    assert closed.status_code == 403 and closed.json()["detail"] == "invite_required"
    for path in ("/join", "/join.html"):
        page = client.get(path).text
        assert "Drishti is invite only for astrologers right now. Contact info@ikshana.com." in page, path
        assert 'href="/terms.html"' in page and 'href="/privacy.html"' in page
        assert "mailto:info@ikshana.com" in page
        assert "https://drishti.ikshana-solutions.com/join" in page
        assert 'id="formView" hidden' in page and 'id="gateForm"' in page
        assert 'id="joinForm"' in page
    monkeypatch.setenv("DRISHTI_PUBLIC_URL", "https://staging.example/join")
    page = client.get("/join").text
    assert "https://staging.example/join" in page
    assert "https://drishti.ikshana-solutions.com" not in page
    cfg = client.get("/api/connect/invite/config").json()
    assert cfg["join_url"] == "https://staging.example/join"
    got = create(client)
    assert got["link"] == "https://staging.example/join?code=" + got["code"]
    assert "https://staging.example/join" in got["email_text"]


def test_revoked_and_replaced_invites_are_refused(client):
    first = create(client)
    revoked = client.post("/api/connect/admin/invites/" + first["id"] + "/revoke", headers=ADMIN)
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    refused = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": first["code"]})
    assert refused.status_code == 400 and refused.json()["detail"] == "invite_revoked"
    # A new invite for the same email replaces the previous live one.
    second = create(client)
    assert second["code"] != first["code"]
    assert client.post("/api/connect/invite/check", json={"email": EMAIL, "code": second["code"]}).status_code == 200


def test_code_entry_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(store, "UNLOCK_FAIL_LIMIT", 3)
    got = create(client)
    for _ in range(3):
        res = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": "nope"})
        assert res.status_code == 400 and res.json()["detail"] == "invite_invalid"
    blocked = client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]})
    assert blocked.status_code == 429 and blocked.json()["detail"] == "too_many_attempts"
    # A different email is not stuck behind the first one's typos.
    other = create(client, "second@example.com", "Second")
    assert client.post("/api/connect/invite/check", json={"email": "second@example.com", "code": other["code"]}).status_code == 200


def test_verification_goes_only_to_the_invited_inbox(client, smtp):
    got = create(client)
    smtp.sent.clear()
    original = store.issue_verification_code
    store.issue_verification_code = lambda: VERIFY_CODE
    try:
        started = client.post("/api/connect/apply", json=application(invite_code=got["code"]))
        assert started.json()["verification_required"] is True and started.json()["already_sent"] is False
        assert VERIFY_CODE not in started.text
        again = client.post("/api/connect/apply", json=application(invite_code=got["code"]))
        assert again.json()["already_sent"] is True
    finally:
        store.issue_verification_code = original
    codes = [m for m in smtp.sent if m["Subject"] == "Your Drishti verification code"]
    assert len(codes) == 1
    assert codes[0]["To"] == EMAIL
    assert VERIFY_CODE in text_of(codes[0])
    assert "never-in-logs" not in text_of(codes[0])


def test_android_app_stays_sign_in_only_and_the_browser_can_still_apply(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    got = create(client)
    refused = client.post("/api/connect/apply", headers=ANDROID, json=application(invite_code=got["code"]))
    assert refused.status_code == 403 and refused.json()["detail"] == "signup_not_in_app"
    assert client.post("/api/connect/invite/check", json={"email": EMAIL, "code": got["code"]}).status_code == 200
    assert client.get("/api/connect/invite/config").status_code == 200
    assert client.post("/api/connect/apply", headers=IOS, json=application("ios@example.com", invite_code=got["code"])).status_code == 404


def test_admin_page_has_the_invite_box():
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    js = open(os.path.join(root, "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(root, "index.html"), encoding="utf-8").read()
    admin = js.split("async function renderAdmin()", 1)[1].split("function rememberAstro", 1)[0]
    for needle in ("Invite astrologer", "ज्योतिषी को आमंत्रित करें", "/api/connect/admin/invites", "data-revoke", "invite_mismatch"):
        assert needle in js, needle
    assert "/api/connect/admin/invites" in admin
    assert "invite-code" in html and "invite-text" in html
