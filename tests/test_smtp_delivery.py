"""SMTP delivery for alert and verification emails (server/alerts.py)."""
import logging
import smtplib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

import alerts  # noqa: E402

SMTP_VARS = ("ALERT_SMTP_HOST", "ALERT_SMTP_PORT", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "ALERT_SMTP_FROM",
             "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "ALERT_EMAIL_TO")


class Recorder:
    def __init__(self):
        self.connections = []   # (kind, host, port, timeout)
        self.calls = []         # (kind, step, detail)
        self.sent = []
        self.fail = {}          # kind -> (step, exception)

    def make(self, kind):
        rec = self

        class Fake:
            def __init__(self, host, port, timeout=None, context=None):
                rec.connections.append((kind, host, port, timeout))
                self.kind = kind
                step, err = rec.fail.get(kind, (None, None))
                if step == "connect":
                    raise err

            def _maybe(self, step):
                s, err = rec.fail.get(self.kind, (None, None))
                if s == step:
                    raise err

            def ehlo(self):
                rec.calls.append((self.kind, "ehlo", None))
                self._maybe("ehlo")

            def starttls(self, context=None):
                rec.calls.append((self.kind, "starttls", context is not None))
                self._maybe("starttls")

            def login(self, user, password):
                rec.calls.append((self.kind, "login", (user, password)))
                self._maybe("login")

            def send_message(self, msg):
                self._maybe("send_message")
                rec.sent.append(msg)

            def close(self):
                pass

        return Fake


@pytest.fixture
def smtp(monkeypatch):
    for name in SMTP_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("ALERT_SMTP_PORT", "587")
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "abcdefghijklmnop")
    rec = Recorder()
    monkeypatch.setattr(alerts.smtplib, "SMTP", rec.make("SMTP"))
    monkeypatch.setattr(alerts.smtplib, "SMTP_SSL", rec.make("SMTP_SSL"))
    return rec


def test_587_uses_starttls_with_a_verified_context_and_ehlo(smtp):
    assert alerts.send_verification("rinku@example.com", "Rinku", "123456") is True
    assert smtp.connections == [("SMTP", "smtp.gmail.com", 587, alerts.SEND_TIMEOUT)]
    steps = [c[1] for c in smtp.calls]
    assert steps == ["ehlo", "starttls", "ehlo", "login"]
    assert ("SMTP", "starttls", True) in smtp.calls
    assert smtp.sent[0]["To"] == "rinku@example.com"


def test_env_values_with_spaces_and_newlines_are_cleaned(smtp, monkeypatch):
    monkeypatch.setenv("ALERT_SMTP_HOST", " smtp.gmail.com\n")
    monkeypatch.setenv("ALERT_SMTP_PORT", "587\n")
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com\r\n")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "abcd efgh ijkl mnop\n")
    monkeypatch.setenv("ALERT_SMTP_FROM", " info@ikshana-solutions.com \n")
    assert alerts.send("s", "b") is True
    assert smtp.connections == [("SMTP", "smtp.gmail.com", 587, alerts.SEND_TIMEOUT)]
    assert ("SMTP", "login", ("sender@example.com", "abcdefghijklmnop")) in smtp.calls
    assert smtp.sent[0]["From"] == "info@ikshana-solutions.com"


def test_non_gmail_password_keeps_inner_spaces(smtp, monkeypatch):
    monkeypatch.setenv("ALERT_SMTP_HOST", "mail.example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", " two words pass \n")
    assert alerts.send("s", "b") is True
    assert ("SMTP", "login", ("sender@example.com", "two words pass")) in smtp.calls


def test_port_465_uses_implicit_tls(smtp, monkeypatch):
    monkeypatch.setenv("ALERT_SMTP_PORT", "465")
    assert alerts.send("s", "b") is True
    assert smtp.connections == [("SMTP_SSL", "smtp.gmail.com", 465, alerts.SEND_TIMEOUT)]
    assert "starttls" not in [c[1] for c in smtp.calls]
    assert len(smtp.sent) == 1


def test_disconnect_on_587_retries_once_on_465(smtp, caplog):
    smtp.fail["SMTP"] = ("starttls", smtplib.SMTPServerDisconnected("Connection unexpectedly closed"))
    with caplog.at_level(logging.WARNING, logger="drishti.alerts"):
        assert alerts.send_verification("rinku@example.com", "Rinku", "123456") is True
    assert [c[:3] for c in smtp.connections] == [("SMTP", "smtp.gmail.com", 587), ("SMTP_SSL", "smtp.gmail.com", 465)]
    assert len(smtp.sent) == 1
    assert "failed at starttls via smtp.gmail.com:587: SMTPServerDisconnected: Connection unexpectedly closed" in caplog.text
    assert "retrying via smtp.gmail.com:465" in caplog.text


def test_disconnect_while_reading_greeting_on_587_retries(smtp):
    smtp.fail["SMTP"] = ("connect", smtplib.SMTPServerDisconnected("Connection unexpectedly closed"))
    assert alerts.send("s", "b") is True
    assert [c[0] for c in smtp.connections] == ["SMTP", "SMTP_SSL"]


def test_login_failure_is_not_retried_and_never_logs_the_password(smtp, monkeypatch, caplog):
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "secret-app-password\n")
    smtp.fail["SMTP"] = ("login", smtplib.SMTPAuthenticationError(535, b"bad credentials secret-app-password"))
    with caplog.at_level(logging.WARNING, logger="drishti.alerts"):
        assert alerts.send("s", "b") is False
    assert [c[0] for c in smtp.connections] == ["SMTP"]
    assert "failed at login via smtp.gmail.com:587: SMTPAuthenticationError" in caplog.text
    assert "secret-app-password" not in caplog.text


def test_failure_on_both_ports_returns_false(smtp):
    smtp.fail["SMTP"] = ("connect", smtplib.SMTPServerDisconnected("closed"))
    smtp.fail["SMTP_SSL"] = ("connect", OSError("unreachable"))
    assert alerts.send_verification("rinku@example.com", "Rinku", "123456") is False


def test_disconnect_on_port_25_or_465_is_not_retried(smtp, monkeypatch):
    monkeypatch.setenv("ALERT_SMTP_PORT", "465")
    smtp.fail["SMTP_SSL"] = ("connect", smtplib.SMTPServerDisconnected("closed"))
    assert alerts.send("s", "b") is False
    assert [c[0] for c in smtp.connections] == ["SMTP_SSL"]


def test_verification_waits_up_to_10_seconds(smtp, monkeypatch):
    seen = {}
    real_send = alerts.send

    def spy(*a, **k):
        seen.update(k)
        return real_send(*a, **k)

    monkeypatch.setattr(alerts, "send", spy)
    assert alerts.send_verification("rinku@example.com", "Rinku", "123456") is True
    assert seen["wait"] == 10
