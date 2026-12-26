"""Astrologer sessions: prices, holds, splits, idempotency, and who may start a call."""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.dirname(__file__))
from apply_flow import apply_invited  # noqa: E402
import app  # noqa: E402
import db  # noqa: E402
import connect_livekit  # noqa: E402
import connect_money as money  # noqa: E402
import connect_paypal  # noqa: E402
import connect_store as store  # noqa: E402
import connect_storekit  # noqa: E402
import connect_stripe  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.setenv("PLATFORM_COMMISSION_RATE", "0.05")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("LIVEKIT_API_KEY", raising=False)
    monkeypatch.delenv("LIVEKIT_API_SECRET", raising=False)
    monkeypatch.delenv("LIVEKIT_URL", raising=False)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def auth(token):
    return {"Authorization": "Bearer " + token}


def seed(client, rate=100):
    created = apply_invited(client, {
        "email": "meera@example.com", "password": "correct-horse", "name": "Meera Sharma",
        "specialties": ["career", "relationships"], "languages": ["Hindi", "English"],
        "years": 12, "bio": "Timing and work.", "rate_cents": rate,
    })
    assert created.status_code == 200 and created.json()["rate_cents"] == rate
    admin = auth("admin-test-token")
    listing = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    astro_id = listing[0]["id"]
    decided = client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["rate_cents"] == rate
    login = client.post("/api/connect/astro/login", json={"email": "meera@example.com", "password": "correct-horse"}).json()
    assert client.post("/api/connect/astro/trial", headers=auth(login["token"])).status_code == 200
    assert client.post("/api/connect/astro/online", headers=auth(login["token"]), json={"online": True}).status_code == 200
    return astro_id, login["token"]


def fund(device, product, payment_id, provider="stripe"):
    return store.credit_topup(device, provider, product, payment_id)


def test_prices_and_split_ignore_floats():
    assert money.platform_bps() == 500
    assert money.rate_bounds() == (30, 500)
    assert money.check_rate(100) == 100
    with pytest.raises(money.MoneyError):
        money.check_rate(29)
    with pytest.raises(money.MoneyError):
        money.check_rate(501)
    assert money.product_cents("wallet_5") == 500
    assert money.product_cents("wallet_20") == 2000
    with pytest.raises(money.MoneyError):
        money.product_cents("wallet_1")
    assert money.hold_cents(100) == 500
    assert money.draw_buckets(300, 400, 500) == (300, 200)
    assert money.elapsed_cost(100, 720) == 1200
    assert money.elapsed_cost(100, 0) == 0
    provider, platform = money.split_gross(1200)
    assert (provider, platform) == (1140, 60)
    assert provider + platform == 1200


def test_feature_stays_off_without_the_flag(client, monkeypatch):
    monkeypatch.delenv("ASTROLOGER_CONNECT_ENABLED", raising=False)
    assert client.get("/api/status").json()["astrologer_connect"] is False
    assert client.get("/api/connect/astrologers", params={"device": "phone"}).status_code == 404


def test_sqlite_without_permission_does_not_open_a_wallet(client, monkeypatch):
    monkeypatch.delenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", raising=False)
    assert client.get("/api/status").json()["astrologer_connect"] is False
    assert client.get("/api/connect/wallet", params={"device": "phone"}).status_code == 503


def test_client_cannot_set_the_price(client):
    astro_id, _token = seed(client)
    fund("phone", "wallet_5", "pi_price")
    refused = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "rate_cents": 1,
    })
    assert refused.status_code == 422
    assert store.wallet_view("phone")["balance_cents"] == 500


def test_hold_refund_and_idempotent_start(client):
    astro_id, _token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_hold")
    body = {"device": "phone", "astrologer_id": astro_id, "mode": "chat", "question": "Career?", "idempotency_key": "once"}
    first = client.post("/api/connect/sessions", json=body)
    assert first.status_code == 200
    assert first.json()["hold_cents"] == 500
    assert first.json()["rate_cents"] == 100
    assert store.wallet_view("phone")["balance_cents"] == 0
    again = client.post("/api/connect/sessions", json=body)
    assert again.json()["id"] == first.json()["id"]
    assert store.wallet_view("phone")["balance_cents"] == 0
    second = client.post("/api/connect/sessions", json={**body, "idempotency_key": "twice"})
    assert second.status_code == 402
    ended = client.post("/api/connect/sessions/" + first.json()["id"] + "/end", json={"device": "phone"})
    assert ended.status_code == 200
    assert ended.json()["status"] == "ended"
    assert ended.json()["cost_cents"] == 0
    assert store.wallet_view("phone")["balance_cents"] == 500
    ended_again = client.post("/api/connect/sessions/" + first.json()["id"] + "/end", json={"device": "phone"})
    assert ended_again.json()["cost_cents"] == 0
    assert store.wallet_view("phone")["balance_cents"] == 500


def test_bill_splits_stripe_and_apple_and_is_idempotent(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_stripe_bill")
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "stripe-bill",
    }).json()
    assert client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=auth(token)).status_code == 200
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=90))
    ended = client.post("/api/connect/sessions/" + started["id"] + "/end", json={"device": "phone"}).json()
    assert ended["cost_cents"] == 150
    assert store.wallet_view("phone")["balance_cents"] == 350
    earned = client.get("/api/connect/astro/earnings", headers=auth(token)).json()
    assert earned["sessions"][0]["astro_cents"] == 143
    assert earned["sessions"][0]["platform_cents"] == 7
    assert earned["net_cents"] == 143 and earned["fee_cents"] == 7
    client.post("/api/connect/sessions/" + started["id"] + "/end", json={"device": "phone"})
    assert store.wallet_view("phone")["balance_cents"] == 350
    assert client.get("/api/connect/astro/earnings", headers=auth(token)).json()["net_cents"] == 143


def test_balance_ends_the_session(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_balance")
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "balance",
    }).json()
    client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=auth(token))
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=301))
    view = client.post("/api/connect/sessions/" + started["id"] + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert view["status"] == "ended" and view["end_reason"] == "balance"
    assert view["cost_cents"] == 500
    assert store.wallet_view("phone")["balance_cents"] == 0


def test_auth_and_call_token_gating(client, monkeypatch):
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_10", "pi_call")
    stranger = client.post("/api/connect/astro/login", json={"email": "meera@example.com", "password": "nope"})
    assert stranger.status_code == 401
    assert client.get("/api/connect/admin/astrologers").status_code == 401
    chat = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "chat-token",
    }).json()
    assert client.post("/api/connect/sessions/" + chat["id"] + "/call-token", json={"device": "phone"}).status_code == 403
    assert client.get("/api/connect/sessions/" + chat["id"], params={"device": "other"}).status_code == 401
    call = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "call", "idempotency_key": "call-token",
    }).json()
    assert client.post("/api/connect/sessions/" + call["id"] + "/call-token", json={"device": "phone"}).status_code == 403
    client.post("/api/connect/sessions/" + call["id"] + "/accept", headers=auth(token))
    assert client.post("/api/connect/sessions/" + call["id"] + "/call-token", json={"device": "phone"}).status_code == 503
    monkeypatch.setenv("LIVEKIT_API_KEY", "key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret")
    monkeypatch.setenv("LIVEKIT_URL", "wss://live.example")
    issued = client.post("/api/connect/sessions/" + call["id"] + "/call-token", json={"device": "phone"})
    assert issued.status_code == 200
    claims = connect_livekit.read_jwt(issued.json()["token"], "secret")
    video = claims["video"]
    assert video["room"] == issued.json()["room"]
    assert video["roomJoin"] is True and video["canPublish"] is True and video["canSubscribe"] is True
    assert claims["sub"].startswith("user-")
    assert claims["exp"] - claims["nbf"] <= 610
    astro_tok = client.post("/api/connect/sessions/" + call["id"] + "/call-token", json={"device": ""}, headers=auth(token))
    assert astro_tok.status_code == 200
    astro_claims = connect_livekit.read_jwt(astro_tok.json()["token"], "secret")
    astro_video = astro_claims["video"]
    assert astro_video["room"] == issued.json()["room"]
    assert astro_video["roomJoin"] is True and astro_video["canPublish"] is True and astro_video["canSubscribe"] is True
    assert astro_claims["sub"].startswith("astro-")
    body = json.dumps({"event": "room_finished", "room": {"name": issued.json()["room"]}}).encode()
    header = connect_livekit.webhook_token("secret", body)
    closed = client.post("/api/connect/livekit/webhook", content=body, headers={"Authorization": header})
    assert closed.status_code == 200
    assert client.get("/api/connect/sessions/" + call["id"], params={"device": "phone"}).json()["status"] == "ended"
    forged = client.post("/api/connect/livekit/webhook", content=body, headers={"Authorization": "nope"})
    assert forged.status_code == 401


def test_stripe_webhook_credits_once(client, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    payload = json.dumps({"type": "payment_intent.succeeded", "data": {"object": {
        "id": "pi_once", "metadata": {"purpose": "wallet", "device": "phone", "product_id": "wallet_10"},
    }}}).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(b"whsec_test", stamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    headers = {"Stripe-Signature": f"t={stamp},v1={sig}"}
    first = client.post("/api/connect/stripe/webhook", content=payload, headers=headers)
    second = client.post("/api/connect/stripe/webhook", content=payload, headers=headers)
    assert first.status_code == 200 and first.json()["credited"] is True
    assert second.json()["credited"] is False
    assert store.wallet_view("phone")["stripe_cents"] == 1000
    bad = client.post("/api/connect/stripe/webhook", content=payload, headers={"Stripe-Signature": f"t={stamp},v1=00"})
    assert bad.status_code == 400


def test_ringing_waits_two_minutes_then_refunds(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 8, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_ring")
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "question": "",
        "profile": {"name": "Anuprita Khanna", "date": "1990-05-15", "time": "10:30", "place": {"name": "Delhi"}},
        "idempotency_key": "ring",
    }).json()
    assert started["status"] == "ringing" and started["cost_cents"] == 0
    assert started["seeker_name"] == "Anuprita"
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=60))
    mid = client.post("/api/connect/sessions/" + started["id"] + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert mid["status"] == "ringing" and mid["cost_cents"] == 0
    assert store.wallet_view("phone")["balance_cents"] == 0
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=120))
    done = client.post("/api/connect/sessions/" + started["id"] + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert done["status"] == "ended" and done["end_reason"] == "unanswered" and done["cost_cents"] == 0
    assert store.wallet_view("phone")["balance_cents"] == 500
    headers = auth(token)
    accepted_late = client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=headers)
    assert accepted_late.status_code == 409


def test_wallet_activity_is_the_last_ten_for_this_device(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_act_5")
    fund("phone", "wallet_10", "pi_act_10")
    fund("other", "wallet_20", "pi_act_other")
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "activity",
    }).json()
    assert client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=auth(token)).status_code == 200
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=275))
    ended = client.post("/api/connect/sessions/" + started["id"] + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert ended["status"] == "ended" and ended["cost_cents"] == 458
    view = client.get("/api/connect/wallet", params={"device": "phone"}).json()
    assert view["balance_cents"] == 1042
    assert [(item["kind"], item["cents"], item["amount_label"]) for item in view["activity"]] == [
        ("refund", 142, "+$1.42"),
        ("charge", -100, "-$1.00"),
        ("hold", -500, "-$5.00"),
        ("topup", 1000, "+$10.00"),
        ("topup", 500, "+$5.00"),
    ]
    assert view["activity"][0]["end_reason"] == "astro_left" and view["activity"][2]["mode"] == "chat"
    assert all(item["cents"] != 2000 for item in view["activity"])
    other = client.get("/api/connect/wallet", params={"device": "other"}).json()
    assert [(item["kind"], item["cents"]) for item in other["activity"]] == [("topup", 2000)]
    quiet_base = base + timedelta(hours=1)
    monkeypatch.setattr(store, "now", lambda: quiet_base)
    fund("quiet", "wallet_5", "pi_quiet")
    ringing = client.post("/api/connect/sessions", json={
        "device": "quiet", "astrologer_id": astro_id, "mode": "call", "idempotency_key": "quiet-ring",
    }).json()
    monkeypatch.setattr(store, "now", lambda: quiet_base + timedelta(seconds=120))
    done = client.post("/api/connect/sessions/" + ringing["id"] + "/heartbeat", json={"role": "user", "device": "quiet"}).json()
    assert done["end_reason"] == "unanswered" and done["cost_cents"] == 0
    returned = client.get("/api/connect/wallet", params={"device": "quiet"}).json()
    assert returned["balance_cents"] == 500
    assert [(item["kind"], item["cents"], item["end_reason"]) for item in returned["activity"]] == [
        ("refund", 500, "unanswered"),
        ("hold", -500, ""),
        ("topup", 500, ""),
    ]
    assert returned["activity"][1]["mode"] == "call"
    for n in range(12):
        fund("stack", "wallet_5", "pi_stack_" + str(n))
    stacked = client.get("/api/connect/wallet", params={"device": "stack"}).json()["activity"]
    assert len(stacked) == 10
    assert [item["id"] for item in stacked] == sorted((item["id"] for item in stacked), reverse=True)
    assert client.get("/api/connect/wallet", params={"device": "fresh"}).json()["activity"] == []
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(os.path.dirname(__file__), "..", "web", "index.html"), encoding="utf-8").read()
    assert 'id="walletCard"' in html and "paintWallet" in html
    assert "astrologer_connect" in html.split('id="walletCard"', 1)[0].rsplit("pageMe", 1)[-1]
    assert "function paintWallet" in connect and "function openWalletTopup" in connect
    assert 'data-pack="wallet_5"' in connect and 'data-pack="wallet_10"' in connect and 'data-pack="wallet_20"' in connect
    assert "Add money" in connect and "पैसे जोड़ें" in connect
    assert "Added money" in connect and "पैसे जोड़े" in connect
    assert "Per-minute charge" in connect and "प्रति मिनट शुल्क" in connect
    assert "Hold returned · no one accepted" in connect and "होल्ड लौटी · कोई स्वीकार नहीं किया" in connect
    assert "Voice call hold" in connect and "वॉइस कॉल की होल्ड" in connect
    assert "No wallet activity yet." in connect and "अभी कोई वॉलेट गतिविधि नहीं।" in connect
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function walletWhen');
const end = src.indexOf('function walletCardHtml');
let S = {lang: 'en'};
const tr = (en, hi) => (S.lang === 'hi' ? hi : en);
eval(src.slice(start, end));
if (walletWhen('2026-11-18T20:00:00+00:00').indexOf('Nov') < 0) process.exit(2);
if (walletActivityText({kind: 'topup'}) !== 'Added money') process.exit(3);
if (walletActivityText({kind: 'charge'}) !== 'Per-minute charge') process.exit(4);
if (walletActivityText({kind: 'refund', end_reason: 'unanswered'}).indexOf('no one accepted') < 0) process.exit(5);
if (walletActivityText({kind: 'hold', mode: 'call'}) !== 'Voice call hold') process.exit(6);
S.lang = 'hi';
if (walletActivityText({kind: 'refund'}) !== 'होल्ड लौटी') process.exit(7);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(os.path.dirname(__file__), "..", "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout


def test_pending_session_clock_stays_still_until_started_at(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_clock")
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "clock",
    }).json()
    assert started["status"] == "ringing" and started["started_at"] is None and started["elapsed_seconds"] == 0
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=40))
    waiting = client.post("/api/connect/sessions/" + started["id"] + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert waiting["status"] == "ringing" and waiting["elapsed_seconds"] == 0 and waiting["started_at"] is None
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=50))
    accepted = client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=auth(token)).json()
    assert accepted["started_at"]
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=95))
    beat = client.post("/api/connect/sessions/" + started["id"] + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert beat["status"] == "active" and beat["elapsed_seconds"] == 45 and beat["started_at"] == accepted["started_at"]
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    beat_fn = connect.split("async function beat()", 1)[1].split("function mergeById", 1)[0]
    assert "live.at = Date.now()" not in beat_fn and "live.elapsed" not in beat_fn
    assert "function syncClock" in connect and "if (clock) return" in connect
    assert "clearInterval(clock)" in connect
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function clockReading');
const end = src.indexOf('function paintClock');
eval(src.slice(start, end));
const startAt = '2026-11-18T12:00:50+00:00';
const startMs = Date.parse(startAt);
const pending = clockReading({status: 'ringing', started_at: null, cost_label: '$0.00'}, startMs + 40000);
if (pending.ticking || pending.time !== '00:00' || pending.cost !== '$0.00') process.exit(2);
const later = clockReading({status: 'ringing', started_at: null, cost_label: '$0.00'}, startMs + 42000);
if (later.time !== '00:00') process.exit(3);
const active = clockReading({status: 'active', started_at: startAt, cost_label: '$0.75'}, startMs + 90000);
if (!active.ticking || active.time !== '01:30' || active.cost !== '$0.75') process.exit(4);
const polled = clockReading({status: 'active', started_at: startAt, cost_label: '$0.80'}, startMs + 92000);
if (polled.time !== '01:32') process.exit(5);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(os.path.dirname(__file__), "..", "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout


def test_accept_opens_the_session_and_restores_online(client):
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_desk")
    headers = auth(token)
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "question": "When is a good time?",
        "profile": {"name": "Anuprita Khanna", "date": "1990-05-15", "place": {"name": "Delhi"}},
        "idempotency_key": "desk",
    }).json()
    waiting = client.get("/api/connect/astro/live", headers=headers).json()
    assert waiting["online"] is True and waiting["in_session"] is False
    assert waiting["ringing"][0]["seeker_name"] == "Anuprita"
    assert waiting["ringing"][0]["question"] == "When is a good time?"
    accepted = client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=headers).json()
    assert accepted["status"] == "active" and accepted["cost_cents"] == 0
    desk = client.get("/api/connect/astro/live", headers=headers).json()
    assert desk["in_session"] is True and desk["online"] is False
    assert desk["session"]["id"] == accepted["id"]
    posted = client.post("/api/connect/sessions/" + started["id"] + "/messages", headers=headers, json={"sender": "astrologer", "body": "Namaste", "device": ""})
    assert posted.status_code == 200
    saved = posted.json()
    assert saved["ok"] is True and saved["id"] > 0 and saved["sender"] == "astrologer"
    messages = client.get("/api/connect/sessions/" + started["id"] + "/messages", headers=headers).json()["messages"]
    assert messages[0]["body"] == "Namaste" and messages[0]["sender"] == "astrologer" and messages[0]["id"] == saved["id"]
    again = client.get("/api/connect/sessions/" + started["id"] + "/messages?after=" + str(saved["id"]), headers=headers).json()["messages"]
    assert again == []
    ended = client.post("/api/connect/sessions/" + started["id"] + "/end", headers=headers, json={"device": ""}).json()
    assert ended["status"] == "ended" and "net_label" in ended and "fee_label" in ended
    after = client.get("/api/connect/astro/live", headers=headers).json()
    assert after["online"] is True and after["in_session"] is False and after["session"] is None


