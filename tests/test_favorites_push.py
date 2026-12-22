"""Favourite astrologers, usual hours, and "notify me when online" pushes."""
import os
import sys
import threading
import time
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.dirname(__file__))
import app  # noqa: E402
import connect_api  # noqa: E402
import connect_hours  # noqa: E402
import connect_store as store  # noqa: E402
import push  # noqa: E402
from apply_flow import apply_invited  # noqa: E402

PUSH_VARS = ("FCM_SERVICE_ACCOUNT_JSON", "FCM_PROJECT_ID", "APNS_KEY_ID", "APNS_TEAM_ID",
             "APNS_PRIVATE_KEY", "APNS_TOPIC", "APNS_SANDBOX", "PUSH_THROTTLE_HOURS")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.delenv("ASTROLOGER_CONNECT_PLATFORMS", raising=False)
    for name in PUSH_VARS:
        monkeypatch.delenv(name, raising=False)
    push._fcm_cache.clear()
    push._apns_cache.clear()
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def auth(token):
    return {"Authorization": "Bearer " + token}


def seed(client, email="meera@example.com", name="Meera Sharma", online=True):
    created = apply_invited(client, {
        "email": email, "password": "correct-horse", "name": name,
        "specialties": ["career"], "languages": ["Hindi"], "years": 5, "bio": "Work.", "rate_cents": 100,
    })
    assert created.status_code == 200
    admin = auth("admin-test-token")
    listing = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    astro_id = next(a["id"] for a in listing if a["email"] == email)
    assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"}).status_code == 200
    token = client.post("/api/connect/astro/login", json={"email": email, "password": "correct-horse"}).json()["token"]
    assert client.post("/api/connect/astro/trial", headers=auth(token)).status_code == 200
    if online:
        assert client.post("/api/connect/astro/online", headers=auth(token), json={"online": True}).status_code == 200
    return astro_id, token


def go(client, token, online):
    res = client.post("/api/connect/astro/online", headers=auth(token), json={"online": online})
    assert res.status_code == 200
    return res.json()


def listing(client, device="phone", tz=""):
    return client.get("/api/connect/astrologers", params={"device": device, "tz": tz}).json()


def fake_push(monkeypatch, platforms=("android", "ios")):
    sent = []
    monkeypatch.setattr(push, "ready_platforms", lambda: tuple(platforms))
    monkeypatch.setitem(push.SENDERS, "android", lambda tok, title, body, data: sent.append(("android", tok, title, data)) or "ok")
    monkeypatch.setitem(push.SENDERS, "ios", lambda tok, title, body, data: sent.append(("ios", tok, title, data)) or "ok")
    return sent


# ---------------------------------------------------------------- favourites
def test_favourite_survives_going_offline_and_hides_removed(client):
    astro_id, token = seed(client)
    assert client.post("/api/connect/favorites", json={"device": "phone", "astrologer_id": astro_id, "favorite": True}).json() == {
        "astrologer_id": astro_id, "favorite": True, "notify": True}
    data = listing(client)
    assert [a["id"] for a in data["favorites"]] == [astro_id]
    assert data["favorites"][0]["online"] is True and data["astrologers"][0]["favorite"] is True
    go(client, token, False)
    data = listing(client)
    assert data["astrologers"] == []
    assert data["favorites"][0]["online"] is False
    assert listing(client, device="other")["favorites"] == []
    admin = auth("admin-test-token")
    client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "suspend"})
    assert listing(client)["favorites"] == []
    client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"})
    assert len(listing(client)["favorites"]) == 1
    client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "remove"})
    assert listing(client)["favorites"] == []


def test_cannot_favourite_an_unapproved_astrologer_and_blocking_hides_it(client):
    astro_id, _token = seed(client)
    missing = client.post("/api/connect/favorites", json={"device": "phone", "astrologer_id": "nope", "favorite": True})
    assert missing.status_code == 404
    client.post("/api/connect/favorites", json={"device": "phone", "astrologer_id": astro_id, "favorite": True})
    store.block("phone", astro_id)
    assert listing(client)["favorites"] == []


