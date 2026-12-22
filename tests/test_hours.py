"""Usual weekly hours: overnight windows, phone time values, and the save endpoint."""
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.dirname(__file__))
import app  # noqa: E402
import connect_hours  # noqa: E402
from apply_flow import apply_invited  # noqa: E402

WEEK = {d: [["13:00", "02:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat")}
WEEK["sun"] = [["11:00", "02:00"]]
MOMENT = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.delenv("ASTROLOGER_CONNECT_PLATFORMS", raising=False)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def auth(token):
    return {"Authorization": "Bearer " + token}


def seed(client, email="jay.raval@example.com"):
    created = apply_invited(client, {
        "email": email, "password": "correct-horse", "name": "Astro Dr JAY Raval",
        "specialties": ["career"], "languages": ["Hindi"], "years": 5, "bio": "Work.", "rate_cents": 100,
    })
    assert created.status_code == 200
    admin = auth("admin-test-token")
    listing = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    astro_id = next(a["id"] for a in listing if a["email"] == email)
    assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"}).status_code == 200
    token = client.post("/api/connect/astro/login", json={"email": email, "password": "correct-horse"}).json()["token"]
    assert client.post("/api/connect/astro/trial", headers=auth(token)).status_code == 200
    return astro_id, token


def test_overnight_hours_from_the_report_save_and_label(client):
    _astro, token = seed(client)
    saved = client.post("/api/connect/astro/hours", headers=auth(token), json={"tz": "Asia/Kolkata", "days": WEEK})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["hours"]["days"]["thu"] == [["13:00", "02:00"]]
    assert body["hours"]["days"]["sun"] == [["11:00", "02:00"]]
    assert body["hours_label"] == "Usually online Mon–Sat 1 PM–2 AM, Sun 11 AM–2 AM IST"
    me = client.get("/api/connect/astro/me", headers=auth(token)).json()
    assert me["hours"]["days"]["mon"] == [["13:00", "02:00"]]
    assert me["hours_label"] == body["hours_label"]
    assert me["hours"]["tz"] == "Asia/Kolkata"
    assert client.post("/api/connect/astro/online", headers=auth(token), json={"online": True}).status_code == 200
    card = client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"][0]
    assert card["hours_label"] == body["hours_label"]


def test_phone_time_values_with_seconds_are_stored_as_hhmm(client):
    _astro, token = seed(client)
    saved = client.post("/api/connect/astro/hours", headers=auth(token), json={
        "tz": "Asia/Kolkata",
        "days": {"mon": [["13:00:00", "02:00:00"]], "sun": [["11:00:00.000", "02:00:00"]]},
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["hours"]["days"]["mon"] == [["13:00", "02:00"]]
    assert saved.json()["hours"]["days"]["sun"] == [["11:00", "02:00"]]
    assert saved.json()["hours_label"] == "Usually online Mon 1 PM–2 AM, Sun 11 AM–2 AM IST"


def test_equal_start_and_end_are_still_rejected(client):
    _astro, token = seed(client)
    res = client.post("/api/connect/astro/hours", headers=auth(token), json={
        "tz": "Asia/Kolkata", "days": {"mon": [["13:00", "13:00"]]},
    })
    assert res.status_code == 400 and res.json()["detail"] == "bad_range"


def test_daytime_hours_still_save(client):
    _astro, token = seed(client)
    saved = client.post("/api/connect/astro/hours", headers=auth(token), json={
        "tz": "Asia/Kolkata", "days": {"mon": [["09:00", "17:00"]]},
    })
    assert saved.status_code == 200
    assert saved.json()["hours_label"] == "Usually online Mon 9 AM–5 PM IST"


def test_normalize_keeps_overnight_and_strips_seconds():
    hours = connect_hours.normalize({"tz": "Asia/Kolkata", "days": WEEK})
    assert hours["days"]["fri"] == [["13:00", "02:00"]]
    seconds = connect_hours.normalize({"tz": "Asia/Kolkata", "days": {"sat": [["13:00:30", "02:00:00"]]}})
    assert seconds["days"]["sat"] == [["13:00", "02:00"]]
    dumped = connect_hours.dump(hours)
    assert connect_hours.load(dumped)["days"]["sun"] == [["11:00", "02:00"]]


def test_covers_overnight_spill_into_the_next_morning():
    hours = connect_hours.normalize({"tz": "Asia/Kolkata", "days": {
        "mon": [["13:00", "02:00"]],
        "sun": [["11:00", "02:00"]],
    }})
    ist = timezone.utc  # moments below are given in UTC; IST is UTC+5:30
    # Monday 13:00 IST = 07:30 UTC, inside Monday's window.
    assert connect_hours.covers(hours, datetime(2026, 12, 21, 7, 30, tzinfo=ist))
    # Monday 12:59 IST is before the Monday start, and Sunday's overnight window ended at 02:00.
    assert not connect_hours.covers(hours, datetime(2026, 12, 21, 7, 29, tzinfo=ist))
    # Tuesday 01:30 IST = Monday 20:00 UTC, still inside Monday 13:00-02:00.
    assert connect_hours.covers(hours, datetime(2026, 12, 21, 20, 0, tzinfo=ist))
    # Tuesday 02:00 IST is the exclusive end of Monday's overnight window.
    assert not connect_hours.covers(hours, datetime(2026, 12, 21, 20, 30, tzinfo=ist))
    # Sunday 11:00 IST through Monday 01:59 IST.
    assert connect_hours.covers(hours, datetime(2026, 12, 20, 5, 30, tzinfo=ist))
    assert connect_hours.covers(hours, datetime(2026, 12, 20, 20, 29, tzinfo=ist))
    assert not connect_hours.covers(hours, datetime(2026, 12, 20, 20, 30, tzinfo=ist))


def test_covers_daytime_window_does_not_spill():
    hours = connect_hours.normalize({"tz": "Asia/Kolkata", "days": {"wed": [["09:00", "17:00"]]}})
    # Wednesday 10:00 IST = 04:30 UTC.
    assert connect_hours.covers(hours, datetime(2026, 12, 23, 4, 30, tzinfo=timezone.utc))
    # Wednesday 17:00 IST is the exclusive end.
    assert not connect_hours.covers(hours, datetime(2026, 12, 23, 11, 30, tzinfo=timezone.utc))
    # Thursday 01:00 IST is not covered by a same-day window.
    assert not connect_hours.covers(hours, datetime(2026, 12, 23, 19, 30, tzinfo=timezone.utc))


def test_overnight_summary_matches_the_reported_preview():
    hours = connect_hours.normalize({"tz": "Asia/Kolkata", "days": WEEK})
    assert connect_hours.summary(hours, None, MOMENT)["en"] == (
        "Usually online Mon–Sat 1 PM–2 AM, Sun 11 AM–2 AM IST")


def test_hours_editor_reads_the_inputs_and_reports_beside_the_button():
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    editor = open(os.path.join(root, "hours-editor.js"), encoding="utf-8").read()
    join = open(os.path.join(root, "join.html"), encoding="utf-8").read()
    page = open(os.path.join(root, "index.html"), encoding="utf-8").read()
    for needle in ("readDom", "hoursStatus", "normTime", "Hours saved", "Saving…",
                   "Overnight hours such as 1:00 PM"):
        assert needle in editor, needle
    assert "hours-status" in page and "hours-status" in join
    # /join used to paint save errors in the banner at the top of the page.
    assert "onError: function (err) { if (err && err.status === 401) signOut(); }" in join