def test_wallet_intent_is_card_only(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://drishti-ios.vercel.app/")
    captured = {}

    def fake(secret, path, data, idempotency_key=None):
        captured["path"] = path
        captured["data"] = dict(data)
        return {"id": "pi_card", "client_secret": "sec_card"}

    monkeypatch.setattr(connect_stripe, "_form", fake)
    res = client.post("/api/connect/wallet/intent", json={"device": "phone", "product_id": "wallet_5", "idempotency_key": "once"})
    assert res.status_code == 200
    assert res.json()["return_url"] == "https://drishti-ios.vercel.app/#wallet"
    assert captured["path"] == "payment_intents"
    assert captured["data"]["automatic_payment_methods[enabled]"] == "true"
    assert captured["data"]["automatic_payment_methods[allow_redirects]"] == "never"
    assert "payment_method_types[]" not in captured["data"]
    assert "payment_method_types" not in captured["data"]
    client_js = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    assert "clientSecret: intent.client_secret" in client_js
    assert "applePay: 'never'" in client_js and "googlePay: 'never'" in client_js


def test_wallet_confirm_shares_the_webhook_id(client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    seen = {"id": "pi_confirm", "status": "succeeded", "metadata": {"purpose": "wallet", "device": "phone", "product_id": "wallet_5"}}

    def retrieve(secret, intent_id):
        assert secret == "sk_test" and intent_id == seen["id"]
        return dict(seen)

    monkeypatch.setattr(connect_stripe, "retrieve_payment_intent", retrieve)
    first = client.post("/api/connect/wallet/confirm", json={"device": "phone", "payment_intent": "pi_confirm"})
    assert first.status_code == 200 and first.json()["credited"] is True and first.json()["balance_cents"] == 500
    again = client.post("/api/connect/wallet/confirm", json={"device": "phone", "payment_intent": "pi_confirm"})
    assert again.status_code == 200 and again.json()["credited"] is False
    payload = json.dumps({"type": "payment_intent.succeeded", "data": {"object": seen}}).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(b"whsec_test", stamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    hooked = client.post("/api/connect/stripe/webhook", content=payload, headers={"Stripe-Signature": f"t={stamp},v1={sig}"})
    assert hooked.status_code == 200 and hooked.json()["credited"] is False
    assert store.wallet_view("phone")["stripe_cents"] == 500
    seen["metadata"] = {"purpose": "wallet", "device": "other", "product_id": "wallet_5"}
    seen["id"] = "pi_other"
    mismatch = client.post("/api/connect/wallet/confirm", json={"device": "phone", "payment_intent": "pi_other"})
    assert mismatch.status_code == 400 and mismatch.json()["detail"] == "payment_invalid"
    seen["status"] = "processing"
    seen["metadata"] = {"purpose": "wallet", "device": "phone", "product_id": "wallet_5"}
    seen["id"] = "pi_wait"
    pending = client.post("/api/connect/wallet/confirm", json={"device": "phone", "payment_intent": "pi_wait"})
    assert pending.status_code == 409 and pending.json()["detail"] == "payment_pending"
    assert store.wallet_view("phone")["stripe_cents"] == 500


def test_apple_question_is_consumed_once(client, monkeypatch):
    def fake(transaction_id):
        return {"transaction_id": transaction_id, "product_id": "acharya_question", "bundle_id": "com.ikshana.drishti"}
    monkeypatch.setattr(connect_storekit, "fetch_transaction", fake)
    monkeypatch.setattr("llm.configured", lambda: False)
    missing = client.post("/api/chat", json={
        "device": "phone", "store": "apple", "transaction_id": "txn-1", "signed_transaction": "",
        "profile": {"name": "Asha", "gender": "female", "date": "1990-05-15", "time": "10:30",
                    "place": {"name": "Delhi", "lat": 28.6, "lon": 77.2, "tz": "Asia/Kolkata"}},
        "messages": [{"role": "user", "content": "When?"}],
    })
    assert b"ai_not_configured" in missing.content
    # The purchase is reserved only after the model is configured. Release nothing yet.
    monkeypatch.setattr("llm.configured", lambda: True)

    class Boom(Exception):
        pass

    async def explode(_msgs):
        raise Boom("no")
        yield "x"

    monkeypatch.setattr("llm.stream_chat", explode)
    failed = client.post("/api/chat", json={
        "device": "phone", "store": "apple", "transaction_id": "txn-2", "signed_transaction": "a.eyJ0cmFuc2FjdGlvbklkIjoidHhuLTIifQ.b",
        "profile": {"name": "Asha", "gender": "female", "date": "1990-05-15", "time": "10:30",
                    "place": {"name": "Delhi", "lat": 28.6, "lon": 77.2, "tz": "Asia/Kolkata"}},
        "messages": [{"role": "user", "content": "When?"}],
    })
    assert failed.status_code == 200 and b"llm_error" in failed.content
    # A failed answer before any token releases the purchase, so the same transaction can be sent again.
    async def one_token(_msgs):
        yield "hello"

    monkeypatch.setattr("llm.stream_chat", one_token)
    ok = client.post("/api/chat", json={
        "device": "phone", "store": "apple", "transaction_id": "txn-2", "signed_transaction": "a.eyJ0cmFuc2FjdGlvbklkIjoidHhuLTIifQ.b",
        "profile": {"name": "Asha", "gender": "female", "date": "1990-05-15", "time": "10:30",
                    "place": {"name": "Delhi", "lat": 28.6, "lon": 77.2, "tz": "Asia/Kolkata"}},
        "messages": [{"role": "user", "content": "When?"}],
    })
    assert b"hello" in ok.content and b'"charged": "apple"' in ok.content
    used = client.post("/api/chat", json={
        "device": "phone", "store": "apple", "transaction_id": "txn-2",
        "profile": {"name": "Asha", "gender": "female", "date": "1990-05-15", "time": "10:30",
                    "place": {"name": "Delhi", "lat": 28.6, "lon": 77.2, "tz": "Asia/Kolkata"}},
        "messages": [{"role": "user", "content": "Again?"}],
    })
    assert b"payment_used" in used.content


def test_wallet_lock_sql_uses_a_row_lock_on_postgres():
    source = open(os.path.join(os.path.dirname(__file__), "..", "server", "connect_store.py"), encoding="utf-8").read()
    assert 'sql += " for update"' in source
    assert "select id from ac_session where id=? for update" in source


def test_rate_bounds_and_subscription_gate(client, monkeypatch):
    low = client.post("/api/connect/apply", json={
        "email": "low@example.com", "password": "correct-horse", "name": "Low Rate",
        "specialties": ["career"], "languages": ["Hindi"], "years": 3, "bio": "Too cheap.", "rate_cents": 29,
    })
    high = client.post("/api/connect/apply", json={
        "email": "high@example.com", "password": "correct-horse", "name": "High Rate",
        "specialties": ["career"], "languages": ["Hindi"], "years": 3, "bio": "Too dear.", "rate_cents": 501,
    })
    assert low.status_code == 400 and high.status_code == 400
    created = apply_invited(client, {
        "email": "edge@example.com", "password": "correct-horse", "name": "Edge Rate",
        "specialties": ["career"], "languages": ["English"], "years": 4, "bio": "Edges.", "rate_cents": 30,
    })
    assert created.status_code == 200
    admin = auth("admin-test-token")
    astro_id = created.json()["id"]
    assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"}).json()["rate_cents"] == 30
    login = client.post("/api/connect/astro/login", json={"email": "edge@example.com", "password": "correct-horse"}).json()
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    assert client.post("/api/connect/astro/online", headers=auth(login["token"]), json={"online": True}).status_code == 402
    assert client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"] == []
    assert client.post("/api/connect/astro/trial", headers=auth(login["token"])).status_code == 200
    assert client.post("/api/connect/astro/trial", headers=auth(login["token"])).status_code == 409
    assert client.post("/api/connect/astro/online", headers=auth(login["token"]), json={"online": True}).status_code == 200
    listed = client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"]
    assert [a["id"] for a in listed] == [astro_id]
    monkeypatch.setattr(store, "now", lambda: base + timedelta(days=91))
    assert client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"] == []
    monkeypatch.setattr(store, "now", lambda: datetime(2026, 6, 1, tzinfo=timezone.utc))
    store.apply_provider_plan(astro_id, "active", "2030-01-01T00:00:00+00:00", None, "cus_edge", "sub_edge", "month")
    assert client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"]
    store.apply_provider_plan(astro_id, "past_due", None, None, "cus_edge", "sub_edge", "month")
    assert client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"]
    monkeypatch.setattr(store, "now", lambda: datetime(2026, 6, 10, tzinfo=timezone.utc))
    assert client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"] == []
    assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "suspend"}).json()["status"] == "suspended"
    assert client.post("/api/connect/wallet/apple", json={"device": "phone", "product_id": "wallet_5", "transaction_id": "t"}).status_code == 400


def test_free_trial_has_no_billing_account(client):
    created = apply_invited(client, {
        "email": "trial@example.com", "password": "correct-horse", "name": "Trial Ji",
        "specialties": ["career"], "languages": ["Hindi"], "years": 5, "bio": "A trial.", "rate_cents": 100,
    })
    assert created.status_code == 200
    login = client.post("/api/connect/astro/login", json={"email": "trial@example.com", "password": "correct-horse"}).json()
    headers = auth(login["token"])
    assert client.post("/api/connect/astro/trial", headers=headers).status_code == 200
    earned = client.get("/api/connect/astro/earnings", headers=headers).json()
    assert earned["plan_status"] == "trialing"
    assert earned["has_billing_account"] is False
    assert earned["renews_at"]
    portal = client.post("/api/connect/astro/portal", headers=headers)
    assert portal.status_code == 409 and portal.json()["detail"] == "no_billing_account"
    store.set_stripe_customer(created.json()["id"], "cus_trial")
    missing = client.post("/api/connect/astro/portal", headers=headers)
    assert missing.status_code == 503 and missing.json()["detail"] == "stripe_not_configured"
    plan = open(os.path.join(os.path.dirname(__file__), "..", "server", "connect_api.py"), encoding="utf-8").read()
    body = plan.split("def api_plan", 1)[1].split("def api_portal", 1)[0]
    assert 'trial = 0 if info["trial_used"]' in body


def test_admin_can_reinstate_a_removed_astrologer(client):
    astro_id, _token = seed(client)
    admin = auth("admin-test-token")
    removed = client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "remove"})
    assert removed.status_code == 200 and removed.json()["status"] == "removed"
    again = client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"})
    assert again.status_code == 200 and again.json()["status"] == "approved"
    listed = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    assert [a["status"] for a in listed if a["id"] == astro_id] == ["approved"]


def test_admin_reset_password_is_shown_once_and_must_be_changed(client):
    created = apply_invited(client, {
        "email": "reset@example.com", "password": "correct-horse", "name": "Reset Ji",
        "specialties": ["career"], "languages": ["Hindi"], "years": 6, "bio": "Needs a reset.", "rate_cents": 100,
    })
    assert created.status_code == 200
    astro_id = created.json()["id"]
    first = client.post("/api/connect/astro/login", json={"email": "reset@example.com", "password": "correct-horse"}).json()
    assert first["must_change"] is False
    old = auth(first["token"])
    assert client.get("/api/connect/astro/earnings", headers=old).status_code == 200
    admin = auth("admin-test-token")
    listed = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    assert any(a["id"] == astro_id and a["email"] == "reset@example.com" for a in listed)
    reset = client.post("/api/connect/admin/astrologers/" + astro_id + "/reset-password", headers=admin)
    assert reset.status_code == 200
    temporary = reset.json()["temporary_password"]
    assert len(temporary) >= 8
    with db.connect() as con:
        stored = con.execute("select password_hash, must_change from ac_astrologer where id=?", (astro_id,)).fetchone()
    assert temporary not in stored[0] and stored[1] == 1
    assert client.get("/api/connect/astro/earnings", headers=old).status_code == 401
    assert client.post("/api/connect/astro/login", json={"email": "reset@example.com", "password": "correct-horse"}).status_code == 401
    second = client.post("/api/connect/astro/login", json={"email": "reset@example.com", "password": temporary}).json()
    assert second["must_change"] is True
    fresh = auth(second["token"])
    blocked = client.get("/api/connect/astro/earnings", headers=fresh)
    assert blocked.status_code == 409 and blocked.json()["detail"] == "must_change"
    short = client.post("/api/connect/astro/password", headers=fresh, json={"password": "short"})
    assert short.status_code == 400
    changed = client.post("/api/connect/astro/password", headers=fresh, json={"password": "new-secret"})
    assert changed.status_code == 200
    assert client.post("/api/connect/astro/login", json={"email": "reset@example.com", "password": temporary}).status_code == 401
    again = client.post("/api/connect/astro/login", json={"email": "reset@example.com", "password": "new-secret"}).json()
    assert again["must_change"] is False
    assert client.get("/api/connect/astro/earnings", headers=auth(again["token"])).status_code == 200
    gone = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    assert temporary not in str(gone)


def test_must_change_column_is_added_to_an_older_table(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "old.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import sqlite3
    raw = sqlite3.connect(tmp_path / "old.db")
    raw.execute("create table ac_astrologer(id text primary key, email text)")
    raw.commit()
    raw.close()
    with db.connect() as con:
        store.ensure(con)
        cols = [r[1] for r in con.execute("pragma table_info(ac_astrologer)").fetchall()]
    assert "must_change" in cols


def test_customer_sees_the_astrologer_reply_once(client):
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_reply")
    headers = auth(token)
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "question": "When is a good time?",
        "profile": {"name": "Anuprita Khanna", "date": "1990-05-15", "place": {"name": "Delhi"}},
        "idempotency_key": "reply-once",
    }).json()
    assert started["question"] == "When is a good time?"
    accepted = client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=headers).json()
    assert accepted["question"] == "When is a good time?"
    asked = client.post("/api/connect/sessions/" + started["id"] + "/messages", json={
        "sender": "user", "body": "Is next spring better?", "device": "phone",
    })
    assert asked.status_code == 200
    reply = client.post("/api/connect/sessions/" + started["id"] + "/messages", headers=headers, json={
        "sender": "astrologer", "body": "Yes, after Jupiter moves.", "device": "",
    })
    assert reply.status_code == 200 and reply.json()["id"] > asked.json()["id"]
    listed = client.get("/api/connect/sessions/" + started["id"] + "/messages", params={"device": "phone", "after": 0})
    assert listed.headers["cache-control"] == "private, no-store"
    messages = listed.json()["messages"]
    assert [(m["sender"], m["body"]) for m in messages] == [
        ("user", "Is next spring better?"),
        ("astrologer", "Yes, after Jupiter moves."),
    ]
    assert sum(1 for m in messages if m["id"] == reply.json()["id"]) == 1
    again = client.get("/api/connect/sessions/" + started["id"] + "/messages", params={"device": "phone", "after": 0}).json()["messages"]
    assert [m["id"] for m in again] == [m["id"] for m in messages]
    desk = client.get("/api/connect/astro/live", headers=headers).json()
    assert desk["session"]["question"] == "When is a good time?"