def test_unfavourite_also_stops_notifications(client):
    astro_id, _token = seed(client)
    body = {"device": "phone", "astrologer_id": astro_id}
    client.post("/api/connect/favorites", json={**body, "favorite": True})
    assert client.post("/api/connect/notify", json={**body, "notify": False}).json()["notify"] is False
    assert listing(client)["favorites"][0]["notify"] is False
    client.post("/api/connect/notify", json={**body, "notify": True})
    client.post("/api/connect/favorites", json={**body, "favorite": False})
    assert listing(client)["favorites"] == []
    assert listing(client)["astrologers"][0]["notify"] is False


# --------------------------------------------------------------------- hours
def test_hours_validate_store_and_label(client):
    astro_id, token = seed(client)
    week = {d: [["19:00", "22:00"]] for d in ("mon", "tue", "wed", "thu", "fri")}
    saved = client.post("/api/connect/astro/hours", headers=auth(token), json={"tz": "Asia/Kolkata", "days": week})
    assert saved.status_code == 200
    assert saved.json()["hours_label"] == "Usually online Mon–Fri 7–10 PM IST"
    assert saved.json()["hours_label_hi"].startswith("आमतौर पर ऑनलाइन सोम–शुक्र")
    me = client.get("/api/connect/astro/me", headers=auth(token)).json()
    assert me["hours"]["days"]["mon"] == [["19:00", "22:00"]]
    card = listing(client, tz="America/New_York")["astrologers"][0]
    assert card["hours_label"] == "Usually online Mon–Fri 8:30–11:30 AM EST"
    for bad, code in ((({"tz": "Mars/Base", "days": week}), "bad_timezone"),
                      ({"tz": "Asia/Kolkata", "days": {"funday": [["09:00", "10:00"]]}}, "bad_day"),
                      ({"tz": "Asia/Kolkata", "days": {"mon": [["25:00", "26:00"]]}}, "bad_time"),
                      ({"tz": "Asia/Kolkata", "days": {"mon": [["09:00", "09:00"]]}}, "bad_range")):
        res = client.post("/api/connect/astro/hours", headers=auth(token), json=bad)
        assert res.status_code == 400 and res.json()["detail"] == code, (bad, res.text)
    assert client.post("/api/connect/astro/hours", json={"tz": "Asia/Kolkata", "days": {}}).status_code == 401


def test_hours_summary_groups_days_and_crosses_midnight():
    moment = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    hours = connect_hours.normalize({"tz": "Asia/Kolkata", "days": {
        "mon": [["22:00", "01:00"]], "sat": [["10:00", "13:00"]], "sun": [["10:00", "13:00"]]}})
    assert connect_hours.summary(hours, None, moment)["en"] == "Usually online Mon 10 PM–1 AM, Sat–Sun 10 AM–1 PM IST"
    assert connect_hours.summary(connect_hours.empty())["en"] == ""
    assert connect_hours.load("not json") == connect_hours.empty()
    assert connect_hours.summary(hours, "Not/AZone", moment)["tz"] == "IST"


def test_hours_column_is_added_to_an_older_table(client):
    import db
    with db.connect() as con:
        store.ensure(con)
        cols = [r[1] for r in con.execute("pragma table_info(ac_astrologer)").fetchall()]
    assert "hours" in cols


# -------------------------------------------------------------------- notify
def test_push_register_validates_and_moves_a_token(client):
    ok = client.post("/api/connect/push/register", json={"device": "a", "platform": "android", "token": "tok-1", "lang": "hi"})
    assert ok.json() == {"registered": True}
    assert client.post("/api/connect/push/register", json={"device": "a", "platform": "web", "token": "x"}).status_code == 422
    assert client.post("/api/connect/push/register", json={"device": "a", "platform": "ios", "token": "has space"}).status_code == 400
    client.post("/api/connect/push/register", json={"device": "b", "platform": "android", "token": "tok-1"})
    import db
    with db.connect() as con:
        rows = con.execute("select device from ac_push_token").fetchall()
    assert [r[0] for r in rows] == ["b"]
    assert client.post("/api/connect/push/register", json={"device": "b", "platform": "android", "token": ""}).json() == {"registered": False}


