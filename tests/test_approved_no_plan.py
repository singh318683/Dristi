"""An approved astrologer with no plan sees the next step in the app, not "isn't active yet"."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import app  # noqa: E402

ADMIN = {"Authorization": "Bearer admin-test-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def make(client, email, action=None):
    res = client.post("/api/connect/apply", json={
        "email": email, "password": "correct-horse", "name": "Test Person", "specialties": ["career"],
        "languages": ["Hindi"], "years": 5, "bio": "x", "rate_cents": 100})
    assert res.status_code == 200
    astro_id = res.json()["id"]
    if action:
        assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=ADMIN, json={"action": action}).status_code == 200
    return astro_id


def test_server_reports_approved_with_plan_none(client):
    make(client, "rinku@example.com", "approve")
    token = client.post("/api/connect/astro/login", json={"email": "rinku@example.com", "password": "correct-horse"}).json()["token"]
    headers = {"Authorization": "Bearer " + token, "X-Drishti-Shell": "android"}
    me = client.get("/api/connect/astro/me", headers=headers)
    assert me.status_code == 200 and me.json()["status"] == "approved"
    assert client.get("/api/connect/astro/earnings", headers=headers).json()["plan_status"] == "none"
    # The trial cannot be started from inside an app: it is refused, so the app must point to the website.
    ios = client.post("/api/connect/astro/trial", headers={**headers, "X-Drishti-Shell": "ios"})
    assert ios.status_code == 403


def test_app_message_depends_on_status(client):
    js = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    assert "isn't active yet" not in js
    start = js.index("const JOIN_SIGNIN_URL")
    block = js[start:js.index("function seekerLabel(", start)]
    assert "showInactiveAstro(body, me, money)" in js
    assert "You're approved!" in block and "Start your free ' + days + '-day trial to go online" in block
    assert "आप स्वीकृत हैं!" in block
    assert "Your application is under review." in block
    assert "Your account is paused. Contact" in block and "mailto:info@ikshana-solutions.com" in block
    assert "https://dristi-six.vercel.app/join?signin=1" in block
    assert 'target="_blank"' in block and "recheckPlan" in block
    assert "const ios = nativeShell()" in block and "joinPlanText" in block