def test_chat_keeps_one_bubble_and_one_poll():
    root = os.path.join(os.path.dirname(__file__), "..")
    connect = open(os.path.join(root, "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(root, "web", "index.html"), encoding="utf-8").read()
    assert connect.count("setInterval(() => beat()") == 1
    assert "clearInterval(timer)" in connect and "if (!live || beating) return" in connect
    assert "if (!text || !live || sending) return" in connect and "lockSend(true)" in connect
    assert 'id="connectSend"' in connect
    assert "function mergeById" in connect and "function showMessages" in connect and "function renderThread" in connect
    assert "data-pending" in connect
    assert "className = 'bubble ' + (mine ? 'me' : 'them')" in connect
    assert "who.className = 'who'" in connect
    assert "addMsg" not in connect and "claimMessage" not in connect
    assert "after=0" in connect and "keepLive" in html
    assert "cache: 'no-store'" in connect
    assert "sender=user" not in connect and "sender=astrologer" not in connect
    assert "function questionForSession" in connect
    assert "DrishtiConnect.stop" in html
    assert ".connect-log .bubble.me{align-self:flex-end" in html
    assert ".connect-log .bubble.them{align-self:flex-start" in html
    assert ".connect-log .bubble.me p{background:var(--primary-tint)}" in html
    assert ".connect-log .bubble.them p{background:var(--sunk)}" in html
    assert ".connect-log .who{" in html
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function mergeById');
const end = src.indexOf('function showMessages');
if (start < 0 || end < 0) process.exit(2);
eval(src.slice(start, end));
const ids = rows => rows.map(m => m.id + ':' + m.sender + ':' + m.body).join('|');
let thread = mergeById([], [{id: 'tmp-1', sender: 'user', body: 'Hi'}]);
thread = mergeById(thread, [
  {id: 7, sender: 'user', body: 'Hi'},
  {id: 8, sender: 'astrologer', body: 'Hello'},
]);
if (ids(thread) !== '7:user:Hi|8:astrologer:Hello') process.exit(3);
thread = mergeById(thread, [{id: 7, sender: 'user', body: 'Hi'}]);
if (ids(thread) !== '7:user:Hi|8:astrologer:Hello') process.exit(4);
thread = mergeById(thread, [
  {id: 7, sender: 'user', body: 'Hi'},
  {id: 8, sender: 'astrologer', body: 'Hello'},
]);
if (ids(thread) !== '7:user:Hi|8:astrologer:Hello') process.exit(5);
thread = mergeById(thread, [{id: 'tmp-2', sender: 'astrologer', body: 'Again'}]);
if (ids(thread) !== '7:user:Hi|8:astrologer:Hello|tmp-2:astrologer:Again') process.exit(6);
thread = mergeById(thread, [{id: 9, sender: 'user', body: 'Hi'}]);
if (ids(thread) !== '7:user:Hi|8:astrologer:Hello|9:user:Hi|tmp-2:astrologer:Again') process.exit(7);
thread = mergeById(thread, [{id: 10, sender: 'astrologer', body: 'Again'}]);
if (ids(thread) !== '7:user:Hi|8:astrologer:Hello|9:user:Hi|10:astrologer:Again') process.exit(8);
const qStart = src.indexOf('function questionForSession');
const qEnd = src.indexOf('function lastQuestion');
eval(src.slice(qStart, qEnd));
if (questionForSession('  Career? ', '', []) !== 'Career?') process.exit(11);
if (questionForSession('', '  From match  ', [{role: 'user', content: 'old'}]) !== 'From match') process.exit(12);
if (questionForSession('', '', [{role: 'assistant', content: 'x'}, {role: 'user', content: 'When?'}]) !== 'When?') process.exit(13);
if (questionForSession('', '', [{role: 'user', content: 'first'}, {role: 'user', text: 'second'}]) !== 'second') process.exit(14);
if (questionForSession('', '', []) !== '') process.exit(15);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(root, "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout


def test_admin_buttons_match_the_astrologer_status():
    root = os.path.join(os.path.dirname(__file__), "..")
    connect = open(os.path.join(root, "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(root, "web", "index.html"), encoding="utf-8").read()
    assert "function adminActions" in connect and "adminActions(a.status)" in connect
    assert "data-status=" in connect and "function adminDone" in connect
    assert "if (window.toast) toast(tr(note[0], note[1]))" in connect
    assert "showErr(err)" in connect
    assert ".admin-acts" in html and ".tag.bad" in html
    assert 'data-act="approve">${tr(\'Approve\'' not in connect
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function adminActions');
const end = src.indexOf('async function renderAdmin');
if (start < 0 || end < 0) process.exit(2);
eval(src.slice(start, end));
const acts = status => adminActions(status).map(item => item.act + ':' + item.label[0]).join(',');
if (acts('pending') !== 'approve:Approve,remove:Reject') process.exit(3);
if (acts('approved') !== 'suspend:Suspend,remove:Remove') process.exit(4);
if (acts('suspended') !== 'approve:Reinstate,remove:Remove') process.exit(5);
if (acts('removed') !== 'approve:Reinstate') process.exit(6);
if (acts('') !== '') process.exit(16);
if (adminDone('approve', 'pending').join('|') !== 'Approved|स्वीकृत') process.exit(7);
if (adminDone('approve', 'suspended').join('|') !== 'Reinstated|बहाल किया गया') process.exit(8);
if (adminDone('approve', 'removed').join('|') !== 'Reinstated|बहाल किया गया') process.exit(17);
if (adminDone('suspend', 'approved')[0] !== 'Suspended') process.exit(9);
if (adminDone('remove', 'pending')[0] !== 'Rejected') process.exit(10);
if (adminDone('remove', 'approved')[0] !== 'Removed') process.exit(11);
if (adminPill('pending') !== 'tag') process.exit(12);
if (adminPill('approved') !== 'tag good') process.exit(13);
if (adminPill('suspended') !== 'tag warn') process.exit(14);
if (adminPill('removed') !== 'tag bad') process.exit(15);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(root, "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout


def test_stripe_failures_are_502_and_do_not_save_a_missing_account(client, monkeypatch, caplog):
    astro_id, token = seed(client)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_SECRETKEY")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://drishti-ios.vercel.app")
    headers = auth(token)

    class Res:
        status_code = 400

        def json(self):
            return {"error": {
                "type": "invalid_request_error",
                "message": "You can only create new accounts if you've signed up for Connect sk_test_SECRETKEY",
            }}

    def post(url, data=None, auth=None, headers=None, timeout=None, **kwargs):
        assert auth == ("sk_test_SECRETKEY", "")
        return Res()

    monkeypatch.setattr(connect_stripe.httpx, "post", post)
    with caplog.at_level("WARNING", logger="drishti.stripe"):
        with pytest.raises(connect_stripe.StripeError) as caught:
            connect_stripe.create_express_account("sk_test_SECRETKEY", "meera@example.com", "acct-1")
    assert connect_stripe.payout_code(caught.value) == "connect_not_enabled"
    assert "signed up for Connect" in caplog.text
    assert "sk_test_SECRETKEY" not in caplog.text
    assert connect_stripe.payout_code(connect_stripe.StripeError(
        "stripe_rejected", message="The Connect platform is not enabled")) == "connect_not_enabled"
    assert connect_stripe.payout_code(connect_stripe.StripeError(
        "stripe_rejected", stripe_code="rate_limit", message="Too many requests")) == "payout_setup_failed"

    def refuse_account(secret, email, key):
        raise connect_stripe.StripeError(
            "stripe_rejected", message="You can only create new accounts if you've signed up for Connect")

    monkeypatch.setattr(connect_stripe, "create_express_account", refuse_account)
    refused = client.post("/api/connect/astro/stripe", headers=headers)
    assert refused.status_code == 502 and refused.json()["detail"] == "connect_not_enabled"
    assert store.astrologer_private(astro_id)["stripe_account"] == ""

    def other_failure(secret, email, key):
        raise connect_stripe.StripeError("stripe_rejected", stripe_code="rate_limit", message="Too many requests")

    monkeypatch.setattr(connect_stripe, "create_express_account", other_failure)
    generic = client.post("/api/connect/astro/stripe", headers=headers)
    assert generic.status_code == 502 and generic.json()["detail"] == "payout_setup_failed"
    assert store.astrologer_private(astro_id)["stripe_account"] == ""

    creates = []

    def created(secret, email, key):
        creates.append(key)
        return {"id": "acct_ok"}

    def link_fails(secret, account, refresh, back):
        raise connect_stripe.StripeError("stripe_rejected", message="link failed")

    monkeypatch.setattr(connect_stripe, "create_express_account", created)
    monkeypatch.setattr(connect_stripe, "create_account_link", link_fails)
    linked = client.post("/api/connect/astro/stripe", headers=headers)
    assert linked.status_code == 502 and linked.json()["detail"] == "payout_setup_failed"
    assert store.astrologer_private(astro_id)["stripe_account"] == "acct_ok"

    def linked_ok(secret, account, refresh, back):
        assert account == "acct_ok"
        return {"url": "https://connect.stripe.com/setup/ok"}

    monkeypatch.setattr(connect_stripe, "create_account_link", linked_ok)
    ready = client.post("/api/connect/astro/stripe", headers=headers)
    assert ready.status_code == 200 and ready.json()["url"] == "https://connect.stripe.com/setup/ok"
    assert creates == ["acct-astro-v2-" + astro_id]

    def bad_intent(secret, cents, metadata, key):
        raise connect_stripe.StripeError("stripe_rejected", message="card error")

    monkeypatch.setattr(connect_stripe, "create_payment_intent", bad_intent)
    intent = client.post("/api/connect/wallet/intent", json={"device": "phone", "product_id": "wallet_5", "idempotency_key": "once"})
    assert intent.status_code == 502 and intent.json()["detail"] == "stripe_rejected"

    def bad_retrieve(secret, intent_id):
        raise connect_stripe.StripeError("stripe_unavailable")

    monkeypatch.setattr(connect_stripe, "retrieve_payment_intent", bad_retrieve)
    confirm = client.post("/api/connect/wallet/confirm", json={"device": "phone", "payment_intent": "pi_missing"})
    assert confirm.status_code == 502 and confirm.json()["detail"] == "stripe_unavailable"

    monkeypatch.setenv("STRIPE_PRICE_PROVIDER_MONTHLY", "price_month")

    def bad_customer(secret, email, astro):
        raise connect_stripe.StripeError("stripe_rejected", message="customer failed")

    monkeypatch.setattr(connect_stripe, "create_customer", bad_customer)
    plan = client.post("/api/connect/astro/plan", headers=headers, json={"interval": "month"})
    assert plan.status_code == 502 and plan.json()["detail"] == "stripe_rejected"
    assert store.astrologer_private(astro_id)["stripe_customer"] == ""

    store.set_stripe_customer(astro_id, "cus_saved")

    def bad_portal(secret, customer, return_url):
        raise connect_stripe.StripeError("stripe_rejected", message="portal failed")

    monkeypatch.setattr(connect_stripe, "create_portal", bad_portal)
    portal = client.post("/api/connect/astro/portal", headers=headers)
    assert portal.status_code == 502 and portal.json()["detail"] == "stripe_rejected"
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    assert "connect_not_enabled" in connect and "payout_setup_failed" in connect
    assert "Payouts are not switched on yet. Please try again later." in connect
    assert "भुगतान अभी चालू नहीं हैं। बाद में फिर कोशिश करें।" in connect
    assert "Your bank and ID details go straight to Stripe. Drishti never sees or stores them." in connect
    assert "Finish payout setup" in connect and "भुगतान सेटअप पूरा करें" in connect


def test_connected_account_is_v2_with_stripe_losses(monkeypatch):
    calls = []

    class Res:
        def __init__(self, payload):
            self.status_code = 200
            self.payload = payload

        def json(self):
            return self.payload

    def post(url, data=None, json=None, auth=None, headers=None, timeout=None):
        calls.append({"url": url, "data": data, "json": json, "headers": dict(headers or {})})
        if url.endswith("/v2/core/accounts"):
            return Res({"id": "acct_v2", "object": "v2.core.account"})
        if url.endswith("/v2/core/account_links"):
            return Res({"url": "https://connect.stripe.com/setup/v2", "object": "v2.core.account_link"})
        if url.endswith("/v1/transfers"):
            return Res({"id": "tr_1", "object": "transfer"})
        raise AssertionError(url)

    monkeypatch.setattr(connect_stripe.httpx, "post", post)
    created = connect_stripe.create_express_account("sk_test_x", "a@b.c", "acct-astro-v2-astro_1")
    assert created["id"] == "acct_v2"
    account = calls[0]
    assert account["url"] == "https://api.stripe.com/v2/core/accounts"
    assert account["data"] is None
    body = account["json"]
    assert "type" not in body
    assert body["contact_email"] == "a@b.c"
    assert body["dashboard"] == "express"
    assert body["identity"] == {"country": "US"}
    assert body["defaults"]["responsibilities"] == {
        "fees_collector": "application",
        "losses_collector": "stripe",
    }
    assert body["configuration"]["recipient"]["capabilities"]["stripe_balance"]["stripe_transfers"]["requested"] is True
    assert body["configuration"]["merchant"]["capabilities"]["card_payments"]["requested"] is True
    assert account["headers"]["Idempotency-Key"] == "acct-astro-v2-astro_1"
    assert account["headers"]["Stripe-Version"] == "2026-10-28.preview"

    link = connect_stripe.create_account_link("sk_test_x", "acct_v2", "https://app.example/#astro", "https://app.example/#astro")
    assert link["url"] == "https://connect.stripe.com/setup/v2"
    onboarding = calls[1]["json"]["use_case"]
    assert calls[1]["url"] == "https://api.stripe.com/v2/core/account_links"
    assert onboarding["type"] == "account_onboarding"
    assert "configurations" not in onboarding["account_onboarding"]
    assert onboarding["account_onboarding"]["collection_options"] == {"fields": "currently_due"}
    assert onboarding["account_onboarding"]["refresh_url"] == "https://app.example/#astro"
    assert onboarding["account_onboarding"]["return_url"] == "https://app.example/#astro"
    assert calls[1]["data"] is None
    assert calls[1]["headers"]["Content-Type"] == "application/json"
    assert calls[1]["headers"]["Stripe-Version"] == "2026-10-28.preview"
    assert connect_stripe.transfers_active({}) is False
    assert connect_stripe.transfers_active({
        "configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"status": "pending"}}}}},
    }) is False
    assert connect_stripe.transfers_active({
        "configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"status": "active"}}}}},
    }) is True

    transfer = connect_stripe.create_transfer("sk_test_x", 2500, "acct_v2", "transfer-astro_1")
    assert transfer["id"] == "tr_1"
    assert calls[2]["url"] == "https://api.stripe.com/v1/transfers"
    assert calls[2]["data"] == {"amount": "2500", "currency": "usd", "destination": "acct_v2"}
    assert calls[2]["headers"]["Idempotency-Key"] == "transfer-astro_1"
    assert "Stripe-Version" not in calls[2]["headers"]


def test_saved_account_is_not_ready_until_transfers_are_active(client, monkeypatch):
    astro_id, token = seed(client)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setenv("CRON_SECRET", "cron-secret")
    store.set_stripe_account(astro_id, "acct_saved")
    state = {"status": "pending"}

    def retrieve(secret, account_id):
        assert secret == "sk_test" and account_id == "acct_saved"
        account = {"configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"status": state["status"]}}}}}}
        if state.get("due"):
            account["requirements"] = {"summary": {"minimum_deadline": {"status": state["due"]}}}
        return account

    monkeypatch.setattr(connect_stripe, "retrieve_account", retrieve)
    waiting = client.get("/api/connect/astro/earnings", headers=auth(token)).json()
    assert waiting["has_payout_account"] is True and waiting["payouts_ready"] is False
    state["status"] = "active"
    state["due"] = "past_due"
    blocked = client.get("/api/connect/astro/earnings", headers=auth(token)).json()
    assert blocked["payouts_ready"] is False
    monkeypatch.setenv("APP_PUBLIC_URL", "https://drishti-ios.vercel.app")
    created = []
    monkeypatch.setattr(connect_stripe, "create_express_account", lambda *a, **k: created.append("account"))
    monkeypatch.setattr(connect_stripe, "create_account_link", lambda *a, **k: {"url": "https://connect.stripe.com/setup/fresh"})
    state["due"] = "currently_due"
    state["status"] = "pending"
    fresh = client.post("/api/connect/astro/stripe", headers=auth(token))
    assert fresh.status_code == 200 and fresh.json()["url"] == "https://connect.stripe.com/setup/fresh" and created == []
    state["due"] = ""
    state["status"] = "active"
    ready = client.get("/api/connect/astro/earnings", headers=auth(token)).json()
    assert ready["payouts_ready"] is True

    sent = []
    with db.connect() as con:
        store.ensure(con)
        con.execute("update ac_astrologer set payout_method='stripe', stripe_account=? where id=?", ("acct_saved", astro_id))
        con.execute(
            """insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at)
               values(?,?,?,?,?,?)""",
            ("ses_stripe_ready", astro_id, 500, 26, 0, "2020-01-01T00:00:00+00:00"))
    monkeypatch.setattr(connect_stripe, "create_transfer", lambda *args: sent.append(args) or {"id": "tr_ready"})
    state["status"] = "pending"
    held = client.get("/api/cron/connect-payouts", headers={"Authorization": "Bearer cron-secret"})
    assert held.status_code == 200 and held.json()["payouts"] == [] and sent == []
    state["status"] = "active"
    paid = client.get("/api/cron/connect-payouts", headers={"Authorization": "Bearer cron-secret"})
    assert paid.status_code == 200 and len(paid.json()["payouts"]) == 1 and len(sent) == 1


def test_approved_astrologer_can_change_rate_inside_the_bounds(client):
    astro_id, token = seed(client)
    headers = auth(token)
    low = client.post("/api/connect/astro/rate", headers=headers, json={"rate_cents": 29})
    high = client.post("/api/connect/astro/rate", headers=headers, json={"rate_cents": 501})
    assert low.status_code == 400 and high.status_code == 400
    saved = client.post("/api/connect/astro/rate", headers=headers, json={"rate_cents": 150})
    assert saved.status_code == 200 and saved.json()["rate_cents"] == 150
    assert client.get("/api/connect/astro/me", headers=headers).json()["status"] == "approved"
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(os.path.dirname(__file__), "..", "web", "index.html"), encoding="utf-8").read()
    assert "You're an approved astrologer" in connect and "Switch to Astrologer mode" in connect
    assert "Switch to User mode" in connect and "Astrologer mode" in connect
    assert "function renderAstroMode" in connect and "function choosePayoutMethod" in connect
    assert 'data-payout-method="stripe"' in connect
    assert "Your bank and ID details go straight to Stripe. Drishti never sees or stores them." in connect
    assert "astro-mode" in html and "#4B4789" in html
    assert 'id="astroModeSlot"' in html


def test_paypal_email_is_private_and_the_weekly_payout_is_sent_once(client, monkeypatch):
    astro_id, token = seed(client)
    headers = auth(token)
    assert client.post("/api/connect/astro/payout", json={
        "method": "paypal", "paypal_email": "n@gmail.com", "confirm_email": "n@gmail.com",
    }).status_code == 401
    mismatch = client.post("/api/connect/astro/payout", headers=headers, json={
        "method": "paypal", "paypal_email": "n@gmail.com", "confirm_email": "other@gmail.com",
    })
    assert mismatch.status_code == 400 and mismatch.json()["detail"] == "email_mismatch"
    bad = client.post("/api/connect/astro/payout", headers=headers, json={
        "method": "paypal", "paypal_email": "not-an-email", "confirm_email": "not-an-email",
    })
    assert bad.status_code == 400 and bad.json()["detail"] == "bad_email"
    saved = client.post("/api/connect/astro/payout", headers=headers, json={
        "method": "paypal", "paypal_email": "N@gmail.com", "confirm_email": "n@gmail.com",
    })
    assert saved.status_code == 200 and saved.json()["payout_mask"] == "n•••@gmail.com"
    earned = client.get("/api/connect/astro/earnings", headers=headers).json()
    assert earned["payouts_ready"] is True and earned["payout_method"] == "paypal"
    assert earned["payout_mask"] == "n•••@gmail.com" and "n@gmail.com" not in str(earned)
    with db.connect() as con:
        store.ensure(con)
        con.execute(
            """insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at)
               values(?,?,?,?,?,?)""",
            ("ses_pay", astro_id, 500, 26, 0, "2020-01-01T00:00:00+00:00"))
    monkeypatch.setenv("CRON_SECRET", "cron-secret")
    monkeypatch.setenv("PAYPAL_ENV", "sandbox")
    monkeypatch.setenv("PAYPAL_CLIENT_ID", "client-id")
    monkeypatch.setenv("PAYPAL_CLIENT_SECRET", "super-secret")
    calls = []

    class Res:
        def __init__(self, payload, status=200):
            self.status_code = status
            self.payload = payload

        def json(self):
            return self.payload

    def post(url, data=None, json=None, auth=None, headers=None, timeout=None):
        calls.append(url)
        if url.endswith("/v1/oauth2/token"):
            assert auth == ("client-id", "super-secret")
            return Res({"access_token": "tok"})
        assert headers["Authorization"] == "Bearer tok"
        assert "super-secret" not in str(json)
        item = json["items"][0]
        assert item["recipient_type"] == "EMAIL"
        assert item["receiver"] == "n@gmail.com"
        assert item["amount"] == {"value": "5.00", "currency": "USD"}
        assert item["note"] == "Drishti weekly earnings"
        batch_key = json["sender_batch_header"]["sender_batch_id"]
        assert batch_key.startswith("cron-" + astro_id + "-")
        assert batch_key != store.payout_batch_id(astro_id)
        return Res({
            "batch_header": {"payout_batch_id": "BATCH1", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "SUCCESS"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", post)
    first = client.get("/api/cron/connect-payouts", headers={"Authorization": "Bearer cron-secret"})
    assert first.status_code == 200 and len(first.json()["payouts"]) == 1
    assert "super-secret" not in str(first.json())
    again = client.get("/api/cron/connect-payouts", headers={"Authorization": "Bearer cron-secret"})
    assert again.json()["payouts"] == []
    assert sum(1 for url in calls if url.endswith("/v1/payments/payouts")) == 1
    with db.connect() as con:
        store.ensure(con)
        payout_id = con.execute("select payout_id from ac_earning where session_id=?", ("ses_pay",)).fetchone()[0]
        con.execute("update ac_earning set payout_id=? where session_id=?", (payout_id, "ses_pay"))
        from datetime import datetime, timedelta, timezone
        aged = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        con.execute(
            "update ac_payout set status='sending', paypal_batch='', paypal_status='', paypal_item_status='', created=? where id=?",
            (aged, payout_id))

    def duplicate(url, data=None, json=None, auth=None, headers=None, timeout=None):
        if url.endswith("/v1/oauth2/token"):
            return Res({"access_token": "tok"})
        return Res({
            "details": [{"field": "SENDER_BATCH_ID", "issue": "Batch with given sender_batch_id already exists"}],
            "links": [{"href": "https://api-m.sandbox.paypal.com/v1/payments/payouts/BATCH1", "rel": "self"}],
        }, 400)

    def get_batch(url, headers=None, timeout=None):
        if url.endswith("/v1/oauth2/token"):
            return Res({"access_token": "tok"})
        return Res({
            "batch_header": {"payout_batch_id": "BATCH1", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "SUCCESS"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", duplicate)
    monkeypatch.setattr(connect_paypal.httpx, "get", get_batch)
    replay = client.get("/api/cron/connect-payouts", headers={"Authorization": "Bearer cron-secret"})
    assert replay.status_code == 200 and replay.json()["payouts"][0]["provider"] == "paypal"
    third = client.get("/api/cron/connect-payouts", headers={"Authorization": "Bearer cron-secret"})
    assert third.json()["payouts"] == []
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    assert "How do you want to get paid?" in connect and "Coming soon" in connect
    assert "id=\"pickRazorpay\" disabled" in connect
    assert "Save PayPal" in connect


def test_voice_joins_only_after_the_call_is_active():
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    opened = connect.split("async function openCall", 1)[1].split("async function finish", 1)[0]
    assert "call-token" not in opened and "joinVoice()" in opened
    assert "view.mode === 'call') joinVoice()" in connect
    assert "function joinVoice" in connect and "call_not_ready" in connect
    assert "livekit-client@2.9.0" in connect and "room.connect(info.url, info.token)" in connect
    assert "setMicrophoneEnabled(true)" in connect and "startAudio" in connect
    assert "getUserMedia({audio: true})" in connect and "publishTrack(media, {source: 'microphone'})" in connect
    assert "for (let attempt = 0; attempt < 3; attempt++)" in connect
    assert "setVoiceNote(voiceErrorText(err))" in connect.split("await publishMic(room);", 1)[1].split("if (room.canPlaybackAudio", 1)[0]
    assert "live.role === 'astrologer'" in connect and "function localMicLabel" in connect
    assert "const enableMic = wasMuted" in connect
    assert "Tap to enable audio" in connect and "आवाज़ चालू करने के लिए टैप करें" in connect
    assert "playsinline" in connect and "connectRemoteAudio" in connect
    assert "Microphone blocked. Allow it in settings" in connect
    assert "The voice room could not be reached." in connect
    assert "Voice is not set up on the server yet." in connect
    plist = open(os.path.join(os.path.dirname(__file__), "..", "ios", "Info.plist.additions.xml"), encoding="utf-8").read()
    assert "NSMicrophoneUsageDescription" in plist
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function voiceErrorText');
const end = src.indexOf('function attachRemoteAudio');
let S = {lang: 'en'};
const tr = (en) => en;
eval(src.slice(start, end));
if (voiceErrorText({code: 'call_unavailable'}).indexOf('not set up') < 0) process.exit(2);
if (voiceErrorText({name: 'NotAllowedError'}).indexOf("Microphone blocked") < 0) process.exit(3);
if (voiceErrorText({code: 'call_not_ready'}).indexOf('Waiting') < 0) process.exit(4);
if (voiceErrorText(new Error('failed')).indexOf('could not be reached') < 0) process.exit(5);
if (voiceErrorText(new Error('setMutedState failed due to error')).indexOf("Microphone blocked") < 0) process.exit(6);
const micStart = src.indexOf('function localMicLabel');
const micEnd = src.indexOf('function micDenied');
eval(src.slice(micStart, micEnd));
const pubs = {forEach(fn) { fn({source: 'microphone', isMuted: false, track: {isMuted: false, mediaStreamTrack: {readyState: 'live', enabled: true}}}); }};
if (localMicLabel({localParticipant: {trackPublications: pubs}}) !== 'published · track yes') process.exit(7);
const mutedPubs = {forEach(fn) { fn({source: 'microphone', isMuted: true, track: {mediaStreamTrack: {readyState: 'live', enabled: false}}}); }};
if (localMicLabel({localParticipant: {trackPublications: mutedPubs}}) !== 'muted · track yes') process.exit(8);
if (localMicLabel({localParticipant: {trackPublications: {forEach() {}}}}) !== 'unpublished · track no') process.exit(9);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(os.path.dirname(__file__), "..", "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout


def test_next_payout_is_the_monday_on_or_after_available():
    store_src = open(os.path.join(os.path.dirname(__file__), "..", "server", "connect_store.py"), encoding="utf-8").read()
    assert "timedelta(days=7)" in store_src
    assert "PAYOUT_HOLD_DAYS" not in store_src
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    assert "payoutMonday(money.next_payout_at)" in connect
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function payoutMonday');
const end = src.indexOf('function todayNet');
eval(src.slice(start, end));
let S = {lang: 'en'};
if (payoutMonday('2026-11-25T12:00:00+00:00') !== 'Monday, Nov 30') process.exit(2);
if (payoutMonday('2026-11-30T00:00:00+00:00') !== 'Monday, Nov 30') process.exit(3);
S = {lang: 'hi'};
if (payoutMonday('2026-11-25T12:00:00+00:00') !== 'सोमवार, 30 नवंबर') process.exit(4);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(os.path.dirname(__file__), "..", "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout


def test_stripe_signature_helper_rejects_a_stale_event():
    payload = b"{}"
    stamp = str(int(time.time()) - 1000)
    sig = hmac.new(b"sec", stamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    with pytest.raises(connect_stripe.StripeError):
        connect_stripe.verify_event(payload, f"t={stamp},v1={sig}", "sec")


def test_delete_refunds_newest_card_first_and_still_deletes_when_stripe_fails(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 11, 19, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_10", "pi_old")
    fund("phone", "wallet_5", "pi_new")
    with db.connect() as con:
        store.ensure(con)
        con.execute("update ac_payment set created=? where id=?", ("2026-11-19T00:00:02+00:00", "pi_new"))
    started = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "del-live",
    }).json()
    blocked = client.post("/api/connect/account/delete", json={"device": "phone"})
    assert blocked.status_code == 409 and blocked.json()["detail"] == "session_active"
    assert store.wallet_view("phone")["balance_cents"] == 1000
    client.post("/api/connect/sessions/" + started["id"] + "/accept", headers=auth(token))
    client.post("/api/connect/sessions/" + started["id"] + "/messages", json={
        "device": "phone", "sender": "user", "body": "hello there",
    })
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=120))
    client.post("/api/connect/sessions/" + started["id"] + "/end", json={"device": "phone"})
    calls = []

    def refund(secret, intent, cents, key):
        calls.append((intent, cents))
        if intent == "pi_old":
            raise connect_stripe.StripeError("stripe_rejected")
        return {"id": "re_new"}

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_delete")
    monkeypatch.setattr(connect_stripe, "refund_payment", refund)
    done = client.post("/api/connect/account/delete", json={"device": "phone"})
    assert done.status_code == 200
    body = done.json()
    assert calls[0] == ("pi_new", 500)
    assert calls[1] == ("pi_old", 800)
    assert body["refunded_cents"] == 500 and body["refund_failed_cents"] == 800
    assert store.wallet_view("phone")["balance_cents"] == 0
    with db.connect() as con:
        store.ensure(con)
        assert con.execute("select count(*) from ac_session where device=?", ("phone",)).fetchone()[0] == 0
        assert con.execute("select count(*) from ac_message where body=?", ("hello there",)).fetchone()[0] == 0
        pay = con.execute("select device, refunded_cents from ac_payment where id='pi_new'").fetchone()
        assert pay[0] == "" and int(pay[1]) == 500
        accounts = [row[0] for row in con.execute("select distinct account from ac_ledger where reason like 'wallet%'").fetchall()]
        assert "wallet:phone" not in accounts and "wallet:removed" in accounts


def test_delete_astrologer_unlist_forfeit_and_cancel(client, monkeypatch):
    astro_id, token = seed(client, rate=100)
    cancelled = []
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_delete")
    monkeypatch.setattr(connect_stripe, "cancel_subscription", lambda secret, sub: cancelled.append(sub) or {"id": sub})
    with db.connect() as con:
        store.ensure(con)
        con.execute("update ac_astrologer set stripe_subscription=? where id=?", ("sub_plan", astro_id))
        con.execute(
            """insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at)
               values(?,?,?,?,?,?)""",
            ("ses_small", astro_id, 50, 3, 0, "2026-11-01T00:00:00+00:00"))
    gone = client.post("/api/connect/astro/delete", headers=auth(token))
    assert gone.status_code == 200 and gone.json()["forfeited"] is True
    assert cancelled == ["sub_plan"]
    assert client.get("/api/connect/astro/me", headers=auth(token)).status_code == 401
    assert client.post("/api/connect/astro/login", json={"email": "meera@example.com", "password": "correct-horse"}).status_code == 401
    listed = client.get("/api/connect/astrologers", params={"device": "phone"}).json()["astrologers"]
    assert all(item["id"] != astro_id for item in listed)
    with db.connect() as con:
        store.ensure(con)
        status, photo = con.execute("select status, photo from ac_astrologer where id=?", (astro_id,)).fetchone()
        assert status == "deleted" and photo == ""
        assert con.execute("select payout_id from ac_earning where session_id='ses_small'").fetchone()[0] == "forfeited"
    connect = open(os.path.join(os.path.dirname(__file__), "..", "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(os.path.dirname(__file__), "..", "web", "index.html"), encoding="utf-8").read()
    terms = open(os.path.join(os.path.dirname(__file__), "..", "web", "terms.html"), encoding="utf-8").read()
    assert "Type DELETE" in connect and "5–10 business days" in connect
    assert 'id="deleteAccount"' in html and "terms.html" in html
    assert 'id="regAgree"' in connect and 'id="connectReport"' in connect.split("async function openCall", 1)[1].split("async function finish", 1)[0]
    assert "Harassment" in connect and "Or describe what happened" in connect
    assert "Ikshana Solutions LLC" in terms and "273 Lewis Fisher Dr" in terms and "New Jersey" in terms
    assert "independent providers" in terms and "5%" in terms


def _arm_demo(monkeypatch):
    import secrets
    email = "review-" + secrets.token_hex(4) + "@example.com"
    password = secrets.token_hex(16)
    code = secrets.token_hex(8)
    monkeypatch.setenv("DEMO_ASTRO_EMAIL", email)
    monkeypatch.setenv("DEMO_ASTRO_PASSWORD", password)
    monkeypatch.setenv("DEMO_REVIEW_CODE", code)
    monkeypatch.delenv("DEMO_REVIEW", raising=False)
    return email, password, code


def test_demo_is_hidden_until_a_device_opts_in(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import wave
    astro_id, _token = seed(client)
    fund("phone-real", "wallet_5", "pi_real_user")
    email, password, code = _arm_demo(monkeypatch)
    hidden = client.get("/api/connect/astrologers", params={"device": "phone-a"}).json()
    assert hidden["demo_code"] is True
    assert all(item["id"] != "demo-review" for item in hidden["astrologers"])
    assert client.post("/api/connect/demo/unlock", json={"device": "phone-a", "code": "wrong"}).status_code == 401
    assert client.post("/api/connect/sessions", json={
        "device": "phone-b", "astrologer_id": "demo-review", "mode": "chat", "question": "hi",
    }).status_code == 404
    assert client.post("/api/connect/demo/unlock", json={"device": "phone-a", "code": code}).status_code == 200
    shown = client.get("/api/connect/astrologers", params={"device": "phone-a"}).json()["astrologers"]
    demo = next(item for item in shown if item["id"] == "demo-review")
    assert demo["name"] == "Demo Astrologer (App Review)" and demo["demo"] is True and demo["rate_cents"] == 30
    assert all(item["id"] != "demo-review" for item in client.get("/api/connect/astrologers", params={"device": "phone-b"}).json()["astrologers"])
    with db.connect() as con:
        store.ensure(con)
        assert con.execute("select online from ac_astrologer where id='demo-review'").fetchone()[0] == 0
    assert client.post("/api/connect/sessions", json={
        "device": "phone-a", "astrologer_id": "demo-review", "mode": "chat", "question": "hello",
    }).status_code == 402
    added = client.post("/api/connect/demo/credit", json={"device": "phone-a"})
    assert added.status_code == 200 and added.json()["added_cents"] == 500
    real = client.post("/api/connect/sessions", json={
        "device": "phone-a", "astrologer_id": astro_id, "mode": "chat", "question": "real",
    })
    assert real.status_code == 402
    assert client.get("/api/connect/wallet", params={"device": "phone-real"}).json()["balance_cents"] == 500
    base = datetime(2026, 11, 19, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)
    started = client.post("/api/connect/sessions", json={
        "device": "phone-a", "astrologer_id": "demo-review", "mode": "chat", "question": "hello",
        "idempotency_key": "demo-chat",
    })
    assert started.status_code == 200
    chat = started.json()
    assert chat["status"] == "active" and chat["demo"] is True and chat["started_at"]
    first = client.get("/api/connect/sessions/" + chat["id"] + "/messages", params={"device": "phone-a"}).json()["messages"]
    assert len(first) == 1 and "App Review" in first[0]["body"] and first[0]["sender"] == "astrologer"
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=60))
    beat = client.post("/api/connect/sessions/" + chat["id"] + "/heartbeat", json={"role": "user", "device": "phone-a"})
    assert beat.status_code == 200 and beat.json()["status"] == "active"
    lines = client.get("/api/connect/sessions/" + chat["id"] + "/messages", params={"device": "phone-a"}).json()["messages"]
    assert len(lines) == 4
    ended = client.post("/api/connect/sessions/" + chat["id"] + "/end", json={"device": "phone-a"})
    assert ended.status_code == 200 and ended.json()["status"] == "ended"
    with db.connect() as con:
        store.ensure(con)
        assert con.execute("select count(*) from ac_earning where astrologer_id='demo-review'").fetchone()[0] == 0
        assert con.execute("select online from ac_astrologer where id='demo-review'").fetchone()[0] == 0
        assert con.execute("select stripe_cents from ac_wallet where device='phone-a'").fetchone()[0] == 0
    assert all(item["astrologer_id"] != "demo-review" for item in store.payout_candidates())
    monkeypatch.setenv("LIVEKIT_API_KEY", "key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret")
    monkeypatch.setenv("LIVEKIT_URL", "wss://live.example")
    monkeypatch.setattr(store, "now", lambda: base)
    call = client.post("/api/connect/sessions", json={
        "device": "phone-a", "astrologer_id": "demo-review", "mode": "call", "question": "call",
        "idempotency_key": "demo-call",
    })
    assert call.status_code == 200 and call.json()["status"] == "active"
    voice = client.post("/api/connect/sessions/" + call.json()["id"] + "/demo-voice", json={"device": "phone-a"})
    assert voice.status_code == 200 and voice.json()["identity"] == "demo-voice"
    claims = connect_livekit.read_jwt(voice.json()["token"], "secret")
    assert claims["sub"] == "demo-voice"
    assert claims["video"]["canPublish"] is True and claims["video"]["canSubscribe"] is False
    assert claims["video"]["room"] == voice.json()["room"]
    assert client.post("/api/connect/sessions/" + call.json()["id"] + "/demo-voice", json={"device": "phone-b"}).status_code == 401
    user_tok = client.post("/api/connect/sessions/" + call.json()["id"] + "/call-token", json={"device": "phone-a"})
    assert user_tok.status_code == 200 and user_tok.json()["identity"].startswith("user-")
    client.post("/api/connect/sessions/" + call.json()["id"] + "/end", json={"device": "phone-a"})
    login = client.post("/api/connect/astro/login", json={"email": email, "password": password})
    assert login.status_code == 200 and login.json()["status"] == "approved" and login.json()["must_change"] is False
    demo_auth = auth(login.json()["token"])
    assert client.post("/api/connect/astro/delete", headers=demo_auth).status_code == 403
    assert client.post("/api/connect/astro/payout", headers=demo_auth, json={"method": "paypal", "paypal_email": "a@b.co", "confirm_email": "a@b.co"}).status_code == 403
    assert client.post("/api/connect/astro/online", headers=demo_auth, json={"online": True}).json()["online"] is True
    with db.connect() as con:
        store.ensure(con)
        assert con.execute("select online, stripe_account from ac_astrologer where id='demo-review'").fetchone() == (0, "")
    assert client.post("/api/connect/block", json={"device": "phone-a", "astrologer_id": "demo-review"}).status_code == 200
    assert all(item["id"] != "demo-review" for item in client.get("/api/connect/astrologers", params={"device": "phone-a"}).json()["astrologers"])
    assert client.post("/api/connect/demo/unlock", json={"device": "phone-a", "code": code}).status_code == 200
    assert any(item["id"] == "demo-review" for item in client.get("/api/connect/astrologers", params={"device": "phone-a"}).json()["astrologers"])
    while True:
        more = client.post("/api/connect/demo/credit", json={"device": "phone-a"}).json()
        if more["added_cents"] == 0:
            assert more["granted_cents"] == 2000
            break
    monkeypatch.setenv("DEMO_REVIEW", "1")
    assert any(item["id"] == "demo-review" for item in client.get("/api/connect/astrologers", params={"device": "phone-b"}).json()["astrologers"])
    monkeypatch.delenv("DEMO_ASTRO_EMAIL", raising=False)
    monkeypatch.delenv("DEMO_ASTRO_PASSWORD", raising=False)
    assert all(item["id"] != "demo-review" for item in client.get("/api/connect/astrologers", params={"device": "phone-b"}).json()["astrologers"])
    root = os.path.join(os.path.dirname(__file__), "..")
    connect = open(os.path.join(root, "web", "connect.js"), encoding="utf-8").read()
    notes = open(os.path.join(root, "ios", "APP_REVIEW_NOTES.md"), encoding="utf-8").read()
    assert "Add review credit" in connect and "App Review code" in connect
    assert "demo-greeting.wav" in connect and "/demo-voice" in connect
    assert "DEMO_ASTRO_EMAIL" in notes and "DEMO_ASTRO_PASSWORD" in notes and "DEMO_REVIEW_CODE" in notes
    assert "3.1.3(d)" in notes and "In-App Purchase" in notes and "listing fee" in notes
    assert password not in notes and password not in connect and code not in notes
    with wave.open(os.path.join(root, "web", "demo-greeting.wav")) as greeting:
        assert greeting.getnchannels() == 1
        assert greeting.getnframes() / greeting.getframerate() > 1


def test_ios_shell_cannot_start_a_listing_plan(client, monkeypatch):
    created = apply_invited(client, {
        "email": "native@example.com", "password": "correct-horse", "name": "Native Rao",
        "specialties": ["career"], "languages": ["English"], "years": 4, "bio": "Timing.", "rate_cents": 100,
    })
    assert created.status_code == 200
    admin = auth("admin-test-token")
    listing = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    astro_id = next(item["id"] for item in listing if item["email"] == "native@example.com")
    assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=admin, json={"action": "approve"}).status_code == 200
    token = client.post("/api/connect/astro/login", json={"email": "native@example.com", "password": "correct-horse"}).json()["token"]
    shell = {**auth(token), "X-Drishti-Shell": "ios"}
    refused = client.post("/api/connect/astro/trial", headers=shell)
    assert refused.status_code == 403 and refused.json()["detail"] == "plan_not_in_app"
    assert "http" not in refused.text
    assert client.post("/api/connect/astro/trial", headers=auth(token)).status_code == 200
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_native")
    monkeypatch.setenv("STRIPE_PRICE_PROVIDER_MONTHLY", "price_month")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://drishti-ios.vercel.app")

    def explode(*_args, **_kwargs):
        raise AssertionError("stripe checkout")

    monkeypatch.setattr(connect_stripe, "create_customer", lambda *a, **k: {"id": "cus_native"})
    monkeypatch.setattr(connect_stripe, "create_checkout", explode)
    monkeypatch.setattr(connect_stripe, "create_portal", explode)
    plan = client.post("/api/connect/astro/plan", headers=shell, json={"interval": "month"})
    portal = client.post("/api/connect/astro/portal", headers=shell)
    assert plan.status_code == 403 and plan.json()["detail"] == "plan_not_in_app"
    assert portal.status_code == 403 and portal.json()["detail"] == "plan_not_in_app"
    assert "url" not in plan.json() and "url" not in portal.json()
    root = os.path.join(os.path.dirname(__file__), "..")
    connect = open(os.path.join(root, "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(root, "web", "index.html"), encoding="utf-8").read()
    notes = open(os.path.join(root, "ios", "APP_REVIEW_NOTES.md"), encoding="utf-8").read()
    assert "function nativeShell()" in connect and "X-Drishti-Shell" in connect
    assert "You're approved!" in connect and "Start your free ' + days + '-day trial to go online" in connect
    assert "id=\"astroRegister\"" in connect
    me = html.split("function pageMe()", 1)[1].split("function peopleHtml", 1)[0]
    assert "inIosApp()" in me and "Sign in" in me and "Register as a live astrologer" in me
    assert "sign-in only" in notes.lower() or "Sign-in only" in notes or "sign-in only" in notes
    assert "listing fee" in notes


def _store_jws(payload):
    import base64
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return "h." + body + ".s"


class _StoreRes:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


def _apple_chat(client, txn):
    return client.post("/api/chat", json={
        "device": "phone", "store": "apple", "transaction_id": txn, "signed_transaction": "",
        "profile": {"name": "Asha", "gender": "female", "date": "1990-05-15", "time": "10:30",
                    "place": {"name": "Delhi", "lat": 28.6, "lon": 77.2, "tz": "Asia/Kolkata"}},
        "messages": [{"role": "user", "content": "When?"}],
    })


def test_storekit_errors_reach_chat_as_sse(client, monkeypatch):
    monkeypatch.setattr("llm.configured", lambda: True)

    def invalid(_transaction_id):
        raise connect_storekit.StoreKitError("payment_invalid", "The App Store did not accept that purchase.")

    monkeypatch.setattr(connect_storekit, "fetch_transaction", invalid)
    bad = _apple_chat(client, "txn-invalid")
    assert bad.status_code == 200 and b"payment_invalid" in bad.content
    try:
        store.redeem_apple_question("phone", "txn-invalid", "")
    except store.ConnectError as err:
        assert err.code == "payment_invalid" and err.status == 400
    else:
        raise AssertionError("payment_invalid should be a ConnectError")

    def down(_transaction_id):
        raise connect_storekit.StoreKitError("billing_not_configured", "App Store verification is not set up on the server.")

    monkeypatch.setattr(connect_storekit, "fetch_transaction", down)
    offline = _apple_chat(client, "txn-down")
    assert offline.status_code == 200 and b"billing_not_configured" in offline.content
    assert offline.status_code != 500
    try:
        store.redeem_apple_question("phone", "txn-down", "")
    except store.ConnectError as err:
        assert err.code == "billing_not_configured" and err.status == 503
    else:
        raise AssertionError("billing_not_configured should be a ConnectError")


def test_storekit_404_on_production_retries_sandbox(monkeypatch):
    for name, value in (
        ("APPLE_ISSUER_ID", "iss"),
        ("APPLE_KEY_ID", "kid"),
        ("APPLE_IAP_PRIVATE_KEY", "key"),
        ("APPLE_BUNDLE_ID", "com.ikshana.drishti"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("APPLE_IAP_ENV", raising=False)
    monkeypatch.setattr(connect_storekit, "_bearer", lambda: "token")
    calls = []
    signed = _store_jws({
        "transactionId": "2000001", "productId": "acharya_question", "bundleId": "com.ikshana.drishti",
    })

    def get(url, headers=None, timeout=None):
        calls.append(url)
        if connect_storekit.SANDBOX_HOST in url:
            return _StoreRes(200, {"signedTransactionInfo": signed})
        return _StoreRes(404)

    monkeypatch.setattr(connect_storekit.httpx, "get", get)
    info = connect_storekit.fetch_transaction("2000001")
    assert info["transaction_id"] == "2000001" and info["product_id"] == "acharya_question"
    assert calls[0].startswith(connect_storekit.PRODUCTION_HOST)
    assert calls[1].startswith(connect_storekit.SANDBOX_HOST)

    monkeypatch.setenv("APPLE_IAP_ENV", "production")
    calls.clear()
    with pytest.raises(connect_storekit.StoreKitError) as pinned:
        connect_storekit.fetch_transaction("2000001")
    assert pinned.value.code == "payment_invalid" and len(calls) == 1
    assert calls[0].startswith(connect_storekit.PRODUCTION_HOST)

    monkeypatch.setenv("APPLE_IAP_ENV", "sandbox")
    calls.clear()
    sand = connect_storekit.fetch_transaction("2000001")
    assert sand["product_id"] == "acharya_question" and len(calls) == 1
    assert calls[0].startswith(connect_storekit.SANDBOX_HOST)


def _apple_env(monkeypatch):
    monkeypatch.setenv("APPLE_ISSUER_ID", "iss")
    monkeypatch.setenv("APPLE_KEY_ID", "kid")
    monkeypatch.setenv("APPLE_IAP_PRIVATE_KEY", "key")
    monkeypatch.setenv("APPLE_BUNDLE_ID", "com.ikshana.drishti")
    monkeypatch.delenv("APPLE_IAP_ENV", raising=False)
    monkeypatch.setattr(connect_storekit, "_bearer", lambda: "token")


def test_apple_auth_failure_is_not_a_missing_transaction(monkeypatch):
    _apple_env(monkeypatch)
    calls = []
    signed = _store_jws({
        "transactionId": "2000001", "productId": "acharya_question", "bundleId": "com.ikshana.drishti",
    })

    def get(url, headers=None, timeout=None):
        calls.append(url)
        if connect_storekit.SANDBOX_HOST in url:
            return _StoreRes(200, {"signedTransactionInfo": signed})
        return _StoreRes(401, {"errorCode": 4010000, "errorMessage": "Unauthenticated"})

    monkeypatch.setattr(connect_storekit.httpx, "get", get)
    info = connect_storekit.fetch_transaction("2000001")
    assert info["product_id"] == "acharya_question"
    assert calls[0].startswith(connect_storekit.PRODUCTION_HOST)
    assert calls[1].startswith(connect_storekit.SANDBOX_HOST)

    def denied(url, headers=None, timeout=None):
        calls.append(url)
        code = 4040010 if connect_storekit.SANDBOX_HOST in url else 4000006
        status = 404 if code == 4040010 else 400
        message = "Transaction id not found." if code == 4040010 else "Invalid transaction id."
        return _StoreRes(status, {"errorCode": code, "errorMessage": message})

    calls.clear()
    monkeypatch.setattr(connect_storekit.httpx, "get", denied)
    with pytest.raises(connect_storekit.StoreKitError) as missing:
        connect_storekit.fetch_transaction("2000000000000001")
    assert missing.value.code == "payment_invalid"
    assert [item["errorCode"] for item in connect_storekit._attempts] == [4000006, 4040010]

    def unauth(url, headers=None, timeout=None):
        calls.append(url)
        return _StoreRes(401, {"errorCode": 4010000, "errorMessage": "Unauthenticated"})

    calls.clear()
    monkeypatch.setattr(connect_storekit.httpx, "get", unauth)
    with pytest.raises(connect_storekit.StoreKitError) as auth:
        connect_storekit.fetch_transaction("2000000000000001")
    assert auth.value.code == "billing_unauthorized"
    assert connect_storekit._attempts[-1]["kind"] == "auth"
    assert connect_storekit._attempts[-1]["status"] == 401

    def sandbox_rejects_id(url, headers=None, timeout=None):
        calls.append(url)
        if connect_storekit.SANDBOX_HOST in url:
            return _StoreRes(400, {"errorCode": 4000006, "errorMessage": "Invalid transaction id."})
        return _StoreRes(401, {})

    calls.clear()
    monkeypatch.setattr(connect_storekit.httpx, "get", sandbox_rejects_id)
    with pytest.raises(connect_storekit.StoreKitError) as mixed:
        connect_storekit.fetch_transaction("2000000999888777")
    assert mixed.value.code == "payment_invalid"
    assert [item["kind"] for item in connect_storekit._attempts] == ["auth", "not_found"]


def test_apple_diagnostics_reports_status_without_secrets(client, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv("APPLE_ISSUER_ID", "iss")
    monkeypatch.setenv("APPLE_KEY_ID", "kid")
    monkeypatch.setenv("APPLE_IAP_PRIVATE_KEY", pem)
    monkeypatch.setenv("APPLE_BUNDLE_ID", "com.ikshana.drishti")
    monkeypatch.delenv("APPLE_IAP_ENV", raising=False)

    def get(url, headers=None, timeout=None):
        assert "Bearer " in (headers or {}).get("Authorization", "")
        assert pem not in (headers or {}).get("Authorization", "")
        return _StoreRes(401, {"errorCode": 4010000, "errorMessage": "Unauthenticated"})

    monkeypatch.setattr(connect_storekit.httpx, "get", get)
    body = client.get("/api/apple/diagnostics").json()
    assert body["apple_configured"] is True and body["apple_key_parses"] is True and body["apple_jwt_ok"] is True
    assert body["apple_last_status"] == 401
    assert body["apple_last_error_code"] == 4010000
    assert body["apple_last_kind"] == "auth"
    assert body["attempts"][0]["host"] == "production"
    assert body["attempts"][1]["host"] == "sandbox"
    dumped = json.dumps(body)
    assert "PRIVATE KEY" not in dumped and pem not in dumped
    assert body["last_chat"] == []


def test_real_purchase_attempt_is_kept_for_diagnostics(client, monkeypatch):
    monkeypatch.setattr("llm.configured", lambda: True)
    _apple_env(monkeypatch)

    def get(url, headers=None, timeout=None):
        if connect_storekit.SANDBOX_HOST in url:
            return _StoreRes(400, {"errorCode": 4000006, "errorMessage": "Invalid transaction id."})
        return _StoreRes(401, {})

    monkeypatch.setattr(connect_storekit.httpx, "get", get)
    res = _apple_chat(client, "2000000999888777")
    assert res.status_code == 200 and b"payment_invalid" in res.content
    assert b"billing_unauthorized" not in res.content
    body = client.get("/api/apple/diagnostics").json()
    assert body["last_chat"][0]["transaction"] == "8777"
    assert body["last_chat"][0]["host"] == "production" and body["last_chat"][0]["kind"] == "auth"
    assert body["last_chat"][1]["host"] == "sandbox" and body["last_chat"][1]["errorCode"] == 4000006
    assert "2000000999888777" not in json.dumps(body)


def test_ios_store_bridge_maps_storekit_errors():
    root = os.path.join(os.path.dirname(__file__), "..")
    bridge = open(os.path.join(root, "ios", "plugins", "DrishtiNative", "DrishtiBridgeViewController.swift"), encoding="utf-8").read()
    assert "drishtiStore" in bridge and "window.DrishtiStore" in bridge
    assert "__drishtiStoreResolve" in bridge and "__drishtiStoreReject" in bridge
    assert "atDocumentStart" in bridge and "weak var controller" in bridge
    assert "allowsInlineMediaPlayback = true" in bridge
    assert "mediaTypesRequiringUserActionForPlayback = []" in bridge
    assert "override func capacitorDidLoad()" in bridge
    assert "override func webView(with frame: CGRect, configuration: WKWebViewConfiguration)" in bridge
    assert "webViewDelegationHandler.contentController" in bridge
    config_fn = bridge.split("override func webViewConfiguration", 1)[1].split("override func webView(with frame:", 1)[0]
    assert "addUserScript" not in config_fn
    assert "add(DrishtiStoreProxy" not in config_fn and 'name: "drishtiStore"' not in config_fn
    html = open(os.path.join(root, "web", "index.html"), encoding="utf-8").read()
    buy = html.split("async function buyPlayQuestion", 1)[1].split("function noteAskError", 1)[0]
    assert "billing_unavailable" in buy and "payment_pending" in buy and "payment_invalid" in buy
    assert "cancelledPlayError()" in buy
    ask = html.split("async function ask", 1)[1].split("const KOOTA", 1)[0]
    fresh = ask.split("const takeToken", 1)[1].split("try { purchaseToken", 1)[0]
    assert "window.DrishtiStore" in fresh and "buyPlayQuestion()" in fresh
    assert fresh.find("buyPlayQuestion()") < fresh.find("buyFreshPlayQuestion")
    assert "drishtiFile" in bridge and "window.DrishtiFiles" in bridge
    assert "UIActivityViewController" in bridge and "popoverPresentationController" in bridge
    assert "sourceView" in bridge and "sourceRect" in bridge
    pdf = html.split("async function downloadKundli", 1)[1].split("function wrapCanvas", 1)[0]
    assert "DrishtiFiles.sharePdf" in pdf and "createObjectURL" in pdf
    assert "drishti-kundli.pdf" in pdf and "Preparing the PDF" in pdf
    buy_again = html.split("async function buyPlayQuestion", 1)[1].split("function noteAskError", 1)[0]
    assert "applePurchaseId()" in buy_again
    assert "function dropApplePurchase" in html and "applePurchase" in html
    assert "err.code === 'payment_used' || err.code === 'payment_invalid'" in html


def test_bad_apple_key_is_an_sse_error(client, monkeypatch):
    monkeypatch.setattr("llm.configured", lambda: True)
    monkeypatch.setenv("APPLE_ISSUER_ID", "iss")
    monkeypatch.setenv("APPLE_KEY_ID", "kid")
    monkeypatch.setenv("APPLE_BUNDLE_ID", "com.ikshana.drishti")
    monkeypatch.setenv("APPLE_IAP_PRIVATE_KEY", '"not a key"')
    res = _apple_chat(client, "2000000000000001")
    assert res.status_code == 200
    assert b"billing_key_invalid" in res.content
    assert b"not a key" not in res.content
    status = client.get("/api/status").json()
    assert status["apple_configured"] is True
    assert status["apple_key_parses"] is False
    assert status["apple_jwt_ok"] is False
    dumped = json.dumps(status)
    assert "PRIVATE" not in dumped and "not a key" not in dumped
    monkeypatch.setattr(connect_storekit, "fetch_transaction", lambda _txn: (_ for _ in ()).throw(RuntimeError("secret-key-material")))
    blown = _apple_chat(client, "2000000000000002")
    assert blown.status_code == 200
    assert b"billing_unavailable" in blown.content
    assert b"secret-key-material" not in blown.content


def test_apple_key_normalizes_a_collapsed_pem(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    b64 = "".join(line for line in pem.splitlines() if line and not line.startswith("-----"))
    forms = [
        f"-----BEGIN PRIVATE KEY----- {b64} -----END PRIVATE KEY-----",
        '"' + pem.replace("\n", "\\n") + '"',
        b64,
        pem.replace("\n", "\r\n"),
    ]
    monkeypatch.setenv("APPLE_ISSUER_ID", "iss")
    monkeypatch.setenv("APPLE_KEY_ID", "kid")
    monkeypatch.setenv("APPLE_BUNDLE_ID", "com.ikshana.drishti")
    for raw in forms:
        monkeypatch.setenv("APPLE_IAP_PRIVATE_KEY", raw)
        assert connect_storekit.key_parses() is True
        assert connect_storekit.jwt_ok() is True
        assert "\\n" not in connect_storekit.apple_private_key()


# ---------------------------------------------------------------- Android app ----
ANDROID = {"X-Drishti-Shell": "android"}
IOS = {"X-Drishti-Shell": "ios"}


def test_platforms_unset_keeps_every_client_like_drishti_ios_today(client, monkeypatch):
    monkeypatch.delenv("ASTROLOGER_CONNECT_PLATFORMS", raising=False)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", "pk_test_any")
    for headers in ({}, IOS, ANDROID):
        status = client.get("/api/status", headers=headers).json()
        assert status["astrologer_connect"] is True
        assert status["stripe_publishable_key"] == "pk_test_any"
        assert client.get("/api/connect/astrologers", params={"device": "d"}, headers=headers).status_code == 200
    assert "stripe_google_pay" not in client.get("/api/status", headers=IOS).json()
    assert "stripe_google_pay" not in client.get("/api/status").json()


def test_platforms_limit_live_astrologers_to_the_apps(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "ios,android")
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", "pk_test_any")
    web = client.get("/api/status").json()
    assert web["astrologer_connect"] is False
    assert web["stripe_publishable_key"] == ""
    assert "provider_monthly_label" not in web and "rate_min_cents" not in web
    assert client.get("/api/status", headers={"X-Drishti-Shell": "something-else"}).json()["astrologer_connect"] is False
    for headers in (IOS, ANDROID):
        on = client.get("/api/status", headers=headers).json()
        assert on["astrologer_connect"] is True and on["stripe_publishable_key"] == "pk_test_any"
        assert client.get("/api/connect/astrologers", params={"device": "d"}, headers=headers).status_code == 200
    blocked = client.get("/api/connect/astrologers", params={"device": "d"})
    assert blocked.status_code == 404 and blocked.json()["detail"] == "connect_disabled"
    assert client.get("/api/connect/wallet", params={"device": "d"}).status_code == 404
    # Webhooks and the admin page carry no app header and are never limited.
    assert client.get("/api/connect/admin/astrologers", headers=auth("admin-test-token")).status_code == 200
    hook = client.post("/api/connect/stripe/webhook", content=b"{}")
    assert hook.status_code != 404
    live = client.post("/api/connect/livekit/webhook", content=b"{}")
    assert live.status_code != 404
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    assert client.get("/api/status", headers=IOS).json()["astrologer_connect"] is False
    assert client.get("/api/status", headers=ANDROID).json()["astrologer_connect"] is True
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "web,ios")
    assert client.get("/api/status").json()["astrologer_connect"] is True
    assert client.get("/api/status", headers=ANDROID).json()["astrologer_connect"] is False


def test_platforms_do_not_turn_on_a_disabled_feature(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "ios,android")
    monkeypatch.delenv("ASTROLOGER_CONNECT_ENABLED", raising=False)
    assert client.get("/api/status", headers=ANDROID).json()["astrologer_connect"] is False
    assert client.get("/api/connect/astrologers", params={"device": "d"}, headers=ANDROID).status_code == 404


def test_android_app_is_sign_in_only_and_never_sells_the_listing_plan(client, monkeypatch):
    refused = client.post("/api/connect/apply", headers=ANDROID, json={
        "email": "droid@example.com", "password": "correct-horse", "name": "Droid Rao",
        "specialties": ["career"], "languages": ["English"], "years": 4, "bio": "Timing.", "rate_cents": 100,
    })
    assert refused.status_code == 403 and refused.json()["detail"] == "signup_not_in_app"
    # Open sign-up is closed. The iOS app can still register when it has an invite.
    open_form = client.post("/api/connect/apply", headers=IOS, json={
        "email": "droid@example.com", "password": "correct-horse", "name": "Droid Rao",
        "specialties": ["career"], "languages": ["English"], "years": 4, "bio": "Timing.", "rate_cents": 100,
    })
    assert open_form.status_code == 403 and open_form.json()["detail"] == "invite_required"
    created = apply_invited(client, {
        "email": "droid@example.com", "password": "correct-horse", "name": "Droid Rao",
        "specialties": ["career"], "languages": ["English"], "years": 4, "bio": "Timing.", "rate_cents": 100,
    }, headers=IOS)
    assert created.status_code == 200
    login = client.post("/api/connect/astro/login", headers=ANDROID, json={"email": "droid@example.com", "password": "correct-horse"})
    assert login.status_code == 200
    token = login.json()["token"]
    shell = {**auth(token), **ANDROID}
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_android")
    monkeypatch.setenv("STRIPE_PRICE_PROVIDER_MONTHLY", "price_month")

    def explode(*_args, **_kwargs):
        raise AssertionError("stripe checkout")

    monkeypatch.setattr(connect_stripe, "create_customer", lambda *a, **k: {"id": "cus_android"})
    monkeypatch.setattr(connect_stripe, "create_checkout", explode)
    monkeypatch.setattr(connect_stripe, "create_portal", explode)
    for path, body in (("/api/connect/astro/trial", None), ("/api/connect/astro/plan", {"interval": "month"}), ("/api/connect/astro/portal", None)):
        res = client.post(path, headers=shell, json=body) if body else client.post(path, headers=shell)
        assert res.status_code == 403 and res.json()["detail"] == "plan_not_in_app", path
        assert "http" not in res.text


def _ended_chat(client):
    astro_id, token = seed(client, rate=100)
    fund("phone-droid", "wallet_5", "pi_droid_lock")
    started = client.post("/api/connect/sessions", headers=ANDROID, json={
        "device": "phone-droid", "astrologer_id": astro_id, "mode": "chat", "question": "Career this year?",
        "profile": {"name": "Asha", "date": "1990-05-15", "place": {"name": "Delhi"}},
        "idempotency_key": "droid-lock",
    }).json()
    sid = started["id"]
    assert client.post("/api/connect/sessions/" + sid + "/accept", headers=auth(token)).status_code == 200
    assert client.post("/api/connect/sessions/" + sid + "/messages", headers=ANDROID, json={
        "sender": "user", "body": "Is spring better?", "device": "phone-droid"}).status_code == 200
    during = client.get("/api/connect/sessions/" + sid + "/messages", headers=ANDROID, params={"device": "phone-droid", "after": 0})
    assert during.status_code == 200 and [m["body"] for m in during.json()["messages"]] == ["Is spring better?"]
    ended = client.post("/api/connect/sessions/" + sid + "/end", headers=ANDROID, json={"device": "phone-droid"})
    assert ended.status_code == 200 and ended.json()["status"] == "ended"
    return sid, token


def test_android_chat_cannot_be_opened_again_after_the_session_ends(client, monkeypatch):
    monkeypatch.delenv("CONNECT_LOCK_ENDED_CHATS", raising=False)
    sid, token = _ended_chat(client)
    url = "/api/connect/sessions/" + sid + "/messages"
    user = client.get(url, headers=ANDROID, params={"device": "phone-droid", "after": 0})
    assert user.status_code == 410 and user.json()["detail"] == "session_ended"
    astro = client.get(url, headers={**auth(token), **ANDROID}, params={"after": 0})
    assert astro.status_code == 410
    # iOS and the website keep today's behaviour.
    for headers in ({}, IOS):
        kept = client.get(url, headers=headers, params={"device": "phone-droid", "after": 0})
        assert kept.status_code == 200 and [m["body"] for m in kept.json()["messages"]] == ["Is spring better?"]
    # The rows stay on the server for reports and disputes.
    assert store.list_messages(sid, 0, "phone-droid", None)[0]["body"] == "Is spring better?"
    with pytest.raises(store.ConnectError):
        store.list_messages(sid, 0, "phone-droid", None, lock_after_end=True)
    monkeypatch.setenv("CONNECT_LOCK_ENDED_CHATS", "1")
    assert client.get(url, params={"device": "phone-droid", "after": 0}).status_code == 410


def test_google_pay_is_android_only_and_off_by_default(client, monkeypatch):
    monkeypatch.delenv("ANDROID_GOOGLE_PAY_ENABLED", raising=False)
    assert client.get("/api/status", headers=ANDROID).json()["stripe_google_pay"] is False
    monkeypatch.setenv("ANDROID_GOOGLE_PAY_ENABLED", "1")
    assert client.get("/api/status", headers=ANDROID).json()["stripe_google_pay"] is True
    assert "stripe_google_pay" not in client.get("/api/status", headers=IOS).json()
    assert "stripe_google_pay" not in client.get("/api/status").json()
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "ios")
    assert "stripe_google_pay" not in client.get("/api/status", headers=ANDROID).json()


def test_android_web_copy_wallet_scope_wake_lock_and_google_pay():
    root = os.path.join(os.path.dirname(__file__), "..")
    connect = open(os.path.join(root, "web", "connect.js"), encoding="utf-8").read()
    html = open(os.path.join(root, "web", "index.html"), encoding="utf-8").read()
    assert "function appShellName()" in connect and "headers['X-Drishti-Shell'] = shell" in connect
    native = connect.split("function nativeShell()", 1)[1].split("function androidShell()", 1)[0]
    assert "inIosApp()" in native and "inAndroidApp()" in native
    assert "navigator.wakeLock.request('screen')" in connect
    stop = connect.split("function stop() {", 1)[1].split("function ", 1)[0]
    assert "releaseScreen()" in stop
    attach = connect.split("async function attachVoice(info)", 1)[1].split("async function ", 1)[0]
    assert "holdScreenOn()" in attach
    hold = connect.split("async function holdScreenOn()", 1)[1].split("function releaseScreen", 1)[0]
    assert "if (!androidShell()) return;" in hold
    scope = connect.split("function walletScopeNote()", 1)[1].split("function keepOpenNote", 1)[0]
    assert "if (!androidShell()) return '';" in scope
    assert "US dollars" in scope and "only for live chat or voice sessions" in scope and "Google Play" in scope
    assert connect.count("${walletScopeNote()}") == 2
    assert connect.count("${keepOpenNote()}") == 2
    assert "const wallets = {applePay: 'never', googlePay: 'never'};" in connect
    assert "if (androidShell() && !!(S.status && S.status.stripe_google_pay)) wallets.googlePay = 'auto';" in connect
    assert "applePay = " not in connect
    assert "App access notes in Play Console" in connect and "Enter the code from App Store Connect." in connect
    assert "function inAndroidApp()" in html and "sessionStorage.setItem('dr-shell', 'android')" in html
    assert "headers['X-Drishti-Shell'] = shell" in html
    me = html.split("function pageMe()", 1)[1].split("function peopleHtml", 1)[0]
    assert "(inIosApp() || inAndroidApp()) ? tr('Sign in'" in me


def test_android_shell_detection_in_the_page():
    root = os.path.join(os.path.dirname(__file__), "..")
    script = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
const src = html.split('function inIosApp()')[1].split('function onboarding()')[0];
eval('function inIosApp()' + src);
function tr(en) { return en; }
function storage() { const m = {}; return {getItem: k => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }}; }
global.window = {};
global.document = {referrer: ''};
global.sessionStorage = storage();
global.location = {search: ''};
if (appShell() !== '') process.exit(2);
global.location = {search: '?shell=android'};
if (appShell() !== 'android') process.exit(3);
global.location = {search: '#wallet'};
if (appShell() !== 'android') process.exit(4);
global.sessionStorage = storage();
if (appShell() !== '') process.exit(5);
global.document = {referrer: 'android-app://com.ikshana.drishti/'};
if (appShell() !== 'android') process.exit(6);
if (storeLine('play', 'play', 'ios', 'ios') !== 'play') process.exit(7);
global.window = {Capacitor: {getPlatform() { return 'ios'; }, isNativePlatform() { return true; }}};
global.location = {search: '?shell=android'};
if (appShell() !== 'ios') process.exit(8);
if (inAndroidApp()) process.exit(9);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(root, "web", "index.html")], capture_output=True, text=True)
    assert ran.returncode == 0, (ran.returncode, ran.stderr or ran.stdout)


def test_privacy_and_support_show_google_play_copy_in_the_android_app():
    root = os.path.join(os.path.dirname(__file__), "..")
    privacy = open(os.path.join(root, "web", "privacy.html"), encoding="utf-8").read()
    support = open(os.path.join(root, "web", "support.html"), encoding="utf-8").read()
    terms = open(os.path.join(root, "web", "terms.html"), encoding="utf-8").read()
    assert "a live chat cannot be opened again after the session ends" in privacy
    assert "Google Play purchase" in support and "not inside the Android app" in support
    assert "not inside the iPhone app" in support and "Apple In-App Purchase" in support
    assert "US dollars" in terms and "cannot buy Acharya questions" in terms
    for page in ("privacy.html", "support.html"):
        script = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
const src = html.split('function inIosApp()')[1].split('document.documentElement', 1)[0];
eval('function inIosApp()' + src);
function check(host, search, win) {
  global.location = {hostname: host, search: search};
  global.window = win;
  return useIosCopy();
}
if (!check('drishti-ios.vercel.app', '', {})) process.exit(2);
if (check('dristi-six.vercel.app', '', {})) process.exit(3);
if (check('drishti-android-staging.vercel.app', '', {})) process.exit(4);
if (check('example.com', '?shell=android', {})) process.exit(5);
if (check('example.com', '', {})) process.exit(6);
if (check('drishti.ikshana-solutions.com', '', {})) process.exit(8);
if (!check('example.com', '', {Capacitor: {getPlatform() { return 'ios'; }, isNativePlatform() { return true; }}})) process.exit(7);
"""
        ran = subprocess.run(["node", "-e", script, os.path.join(root, "web", page)], capture_output=True, text=True)
        assert ran.returncode == 0, (page, ran.returncode, ran.stderr or ran.stdout)


# ---- ratings, report visibility, and the report email --------------------------------------

def _finished(client, astro_id, token, device, key):
    fund(device, "wallet_5", "pi_" + key)
    sid = client.post("/api/connect/sessions", json={
        "device": device, "astrologer_id": astro_id, "mode": "chat", "question": "Career?", "idempotency_key": key,
    }).json()["id"]
    assert client.post("/api/connect/sessions/" + sid + "/accept", headers=auth(token)).status_code == 200
    assert client.post("/api/connect/sessions/" + sid + "/end", json={"device": device}).json()["status"] == "ended"
    return sid


def test_one_rating_per_finished_session_from_the_paying_device(client):
    astro_id, token = seed(client, rate=100)
    fund("phone-a", "wallet_5", "pi_rate_a")
    started = client.post("/api/connect/sessions", json={
        "device": "phone-a", "astrologer_id": astro_id, "mode": "chat", "question": "Career?", "idempotency_key": "rate-a",
    }).json()["id"]
    url = "/api/connect/ratings"
    # Not finished, not accepted: nothing to rate yet.
    assert client.post(url, json={"device": "phone-a", "session_id": started, "stars": 5}).status_code == 409
    assert client.post(url, json={"device": "phone-a", "session_id": "nope", "stars": 5}).status_code == 404
    client.post("/api/connect/sessions/" + started + "/accept", headers=auth(token))
    client.post("/api/connect/sessions/" + started + "/end", json={"device": "phone-a"})
    # Wrong device, bad stars, bad types.
    assert client.post(url, json={"device": "someone-else", "session_id": started, "stars": 5}).status_code == 401
    assert client.post(url, json={"device": "phone-a", "session_id": started, "stars": 0}).status_code == 422
    assert client.post(url, json={"device": "phone-a", "session_id": started, "stars": 6}).status_code == 422
    good = client.post(url, json={"device": "phone-a", "session_id": started, "stars": 4, "comment": "  kind and clear  "})
    assert good.status_code == 200 and good.json()["stars"] == 4
    again = client.post(url, json={"device": "phone-a", "session_id": started, "stars": 1})
    assert again.status_code == 409 and again.json()["detail"] == "already_rated"
    with db.connect() as con:
        rows = con.execute("select stars, comment, astrologer_id from ac_rating").fetchall()
    assert [tuple(r) for r in rows] == [(4, "kind and clear", astro_id)]


def test_a_session_that_never_started_cannot_be_rated(client):
    astro_id, token = seed(client, rate=100)
    fund("phone-b", "wallet_5", "pi_rate_b")
    sid = client.post("/api/connect/sessions", json={
        "device": "phone-b", "astrologer_id": astro_id, "mode": "chat", "question": "Career?", "idempotency_key": "rate-b",
    }).json()["id"]
    # The customer cancels while it is still ringing.
    client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone-b"})
    res = client.post("/api/connect/ratings", json={"device": "phone-b", "session_id": sid, "stars": 5})
    assert res.status_code == 409 and res.json()["detail"] == "not_ratable"


def test_comment_is_cut_to_300_characters(client):
    astro_id, token = seed(client, rate=100)
    sid = _finished(client, astro_id, token, "phone-c", "rate-c")
    assert client.post("/api/connect/ratings", json={
        "device": "phone-c", "session_id": sid, "stars": 2, "comment": "x" * 900}).status_code == 200
    with db.connect() as con:
        assert len(con.execute("select comment from ac_rating").fetchone()[0]) == 300


def test_card_shows_new_until_three_ratings_then_the_real_average(client):
    astro_id, token = seed(client, rate=100)
    stars = [5, 4, 5, 4]
    for i, value in enumerate(stars):
        sid = _finished(client, astro_id, token, "phone-r%d" % i, "rate-r%d" % i)
        assert client.post("/api/connect/ratings", json={"device": "phone-r%d" % i, "session_id": sid, "stars": value}).status_code == 200
        listing = client.get("/api/connect/astrologers", params={"device": "viewer"}).json()
        cards = listing["astrologers"] if isinstance(listing, dict) else listing
        label = cards[0]["rating_label"]
        if i < 2:
            assert label == "New", (i, label)
        elif i == 2:
            assert label == "4.7 ★ (3)", label
        else:
            assert label == "4.5 ★ (4)", label
    assert cards[0]["rating_count"] == 4 and cards[0]["rating_avg"] == 4.5
    # The old column is left alone.
    with db.connect() as con:
        assert con.execute("select rating_tenths from ac_astrologer where id=?", (astro_id,)).fetchone()[0] == 0


def test_rating_label_rounds_half_up_with_integers():
    assert store.rating_text(2, 10) == "New"
    assert store.rating_text(3, 14) == "4.7 ★ (3)"
    assert store.rating_text(8, 37) == "4.6 ★ (8)"
    assert store.rating_text(4, 17) == "4.3 ★ (4)"


def test_account_deletion_anonymizes_ratings_like_reports(client):
    astro_id, token = seed(client, rate=100)
    sid = _finished(client, astro_id, token, "phone-del", "rate-del")
    client.post("/api/connect/ratings", json={"device": "phone-del", "session_id": sid, "stars": 1, "comment": "bad"})
    client.post("/api/connect/report", json={"device": "phone-del", "astrologer_id": astro_id, "session_id": sid, "reason": "Scam or payment"})
    assert client.post("/api/connect/account/delete", json={"device": "phone-del"}).status_code == 200
    with db.connect() as con:
        assert con.execute("select count(*) from ac_rating where device='phone-del'").fetchone()[0] == 0
        assert con.execute("select count(*) from ac_rating where device=''").fetchone()[0] == 1
        assert con.execute("select count(*) from ac_report where device=''").fetchone()[0] == 1


def test_admin_sees_reports_newest_first_and_can_mark_them_reviewed(client):
    astro_id, token = seed(client, rate=100)
    admin = auth("admin-test-token")
    assert client.get("/api/connect/admin/reports").status_code == 401
    assert client.get("/api/connect/admin/ratings").status_code == 401
    assert client.post("/api/connect/admin/reports/x", json={"reviewed": True}).status_code == 401
    first = client.post("/api/connect/report", json={"device": "d1", "astrologer_id": astro_id, "session_id": "s1", "reason": "Harassment"}).json()["id"]
    time.sleep(0.01)
    second = client.post("/api/connect/report", json={"device": "d2", "astrologer_id": astro_id, "session_id": "s2", "reason": "Scam or payment"}).json()["id"]
    with db.connect() as con:
        con.execute("update ac_report set created='2026-12-01T00:00:00+00:00' where id=?", (first,))
        con.execute("update ac_report set created='2026-12-02T00:00:00+00:00' where id=?", (second,))
    reports = client.get("/api/connect/admin/reports", headers=admin).json()["reports"]
    assert [r["id"] for r in reports] == [second, first]
    assert reports[0]["astrologer_name"] == "Meera Sharma" and reports[0]["reason"] == "Scam or payment"
    assert reports[0]["session_id"] == "s2" and reports[0]["reviewed"] is False
    assert "device" not in reports[0]
    done = client.post("/api/connect/admin/reports/" + second, headers=admin, json={"reviewed": True})
    assert done.status_code == 200 and done.json()["reviewed"] is True
    assert client.get("/api/connect/admin/reports", headers=admin).json()["reports"][0]["reviewed"] is True
    undone = client.post("/api/connect/admin/reports/" + second, headers=admin, json={"reviewed": False})
    assert undone.json()["reviewed"] is False
    assert client.post("/api/connect/admin/reports/missing", headers=admin, json={"reviewed": True}).status_code == 404


def test_admin_sees_rating_summary_and_low_ratings_with_comments(client):
    astro_id, token = seed(client, rate=100)
    admin = auth("admin-test-token")
    for i, (value, note) in enumerate([(1, "rude"), (2, "too slow"), (5, "great")]):
        sid = _finished(client, astro_id, token, "phone-s%d" % i, "rate-s%d" % i)
        assert client.post("/api/connect/ratings", json={"device": "phone-s%d" % i, "session_id": sid, "stars": value, "comment": note}).status_code == 200
    data = client.get("/api/connect/admin/ratings", headers=admin).json()
    assert data["summary"] == [{"astrologer_id": astro_id, "astrologer_name": "Meera Sharma", "count": 3, "average": "2.7", "label": "2.7 ★ (3)"}]
    assert sorted((r["stars"], r["comment"]) for r in data["low"]) == [(1, "rude"), (2, "too slow")]
    cards = client.get("/api/connect/admin/astrologers", headers=admin).json()["astrologers"]
    assert cards[0]["rating_label"] == "2.7 ★ (3)"


def test_older_database_gets_the_new_table_and_column_without_losing_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "old2.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import sqlite3
    raw = sqlite3.connect(tmp_path / "old2.db")
    raw.execute("create table ac_report(id text primary key, device text not null, astrologer_id text not null, session_id text, reason text not null, created text not null)")
    raw.execute("insert into ac_report values('rep_old','d','a','s','Harassment','2026-11-30T00:00:00+00:00')")
    raw.commit()
    raw.close()
    with db.connect() as con:
        store.ensure(con)
        store.ensure(con)  # safe to run again, as every request does
        cols = [r[1] for r in con.execute("pragma table_info(ac_report)").fetchall()]
        old = con.execute("select id, reason, reviewed from ac_report").fetchall()
        tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'").fetchall()]
    assert "reviewed" in cols and "ac_rating" in tables
    assert [tuple(r) for r in old] == [("rep_old", "Harassment", 0)]
    # Code from the other branch still writes reports with the old column list.
    with db.connect() as con:
        con.execute("insert into ac_report(id, device, astrologer_id, session_id, reason, created) values('rep_new','d','a','s','Scam','2026-12-01T00:00:00+00:00')")


class _FakeSMTP:
    sent = []
    fail = False
    created_with = []

    def __init__(self, host, port, timeout=None):
        if _FakeSMTP.fail:
            raise OSError("smtp down")
        _FakeSMTP.created_with.append((host, port, timeout))
        self.logged_in = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        self.logged_in = (user, password)
        _FakeSMTP.sent.append(("login", user))

    def send_message(self, msg):
        _FakeSMTP.sent.append(("mail", msg))


def _smtp(monkeypatch, fail=False):
    import alerts
    _FakeSMTP.sent = []
    _FakeSMTP.created_with = []
    _FakeSMTP.fail = fail
    monkeypatch.setattr(alerts.smtplib, "SMTP", _FakeSMTP)
    for name in ("ALERT_SMTP_HOST", "ALERT_SMTP_PORT", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "ALERT_SMTP_FROM",
                 "ALERT_EMAIL_TO", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM"):
        monkeypatch.delenv(name, raising=False)


def test_report_sends_one_email_to_the_support_inbox(client, monkeypatch):
    _smtp(monkeypatch)
    astro_id, token = seed(client, rate=100)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("ALERT_SMTP_USER", "sender@example.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "app-password-123")
    res = client.post("/api/connect/report", json={
        "device": "device-abcdef123456", "astrologer_id": astro_id, "session_id": "ses_1", "reason": "Sexual content"})
    assert res.status_code == 200
    mails = [m for kind, m in _FakeSMTP.sent if kind == "mail"]
    assert len(mails) == 1
    msg = mails[0]
    assert msg["To"] == "info@ikshana-solutions.com" and msg["From"] == "sender@example.com"
    assert "Meera Sharma" in msg["Subject"]
    body = msg.get_content()
    assert "Sexual content" in body and "ses_1" in body and res.json()["id"] in body
    assert "device-abcdef123456" not in body and "app-password-123" not in body
    assert _FakeSMTP.created_with == [("smtp.gmail.com", 587, 6)]
    assert ("login", "sender@example.com") in _FakeSMTP.sent


def test_report_email_can_go_elsewhere_and_falls_back_to_the_sign_in_smtp_vars(client, monkeypatch):
    _smtp(monkeypatch)
    astro_id, token = seed(client, rate=100)
    monkeypatch.setenv("SMTP_HOST", "mail.example.com")
    monkeypatch.setenv("SMTP_PORT", "25")
    monkeypatch.setenv("ALERT_EMAIL_TO", "owner@example.com")
    assert client.post("/api/connect/report", json={"device": "d", "astrologer_id": astro_id, "reason": "Harassment"}).status_code == 200
    mails = [m for kind, m in _FakeSMTP.sent if kind == "mail"]
    assert len(mails) == 1 and mails[0]["To"] == "owner@example.com"
    assert _FakeSMTP.created_with == [("mail.example.com", 25, 6)]


def test_report_without_smtp_settings_sends_nothing_and_still_saves(client, monkeypatch):
    _smtp(monkeypatch)
    astro_id, token = seed(client, rate=100)
    res = client.post("/api/connect/report", json={"device": "d", "astrologer_id": astro_id, "reason": "Harassment"})
    assert res.status_code == 200
    assert _FakeSMTP.sent == [] and _FakeSMTP.created_with == []
    assert len(client.get("/api/connect/admin/reports", headers=auth("admin-test-token")).json()["reports"]) == 1


def test_a_broken_mail_server_never_fails_the_report(client, monkeypatch, caplog):
    _smtp(monkeypatch, fail=True)
    astro_id, token = seed(client, rate=100)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "secret-should-not-be-logged")
    res = client.post("/api/connect/report", json={"device": "d", "astrologer_id": astro_id, "reason": "Harassment"})
    assert res.status_code == 200
    assert len(client.get("/api/connect/admin/reports", headers=auth("admin-test-token")).json()["reports"]) == 1
    assert "secret-should-not-be-logged" not in caplog.text


def test_a_hanging_mail_server_cannot_hold_the_report_for_long(client, monkeypatch):
    import alerts
    _smtp(monkeypatch)
    astro_id, token = seed(client, rate=100)
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setattr(alerts, "WAIT_LIMIT", 0.3)
    monkeypatch.setattr(alerts, "_deliver", lambda subject, body: time.sleep(3))
    started = time.time()
    assert client.post("/api/connect/report", json={"device": "d", "astrologer_id": astro_id, "reason": "Harassment"}).status_code == 200
    assert time.time() - started < 2


def test_rating_sheet_and_admin_lists_are_in_the_page_with_both_languages():
    root = os.path.join(os.path.dirname(__file__), "..")
    connect = open(os.path.join(root, "web", "connect.js"), encoding="utf-8").read()
    for needle in ("function openRating", "function ratable", "/api/connect/ratings", "function adminReportsHtml",
                   "function adminRatingsHtml", "/api/connect/admin/reports", "'आपका सत्र कैसा रहा?'", "'छोड़ें'",
                   "finish({rate: false})", "maxlength=\"300\""):
        assert needle in connect, needle
    html = open(os.path.join(root, "web", "index.html"), encoding="utf-8").read()
    assert ".connect-stars" in html


def test_admin_lists_escape_what_customers_typed_and_rating_rules_hold():
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const tr = (en, hi) => en;
const DEVICE = 'me';
function grab(name) {
  const start = src.indexOf('  function ' + name + '(');
  if (start < 0) process.exit(2);
  let depth = 0, i = src.indexOf('{', start);
  for (let j = i; j < src.length; j++) {
    if (src[j] === '{') depth++;
    if (src[j] === '}' && --depth === 0) return src.slice(start, j + 1);
  }
  process.exit(3);
}
eval(['adminWhen', 'adminReportsHtml', 'adminRatingsHtml', 'ratable'].map(grab).join('\n') + '\nglobalThis.t = {adminReportsHtml, adminRatingsHtml, ratable};');
const bad = '<img src=x onerror=alert(1)>';
const html = t.adminReportsHtml([{id: 'r1', astrologer_name: bad, astrologer_id: 'a', reason: bad, session_id: bad, created: '2026-12-01T10:00:00+00:00', reviewed: false}])
  + t.adminRatingsHtml({summary: [{astrologer_name: bad, average: '2.0', count: 3}], low: [{astrologer_name: 'A', stars: 1, comment: bad, session_id: 's', created: '2026-12-01T10:00:00+00:00'}]});
if (html.indexOf('<img') >= 0) process.exit(4);
if (html.indexOf('data-review="r1"') < 0 || html.indexOf('Mark as reviewed') < 0) process.exit(5);
const done = {status: 'ended', started_at: '2026-12-01T10:00:00+00:00', demo: false, end_reason: 'ended', device: 'me', astrologer_id: 'a'};
if (!t.ratable(done)) process.exit(6);
if (t.ratable({...done, started_at: null})) process.exit(7);
if (t.ratable({...done, end_reason: 'unanswered'})) process.exit(8);
if (t.ratable({...done, demo: true})) process.exit(9);
if (t.ratable({...done, device: 'other'})) process.exit(10);
if (t.ratable({...done, status: 'active'})) process.exit(11);
"""
    root = os.path.join(os.path.dirname(__file__), "..")
    ran = subprocess.run(["node", "-e", script, os.path.join(root, "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, (ran.returncode, ran.stderr or ran.stdout)


# ------------------------------------------------ standalone web sign-up ----
JOIN_APPLICATION = {
    "email": "join@example.com", "password": "correct-horse", "name": "Join Devi",
    "specialties": ["career"], "languages": ["Hindi"], "years": 6, "bio": "Timing.", "rate_cents": 150,
}


def test_join_page_is_served_as_a_standalone_page(client):
    for path in ("/join", "/join.html"):
        res = client.get(path)
        assert res.status_code == 200, path
        assert "text/html" in res.headers["content-type"]
        assert 'id="joinForm"' in res.text and "/api/connect/apply" in res.text
        assert "X-Drishti-Shell" not in res.text and "connect.js" not in res.text
        assert "under review" in res.text
    # The app shell does not advertise sign-up. The one allowed link is the approved astrologer who has
    # no plan yet: the app sends them to the website to start the free trial (the plan is sold on the web only).
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    assert "/join" not in open(os.path.join(root, "index.html"), encoding="utf-8").read()
    connect = open(os.path.join(root, "connect.js"), encoding="utf-8").read()
    assert connect.count("/join") == (
        connect.count("https://dristi-six.vercel.app/join?signin=1")
        + connect.count("standalone /join page")
        + connect.count("https://drishti.ikshana-solutions.com/join")
    )
    assert "https://dristi-six.vercel.app/join?signin=1" in connect


def test_web_sign_up_works_when_platforms_is_android_only(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    # Customers browsing the website still do not see live astrologers.
    assert client.get("/api/status").json()["astrologer_connect"] is False
    blocked = client.get("/api/connect/astrologers", params={"device": "d"})
    assert blocked.status_code == 404 and blocked.json()["detail"] == "connect_disabled"
    assert client.get("/api/connect/astro/live").status_code == 404
    # The standalone web page can apply once it has an invite. Without one, sign-up is closed.
    closed = client.post("/api/connect/apply", json=JOIN_APPLICATION)
    assert closed.status_code == 403 and closed.json()["detail"] == "invite_required"
    created = apply_invited(client, JOIN_APPLICATION)
    assert created.status_code == 200, created.text
    assert created.json()["status"] == "pending"
    # The Android app still cannot register.
    refused = client.post("/api/connect/apply", headers=ANDROID, json={**JOIN_APPLICATION, "email": "droid-join@example.com"})
    assert refused.status_code == 403 and refused.json()["detail"] == "signup_not_in_app"
    # iOS stays limited by the platform list.
    assert client.post("/api/connect/apply", headers=IOS, json={**JOIN_APPLICATION, "email": "ios-join@example.com"}).status_code == 404


def test_web_sign_up_still_needs_the_feature_on(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    monkeypatch.delenv("ASTROLOGER_CONNECT_ENABLED", raising=False)
    assert client.post("/api/connect/apply", json=JOIN_APPLICATION).status_code == 404


# ----------------------------------- /join sign-in and plan from a browser ----
def _browser_apply_and_approve(client, email="join@example.com"):
    created = apply_invited(client, {**JOIN_APPLICATION, "email": email})
    assert created.status_code == 200, created.text
    astro_id = created.json()["id"]
    return astro_id


def test_browser_can_sign_in_and_manage_the_plan_when_platforms_is_android(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_join")
    monkeypatch.setenv("STRIPE_PRICE_PROVIDER_MONTHLY", "price_month")
    monkeypatch.setenv("STRIPE_PRICE_PROVIDER_YEARLY", "price_year")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://dristi-six.vercel.app")
    seen = {}
    monkeypatch.setattr(connect_stripe, "create_customer", lambda *a, **k: {"id": "cus_join"})

    def checkout(secret, price, customer, success, cancel, astro_id, trial_days):
        seen["checkout"] = (price, customer, success, cancel, trial_days)
        return {"url": "https://checkout.stripe.test/c"}

    def portal(secret, customer, return_url):
        seen["portal"] = (customer, return_url)
        return {"url": "https://billing.stripe.test/p"}

    monkeypatch.setattr(connect_stripe, "create_checkout", checkout)
    monkeypatch.setattr(connect_stripe, "create_portal", portal)

    astro_id = _browser_apply_and_approve(client)
    login = client.post("/api/connect/astro/login", json={"email": "join@example.com", "password": "correct-horse"})
    assert login.status_code == 200 and login.json()["must_change"] is False
    token = login.json()["token"]
    me = client.get("/api/connect/astro/me", headers=auth(token))
    assert me.status_code == 200
    body = me.json()
    assert body["status"] == "pending" and body["plan_status"] == "none" and body["trial_used"] is False
    assert body["has_billing_account"] is False and body["plans"]["provider_trial_days"] == 90
    assert body["plans"]["provider_monthly_label"] == "$9.99"
    # Not approved yet: cannot go online.
    assert client.post("/api/connect/astro/online", headers=auth(token), json={"online": True}).status_code == 403
    assert client.post("/api/connect/admin/astrologers/" + astro_id, headers=auth("admin-test-token"), json={"action": "approve"}).status_code == 200
    # No plan yet: cannot go online.
    no_plan = client.post("/api/connect/astro/online", headers=auth(token), json={"online": True})
    assert no_plan.status_code == 402 and no_plan.json()["detail"] == "plan_required"
    trial = client.post("/api/connect/astro/trial", headers=auth(token))
    assert trial.status_code == 200 and trial.json()["plan_status"] == "trialing"
    assert client.post("/api/connect/astro/trial", headers=auth(token)).status_code == 409
    assert client.post("/api/connect/astro/online", headers=auth(token), json={"online": True}).json() == {"online": True}
    me = client.get("/api/connect/astro/me", headers=auth(token)).json()
    assert me["online"] is True and me["plan_status"] == "trialing" and me["renews_at"] and me["trial_used"] is True
    # Checkout and the billing portal return to /join when asked, and to /#astro otherwise.
    plan = client.post("/api/connect/astro/plan", params={"return_to": "join"}, headers=auth(token), json={"interval": "month"})
    assert plan.status_code == 200 and plan.json()["url"] == "https://checkout.stripe.test/c"
    assert seen["checkout"][2:4] == ("https://dristi-six.vercel.app/join?checkout=done", "https://dristi-six.vercel.app/join")
    portal_res = client.post("/api/connect/astro/portal", params={"return_to": "join"}, headers=auth(token), json={})
    assert portal_res.status_code == 200 and seen["portal"] == ("cus_join", "https://dristi-six.vercel.app/join")
    client.post("/api/connect/astro/plan", headers=auth(token), json={"interval": "year"})
    assert seen["checkout"][2:4] == ("https://dristi-six.vercel.app/#astro", "https://dristi-six.vercel.app/#astro")
    assert client.post("/api/connect/astro/plan", params={"return_to": "elsewhere"}, headers=auth(token), json={"interval": "month"}).status_code == 422


def test_browser_forced_password_change_works_when_platforms_is_android(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    astro_id = _browser_apply_and_approve(client)
    reset = client.post("/api/connect/admin/astrologers/" + astro_id + "/reset-password", headers=auth("admin-test-token")).json()
    login = client.post("/api/connect/astro/login", json={"email": "join@example.com", "password": reset["temporary_password"]})
    assert login.status_code == 200 and login.json()["must_change"] is True
    token = login.json()["token"]
    blocked = client.get("/api/connect/astro/me", headers=auth(token))
    assert blocked.status_code == 409 and blocked.json()["detail"] == "must_change"
    assert client.post("/api/connect/astro/password", headers=auth(token), json={"password": "short"}).status_code == 400
    assert client.post("/api/connect/astro/password", headers=auth(token), json={"password": "a-new-password"}).status_code == 200
    assert client.get("/api/connect/astro/me", headers=auth(token)).status_code == 200


def test_browser_still_cannot_reach_customer_or_other_astrologer_endpoints(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    _browser_apply_and_approve(client)
    token = client.post("/api/connect/astro/login", json={"email": "join@example.com", "password": "correct-horse"}).json()["token"]
    gets = ["/api/connect/astrologers?device=d", "/api/connect/wallet?device=d", "/api/connect/astro/live", "/api/connect/astro/earnings",
            "/api/connect/astro/incoming", "/api/connect/sessions/x", "/api/connect/sessions/x/messages?device=d&after=0"]
    posts = ["/api/connect/quote", "/api/connect/sessions", "/api/connect/wallet/intent", "/api/connect/wallet/confirm",
             "/api/connect/demo/unlock", "/api/connect/demo/credit", "/api/connect/report", "/api/connect/ratings",
             "/api/connect/block", "/api/connect/account/delete", "/api/connect/astro/delete", "/api/connect/astro/rate",
             "/api/connect/astro/payout", "/api/connect/astro/stripe", "/api/connect/sessions/x/accept",
             "/api/connect/sessions/x/messages", "/api/connect/sessions/x/end"]
    for path in gets:
        res = client.get(path, headers=auth(token))
        assert res.status_code == 404 and res.json()["detail"] == "connect_disabled", path
    for path in posts:
        res = client.post(path, headers=auth(token), json={})
        assert res.status_code == 404 and res.json()["detail"] == "connect_disabled", path
    assert client.get("/api/status").json()["astrologer_connect"] is False


def test_app_shells_behave_as_before_with_the_join_page_endpoints(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_shell")
    monkeypatch.setenv("STRIPE_PRICE_PROVIDER_MONTHLY", "price_month")
    monkeypatch.setenv("APP_PUBLIC_URL", "https://dristi-six.vercel.app")

    def explode(*_args, **_kwargs):
        raise AssertionError("stripe")

    monkeypatch.setattr(connect_stripe, "create_checkout", explode)
    monkeypatch.setattr(connect_stripe, "create_portal", explode)
    _browser_apply_and_approve(client)
    creds = {"email": "join@example.com", "password": "correct-horse"}
    # iOS is not on the list: still turned away. Android is on the list: signs in.
    assert client.post("/api/connect/astro/login", headers=IOS, json=creds).status_code == 404
    assert client.post("/api/connect/apply", headers=IOS, json={**JOIN_APPLICATION, "email": "i@example.com"}).status_code == 404
    login = client.post("/api/connect/astro/login", headers=ANDROID, json=creds)
    assert login.status_code == 200
    shell = {**auth(login.json()["token"]), **ANDROID}
    assert client.get("/api/connect/astro/me", headers=shell).status_code == 200
    for path, body in (("/api/connect/astro/trial", {}), ("/api/connect/astro/plan", {"interval": "month"}), ("/api/connect/astro/portal", {})):
        for params in ({}, {"return_to": "join"}):
            res = client.post(path, params=params, headers=shell, json=body)
            assert res.status_code == 403 and res.json()["detail"] == "plan_not_in_app", path
    assert client.post("/api/connect/apply", headers=ANDROID, json={**JOIN_APPLICATION, "email": "a@example.com"}).status_code == 403
    assert client.get("/api/status", headers=ANDROID).json()["astrologer_connect"] is True
    assert client.get("/api/connect/astrologers", params={"device": "d"}, headers=ANDROID).status_code == 200
    # With no platform list the iOS app is also refused the plan endpoints.
    monkeypatch.delenv("ASTROLOGER_CONNECT_PLATFORMS")
    ios_login = client.post("/api/connect/astro/login", headers=IOS, json=creds)
    ios = {**auth(ios_login.json()["token"]), **IOS}
    assert client.post("/api/connect/astro/plan", params={"return_to": "join"}, headers=ios, json={"interval": "month"}).status_code == 403


def test_join_page_markup_has_sign_in_and_plan_and_a_closed_script(client):
    page = client.get("/join").text
    close = "<" + "/script>"
    assert page.count("<script>") == 1 and page.count(close) == page.count("<script") == 2 and "<\\/" + "script>" not in page
    assert '<script src="/hours-editor.js?v=' in page and "/api/connect/astro/hours" in page
    for needle in ("Already applied? Sign in", "/api/connect/astro/login", "/api/connect/astro/me", "/api/connect/astro/trial",
                   "/api/connect/astro/plan?return_to=join", "/api/connect/astro/portal?return_to=join",
                   "/api/connect/astro/online", "/api/connect/astro/password", "We'll email you once you're approved"):
        assert needle in page, needle


# ---------------------------------------------------- admin page on the web ----
ADMIN_TOKEN_HEADER = {"Authorization": "Bearer admin-test-token"}


def test_admin_endpoints_work_from_a_browser_when_platforms_is_android(client, monkeypatch):
    monkeypatch.setenv("ASTROLOGER_CONNECT_PLATFORMS", "android")
    assert client.get("/api/status").json()["astrologer_connect"] is False
    for path in ("/api/connect/admin/astrologers", "/api/connect/admin/reports", "/api/connect/admin/ratings"):
        assert client.get(path, headers=ADMIN_TOKEN_HEADER).status_code == 200, path
        assert client.get(path).status_code == 401, path
    created = apply_invited(client, {
        "email": "admin-web@example.com", "password": "correct-horse", "name": "Admin Web", "rate_cents": 100,
    })
    astro_id = created.json()["id"]
    decided = client.post("/api/connect/admin/astrologers/" + astro_id, headers=ADMIN_TOKEN_HEADER, json={"action": "approve"})
    assert decided.status_code == 200 and decided.json()["status"] == "approved"
    # Customer endpoints stay gated for the browser.
    assert client.get("/api/connect/astrologers", params={"device": "d"}).status_code == 404


def test_admin_page_does_not_depend_on_the_platform_flag_in_the_browser():
    root = os.path.join(os.path.dirname(__file__), "..", "web")
    connect = open(os.path.join(root, "connect.js"), encoding="utf-8").read()
    admin = connect.split("async function renderAdmin()", 1)[1].split("function rememberAstro", 1)[0]
    assert "if (!on())" not in admin
    # The first render of the page runs before connect.js loads, so connect.js renders the admin view itself.
    tail = connect.rsplit("window.addEventListener('hashchange'", 1)[1]
    assert "if (location.hash === '#admin' && typeof render === 'function') render();" in tail
    assert "id=\"adminLogin\"" in admin
    for path in ("/api/connect/admin/astrologers", "/api/connect/admin/reports", "/api/connect/admin/ratings"):
        assert path in admin, path


def test_clean_admin_url_redirects_to_the_admin_view(client):
    res = client.get("/admin", follow_redirects=False)
    assert res.status_code in (302, 307) and res.headers["location"] == "/#admin"
    res = client.get("/admin")
    assert res.status_code == 200 and "<html" in res.text.lower()