def test_going_online_notifies_once_per_three_hours(client, monkeypatch):
    astro_id, token = seed(client)
    sent = fake_push(monkeypatch)
    for device, platform in (("droid", "android"), ("iphone", "ios"), ("nopush", None)):
        client.post("/api/connect/favorites", json={"device": device, "astrologer_id": astro_id, "favorite": True})
        if platform:
            client.post("/api/connect/push/register", json={"device": device, "platform": platform, "token": "t-" + device})
    go(client, token, True)  # already online: no news
    assert sent == []
    go(client, token, False)
    go(client, token, True)
    assert sorted((s[0], s[1]) for s in sent) == [("android", "t-droid"), ("ios", "t-iphone")]
    assert all(s[2] == "Meera Sharma is online now" and s[3]["astrologer_id"] == astro_id for s in sent)
    go(client, token, False)
    go(client, token, True)
    assert len(sent) == 2  # throttled
    import db
    with db.connect() as con:
        con.execute("update ac_notify set last_sent='2000-01-01T00:00:00+00:00'")
    go(client, token, False)
    go(client, token, True)
    assert len(sent) == 4


def test_notify_respects_toggle_block_and_language(client, monkeypatch):
    astro_id, token = seed(client)
    sent = fake_push(monkeypatch, ("android",))
    for device in ("off", "blocked", "hindi", "ioswithoutkey"):
        client.post("/api/connect/favorites", json={"device": device, "astrologer_id": astro_id, "favorite": True})
        client.post("/api/connect/push/register", json={
            "device": device, "platform": "ios" if device == "ioswithoutkey" else "android",
            "token": "t-" + device, "lang": "hi" if device == "hindi" else "en"})
    client.post("/api/connect/notify", json={"device": "off", "astrologer_id": astro_id, "notify": False})
    store.block("blocked", astro_id)
    go(client, token, False)
    go(client, token, True)
    assert [(s[1], s[2]) for s in sent] == [("t-hindi", "Meera Sharma अभी ऑनलाइन हैं")]


def test_sender_is_a_no_op_without_env_vars(client, monkeypatch):
    astro_id, token = seed(client)
    client.post("/api/connect/favorites", json={"device": "droid", "astrologer_id": astro_id, "favorite": True})
    client.post("/api/connect/push/register", json={"device": "droid", "platform": "android", "token": "t"})
    called = []
    monkeypatch.setattr(push, "notify_online", lambda *a, **k: called.append(a))
    assert push.configured() is False and push.ready_platforms() == ()
    go(client, token, False)
    assert go(client, token, True)["online"] is True
    assert called == []
    assert push.notify_online(astro_id, "x", [{"platform": "android", "token": "t"}]) is None
    import db
    with db.connect() as con:
        assert con.execute("select last_sent from ac_notify").fetchone()[0] is None


def test_env_vars_turn_each_platform_on(monkeypatch):
    for name in PUSH_VARS:
        monkeypatch.delenv(name, raising=False)
    push._fcm_cache.clear()
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_JSON", "not json")
    assert push.fcm_configured() is False
    import base64
    import json
    info = json.dumps({"project_id": "p", "client_email": "a@p.iam.gserviceaccount.com", "private_key": "k"})
    monkeypatch.setenv("FCM_SERVICE_ACCOUNT_JSON", base64.b64encode(info.encode()).decode())
    assert push.ready_platforms() == ("android",)
    monkeypatch.setenv("APNS_KEY_ID", "K")
    monkeypatch.setenv("APNS_TEAM_ID", "T")
    monkeypatch.setenv("APNS_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\\nabc\\n-----END PRIVATE KEY-----")
    assert push.ready_platforms() == ("android", "ios")
    assert "\n" in push._apns_key()


