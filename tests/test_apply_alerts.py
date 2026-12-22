"""New-application email to the owner, the full profile on admin cards, and the email diagnostic."""
import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.dirname(__file__))
import alerts  # noqa: E402
import app  # noqa: E402
from apply_flow import apply_invited  # noqa: E402

ADMIN = {"Authorization": "Bearer admin-test-token"}
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 200).decode()


class FakeSMTP:
    sent = []
    fail = False

    def __init__(self, host, port, timeout=None):
        if FakeSMTP.fail:
            raise OSError("smtp down")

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
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    for name in ("ALERT_SMTP_HOST", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD",
                 "ALERT_EMAIL_TO"):
        monkeypatch.delenv(name, raising=False)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    FakeSMTP.fail = False
    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "never-in-logs")
    return FakeSMTP


def apply(client, email="rinku@example.com", name="Rinku S", photo=""):
    return apply_invited(client, {
        "email": email, "password": "correct-horse", "name": name,
        "specialties": ["career", "marriage"], "languages": ["Hindi", "English"], "years": 7,
        "bio": "Vedic astrology for 7 years.", "rate_cents": 150, "photo": photo,
    })


def owner_messages(smtp):
    return [m for m in smtp.sent if str(m["Subject"]).startswith("New Drishti astrologer application")]


def text_of(msg):
    part = msg.get_body(preferencelist=("plain",))
    return part.get_content()


def test_apply_emails_the_owner_with_the_application(client, smtp):
    assert apply(client, photo=PNG).status_code == 200
    msgs = owner_messages(smtp)
    assert len(msgs) == 1
    msg = msgs[0]
    assert msg["To"] == "info@ikshana-solutions.com"
    assert msg["Subject"] == "New Drishti astrologer application: Rinku S"
    body = text_of(msg)
    for needle in ("Rinku S", "rinku@example.com", "Hindi, English", "career, marriage", "Years of experience: 7",
                   "$1.50/min", "Vedic astrology for 7 years.", "https://dristi-six.vercel.app/admin", " ET / ", " IST",
                   "Photo: attached"):
        assert needle in body, needle
    assert "never-in-logs" not in body
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "cid:drishti-photo" in html
    assert any(p.get_content_type() == "image/png" for p in msg.walk())


def test_apply_without_photo_and_with_a_big_photo(client, smtp):
    assert apply(client).status_code == 200
    assert "Photo: none" in text_of(owner_messages(smtp)[0])
    big = "data:image/jpeg;base64," + base64.b64encode(b"1" * (160 * 1024)).decode()
    assert apply(client, "big@example.com", "Big", big).status_code == 200
    msgs = owner_messages(smtp)
    assert "Photo: photo attached in portal" in text_of(msgs[1])
    assert not any(p.get_content_maintype() == "image" for p in msgs[1].walk())


def test_apply_does_not_finish_without_a_verification_email(client, monkeypatch):
    def explode(*_a, **_k):
        raise AssertionError("smtp used")
    monkeypatch.setattr(alerts.smtplib, "SMTP", explode)
    invited = client.post("/api/connect/admin/invites", headers=ADMIN, json={"email": "rinku@example.com", "name": "Rinku S"})
    assert invited.status_code == 200 and invited.json()["email_sent"] is False
    res = client.post("/api/connect/apply", json={
        "email": "rinku@example.com", "password": "correct-horse", "name": "Rinku S",
        "specialties": ["career"], "languages": ["Hindi"], "years": 7, "bio": "Vedic astrology for 7 years.",
        "rate_cents": 150, "invite_code": invited.json()["code"],
    })
    assert res.status_code == 503 and res.json()["detail"] == "verification_unavailable"
    assert client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"] == []


def test_a_failing_owner_email_does_not_break_apply(client, smtp, monkeypatch):
    class FailOwner(FakeSMTP):
        def send_message(self, msg):
            if str(msg["Subject"]).startswith("New Drishti"):
                raise OSError("smtp down")
            FakeSMTP.sent.append(msg)

    monkeypatch.setattr(alerts.smtplib, "SMTP", FailOwner)
    res = apply(client, photo=PNG)
    assert res.status_code == 200 and res.json()["status"] == "pending"
    assert owner_messages(smtp) == []
    listing = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    assert [a["name"] for a in listing] == ["Rinku S"]


def test_a_hanging_owner_email_only_delays_apply_briefly(client, smtp, monkeypatch):
    import time

    class HangOwner(FakeSMTP):
        def send_message(self, msg):
            if str(msg["Subject"]).startswith("New Drishti"):
                time.sleep(1.5)
            else:
                FakeSMTP.sent.append(msg)

    monkeypatch.setattr(alerts.smtplib, "SMTP", HangOwner)
    monkeypatch.setattr(alerts, "APPLICATION_WAIT", 0.2)
    started = time.monotonic()
    assert apply(client).status_code == 200
    assert time.monotonic() - started < 1.2


def test_admin_list_has_the_full_profile_and_pending_first(client):
    first = apply(client, "a@example.com", "Alpha", PNG).json()["id"]
    second = apply(client, "b@example.com", "Beta").json()["id"]
    assert client.post("/api/connect/admin/astrologers/" + first, headers=ADMIN, json={"action": "approve"}).status_code == 200
    assert client.get("/api/connect/admin/astrologers").status_code == 401
    data = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()
    rows = data["astrologers"]
    assert [r["name"] for r in rows] == ["Beta", "Alpha"]
    beta = rows[0]
    assert beta["bio"] == "Vedic astrology for 7 years."
    assert beta["specialties"] == ["career", "marriage"] and beta["years"] == 7
    assert beta["created"] and beta["plan_label"] == "No plan yet"
    assert beta["hours_label"] == "" and beta["rating_summary"] == ""
    assert beta["email"] == "b@example.com"
    assert rows[1]["photo"].startswith("data:image/png;base64,")
    assert second


def test_plan_words():
    import connect_store as store
    assert store._plan_words("none", "", None, None) == "No plan yet"
    assert store._plan_words("trialing", "", "2027-03-10T00:00:00+00:00", None) == "Free trial until 2027-03-10"
    assert store._plan_words("active", "month", None, None) == "Monthly, active"
    assert store._plan_words("active", "year", None, None) == "Yearly, active"
    assert store._plan_words("past_due", "month", None, None) == "Monthly, payment failed"
    assert store._plan_words("canceled", "year", None, None) == "Yearly, ended"


def test_email_diagnostic_needs_host_user_and_password(client, monkeypatch):
    assert client.get("/api/connect/admin/astrologers").status_code == 401
    assert client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["email_alerts_configured"] is False
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.example.com")
    assert client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["email_alerts_configured"] is False
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "secret-value")
    data = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()
    assert data["email_alerts_configured"] is True
    assert "secret-value" not in str(data) and "smtp.example.com" not in str(data)


def test_admin_page_markup_and_version():
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    js = open(os.path.join(root, "connect.js"), encoding="utf-8").read()
    for needle in ("adminEmail", "Email alerts: configured", "Email alerts: not configured", "admin-photo", "adminPhotoOpen",
                   "plan_label", "rating_summary", "Usual hours", "Applied"):
        assert needle in js, needle
    assert ".admin-lightbox" in open(os.path.join(root, "index.html"), encoding="utf-8").read()
