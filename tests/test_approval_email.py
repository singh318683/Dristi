"""The approval email: sent on approve or reinstate, never required, never fatal."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.dirname(__file__))
import app  # noqa: E402
import alerts  # noqa: E402
from apply_flow import apply_invited  # noqa: E402

ADMIN = {"Authorization": "Bearer admin-test-token"}
SMTP_VARS = ("ALERT_SMTP_HOST", "ALERT_SMTP_PORT", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "ALERT_SMTP_FROM",
             "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "ALERT_EMAIL_TO")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    for name in SMTP_VARS:
        monkeypatch.delenv(name, raising=False)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


class FakeSMTP:
    sent = []
    fail = False

    def __init__(self, host, port, timeout=None):
        if FakeSMTP.fail:
            raise OSError("smtp down")
        self.host, self.port, self.timeout = host, port, timeout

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
    FakeSMTP.fail = False
    monkeypatch.setattr(alerts.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "never-in-logs")
    return FakeSMTP


def approvals(smtp):
    """Mails sent to an astrologer about approval (a new application also mails the owner)."""
    return [m for m in smtp.sent if m["Subject"] == "You're approved on Drishti"]


def apply(client, email="meera@example.com", name="Meera Sharma"):
    res = apply_invited(client, {
        "email": email, "password": "correct-horse", "name": name,
        "specialties": ["career"], "languages": ["Hindi"], "years": 5, "bio": "Timing.", "rate_cents": 100,
    })
    assert res.status_code == 200, res.text
    return res.json()["id"]


def decide(client, astro_id, action):
    return client.post("/api/connect/admin/astrologers/" + astro_id, headers=ADMIN, json={"action": action})


def test_approval_sends_one_email_to_the_astrologer(client, smtp):
    astro_id = apply(client)
    res = decide(client, astro_id, "approve")
    assert res.status_code == 200 and res.json()["status"] == "approved"
    assert len(approvals(smtp)) == 1
    msg = approvals(smtp)[0]
    assert msg["To"] == "meera@example.com"
    assert msg["From"] == "sender@example.com" or msg["From"] == "info@ikshana-solutions.com"
    assert msg["Reply-To"] == "info@ikshana-solutions.com"
    body = msg.get_content()
    assert "Meera Sharma" in body and "approved" in body
    assert "https://dristi-six.vercel.app/join" in body
    assert "90-day trial" in body and "Astrologer > Sign in" in body
    assert "\u0926\u0943\u0937\u094d\u091f\u093f" in body
    assert body.rstrip().endswith("Drishti by Ikshana Solutions")
    assert "never-in-logs" not in body


def test_from_defaults_to_the_support_address_and_follows_alert_smtp_from(client, smtp, monkeypatch):
    astro_id = apply(client)
    monkeypatch.delenv("ALERT_SMTP_USER")
    decide(client, astro_id, "approve")
    assert approvals(smtp)[0]["From"] == "info@ikshana-solutions.com"
    other = apply(client, "second@example.com", "Second")
    monkeypatch.setenv("ALERT_SMTP_FROM", "team@ikshana-solutions.com")
    decide(client, other, "approve")
    assert approvals(smtp)[1]["From"] == "team@ikshana-solutions.com"


def test_reinstating_a_suspended_astrologer_sends_the_email_again(client, smtp):
    astro_id = apply(client)
    decide(client, astro_id, "approve")
    decide(client, astro_id, "suspend")
    assert len(approvals(smtp)) == 1
    decide(client, astro_id, "approve")
    assert len(approvals(smtp)) == 2
    # Approving someone who is already approved does not send a duplicate.
    decide(client, astro_id, "approve")
    assert len(approvals(smtp)) == 2
    # Suspend and remove send nothing.
    decide(client, astro_id, "remove")
    assert len(approvals(smtp)) == 2


def test_nothing_is_sent_when_smtp_is_not_set(client, monkeypatch):
    def explode(*_args, **_kwargs):
        raise AssertionError("smtp used")

    monkeypatch.setattr(alerts.smtplib, "SMTP", explode)
    astro_id = apply(client)
    res = decide(client, astro_id, "approve")
    assert res.status_code == 200 and res.json()["status"] == "approved"
    assert alerts.approval_email("a@example.com", "A") is False


def test_a_failing_smtp_does_not_break_the_approval(client, smtp):
    astro_id = apply(client)
    smtp.sent.clear()
    smtp.fail = True
    res = decide(client, astro_id, "approve")
    assert res.status_code == 200 and res.json()["status"] == "approved"
    assert smtp.sent == []
    assert client.post("/api/connect/astro/login", json={"email": "meera@example.com", "password": "correct-horse"}).json()["status"] == "approved"


def test_a_hanging_smtp_only_delays_the_approval_briefly(client, smtp, monkeypatch):
    import time

    class Hang(FakeSMTP):
        def __init__(self, host, port, timeout=None):
            time.sleep(1.5)
            raise OSError("slow")

    astro_id = apply(client)
    monkeypatch.setattr(alerts.smtplib, "SMTP", Hang)
    monkeypatch.setattr(alerts, "APPROVAL_WAIT", 0.2)
    started = time.monotonic()
    res = decide(client, astro_id, "approve")
    assert res.status_code == 200 and time.monotonic() - started < 1.2


def test_the_owner_report_alert_still_goes_to_the_owner_inbox(client, smtp):
    assert alerts.send("Subject", "Body") is True
    assert smtp.sent[0]["To"] == "info@ikshana-solutions.com"