def test_a_hanging_or_failing_sender_does_not_break_going_online(client, monkeypatch):
    astro_id, token = seed(client)
    release = threading.Event()
    monkeypatch.setattr(push, "ready_platforms", lambda: ("android",))
    monkeypatch.setattr(push, "WAIT_LIMIT", 0.3)
    monkeypatch.setitem(push.SENDERS, "android", lambda *a: release.wait(10) and "ok")
    client.post("/api/connect/favorites", json={"device": "droid", "astrologer_id": astro_id, "favorite": True})
    client.post("/api/connect/push/register", json={"device": "droid", "platform": "android", "token": "t"})
    go(client, token, False)
    started = time.monotonic()
    assert go(client, token, True)["online"] is True
    assert time.monotonic() - started < 3
    release.set()
    monkeypatch.setitem(push.SENDERS, "android", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(store, "claim_online_pushes", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db")))
    go(client, token, False)
    assert go(client, token, True)["online"] is True


def test_a_dead_token_is_dropped(client, monkeypatch):
    astro_id, token = seed(client)
    monkeypatch.setattr(push, "ready_platforms", lambda: ("ios",))
    monkeypatch.setitem(push.SENDERS, "ios", lambda *a: "gone")
    client.post("/api/connect/favorites", json={"device": "iphone", "astrologer_id": astro_id, "favorite": True})
    client.post("/api/connect/push/register", json={"device": "iphone", "platform": "ios", "token": "dead"})
    go(client, token, False)
    go(client, token, True)
    import db
    for _ in range(50):
        with db.connect() as con:
            if not con.execute("select 1 from ac_push_token").fetchone():
                break
        time.sleep(0.05)
    with db.connect() as con:
        assert con.execute("select 1 from ac_push_token").fetchone() is None


def test_hours_endpoint_is_open_to_a_plain_browser(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    _astro, token = seed(client)
    assert "/api/connect/astro/hours" in connect_api._BROWSER_ASTROLOGER_PATHS
    res = client.post("/api/connect/astro/hours", headers=auth(token), json={"tz": "Asia/Kolkata", "days": {"sat": [["10:00", "12:00"]]}})
    assert res.status_code == 200


def test_web_pieces_are_wired():
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    read = lambda name: open(os.path.join(root, name), encoding="utf-8").read()
    js = read("connect.js")
    for needle in ("/api/connect/favorites", "/api/connect/notify", "/api/connect/push/register", "&tz=",
                   "Notify me when online", "ऑनलाइन होने पर सूचना दें", "We'll notify you when the app update with notifications is out.",
                   "isPluginAvailable('PushNotifications')", "intent://push?astro=", "#dpush=", "pushNotificationActionPerformed",
                   "/api/connect/astro/hours", "hoursMount"):
        assert needle in js, needle
    page = read("index.html")
    assert '<script src="hours-editor.js?v=drishti-v68">' in page and ".connect-row.offline" in page
    assert "'/hours-editor.js'" in read("sw.js")
    editor = read("hours-editor.js")
    assert "Copy Monday to Tue–Fri" in editor and "Asia/Kolkata" in editor
    assert "hoursStatus" in editor and "readDom" in editor and "Hours saved" in editor
    assert "Overnight hours such as 1:00 PM" in editor
    privacy = read("privacy.html")
    assert "push token" in privacy and "favourites" in privacy and "Firebase Cloud Messaging" in privacy


def test_delete_account_forgets_favourites_and_push(client):
    astro_id, _token = seed(client)
    client.post("/api/connect/favorites", json={"device": "phone", "astrologer_id": astro_id, "favorite": True})
    client.post("/api/connect/push/register", json={"device": "phone", "platform": "android", "token": "t"})
    assert client.post("/api/connect/account/delete", json={"device": "phone"}).status_code == 200
    import db
    with db.connect() as con:
        for table in ("ac_favorite", "ac_notify", "ac_push_token"):
            assert con.execute("select count(*) from " + table).fetchone()[0] == 0, table
