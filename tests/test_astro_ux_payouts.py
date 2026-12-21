"""Tests for astrologer call persistence, login persistence, Kundli overlay, UX polish, and Monday payout grouping."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import connect_store as store


def test_next_payout_groups_multiple_same_week_sessions_by_monday(monkeypatch):
    # Monday Dec 21, 2026: three sessions seconds/microseconds apart all become available Mon Dec 28, 2026.
    monkeypatch.setattr(store, "now", lambda: datetime(2026, 12, 21, 18, 0, 0, tzinfo=timezone.utc))
    sessions = [
        {"astro_cents": 314, "paid": False, "available_at": "2026-12-28T10:15:01.111111+00:00"},
        {"astro_cents": 2850, "paid": False, "available_at": "2026-12-28T14:22:09.222222+00:00"},
        {"astro_cents": 357, "paid": False, "available_at": "2026-12-28T16:40:55.333333+00:00"},
        # A later-week session (available Wed Dec 30 -> paid Mon Jan 4) should NOT be lumped into Dec 28.
        {"astro_cents": 500, "paid": False, "available_at": "2026-12-30T09:00:00.000000+00:00"},
        # An already-paid session should be excluded.
        {"astro_cents": 999, "paid": True, "available_at": "2026-12-28T08:00:00.000000+00:00"},
    ]
    out = store._next_payout(sessions)
    assert out["next_payout_at"] == "2026-12-28T12:00:00+00:00"
    assert out["next_payout_cents"] == 314 + 2850 + 357
    assert out["next_payout_label"] == "$35.21"


def test_next_payout_rolls_past_due_unpaid_into_upcoming_monday(monkeypatch):
    # On Wed Dec 23, an older unpaid session (available Dec 18) plus a Dec 26 session both pay on Mon Dec 28.
    monkeypatch.setattr(store, "now", lambda: datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc))
    sessions = [
        {"astro_cents": 75, "paid": False, "available_at": "2026-12-18T10:00:00+00:00"},
        {"astro_cents": 425, "paid": False, "available_at": "2026-12-26T10:00:00+00:00"},
    ]
    out = store._next_payout(sessions)
    assert out["next_payout_at"] == "2026-12-28T12:00:00+00:00"
    assert out["next_payout_cents"] == 500
    assert out["next_payout_label"] == "$5.00"


def test_heartbeat_timeout_has_background_grace_buffer(tmp_path, monkeypatch):
    db_file = tmp_path / "grace.db"
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DRISHTI_DB", str(db_file))
    base = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: base)

    assert store.HEARTBEAT_TIMEOUT_SECONDS >= 80
    import db
    astro_id = "astro_grace_test"
    with db.connect() as con:
        store.ensure(con)
        con.execute(
            """insert into ac_astrologer(id, email, password_hash, name, specialties, languages, years, bio, rate_cents, status, online, plan_status, trial_ends, created)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (astro_id, "grace@example.com", store.hash_password("password123"), "Grace Test",
             '["Vedic"]', '["English"]', 5, "Bio", 100, "approved", 1, "trialing",
             (base + timedelta(days=90)).isoformat(), base.isoformat()),
        )
    store.credit_topup("dev1", "stripe", "wallet_5", "pi_grace")
    sess = store.start_session("dev1", astro_id, "call", "Test", None, "idem_grace")
    store.accept_session(sess["id"], astro_id)

    # At +65s (past old 50s timeout, inside new 90s grace), session stays active when user heartbeats.
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=65))
    mid = store.heartbeat(sess["id"], "user", "dev1", None)
    assert mid["status"] == "active"

    # At +95s (past 90s grace), missing astrologer heartbeat ends session as astro_left.
    monkeypatch.setattr(store, "now", lambda: base + timedelta(seconds=95))
    ended = store.heartbeat(sess["id"], "user", "dev1", None)
    assert ended["status"] == "ended"
    assert ended["end_reason"] == "astro_left"


def test_frontend_js_syntax_and_key_features(tmp_path):
    connect_js = open(os.path.join(ROOT, "web", "connect.js"), encoding="utf-8").read()
    index_html = open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8").read()
    join_html = open(os.path.join(ROOT, "web", "join.html"), encoding="utf-8").read()

    # Syntax check web/connect.js
    res = subprocess.run(["node", "--check", os.path.join(ROOT, "web", "connect.js")], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    # Syntax check inline <script> blocks in web/index.html and web/join.html
    for name, html in [("index.html", index_html), ("join.html", join_html)]:
        scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
        assert scripts, f"no inline scripts in {name}"
        for i, block in enumerate(scripts):
            js_file = tmp_path / f"{name}_{i}.js"
            js_file.write_text(block, encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
            assert chk.returncode == 0, f"{name} script #{i}: {chk.stderr}"

    # Verify key Phase 1 & Phase 2 features
    assert "localStorage.getItem(ASTRO_TOKEN_KEY)" in connect_js
    assert "localStorage.getItem(TOKEN_KEY)" in join_html
    assert "astroCallDock" in connect_js
    assert "returnCallBar" in connect_js
    assert "openClientKundli" in connect_js
    assert "loadAstroTodayCard" in connect_js
    assert "astroSignOut" in connect_js
    assert "if (!voiceDebugOn) return;" in connect_js
    assert "minimizeUserCall" in index_html


# ---------------------------------------------------------------- admin Pay now

def _paynow_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "paynow.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.setenv("PAYPAL_ENV", "sandbox")
    monkeypatch.setenv("PAYPAL_CLIENT_ID", "test-id")
    monkeypatch.setenv("PAYPAL_CLIENT_SECRET", "test-secret")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    sys.path.insert(0, os.path.join(ROOT, "server"))
    import app
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def _seed_astro_with_held_earnings(astro_id="astro_pay", method="paypal", amounts=(314, 2850, 357)):
    import db
    base = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)
    with db.connect() as con:
        store.ensure(con)
        con.execute(
            """insert into ac_astrologer(id, email, password_hash, name, specialties, languages, years, bio, rate_cents, status, online, plan_status, trial_ends, created)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (astro_id, astro_id + "@example.com", store.hash_password("password123"), "Sheela Test",
             '["Vedic"]', '["English"]', 5, "Bio", 100, "approved", 1, "trialing",
             (base + timedelta(days=90)).isoformat(), base.isoformat()),
        )
        if method == "paypal":
            con.execute("update ac_astrologer set payout_method='paypal', paypal_email=? where id=?", ("sheela@example.com", astro_id))
        for i, cents in enumerate(amounts):
            # Earned Monday Dec 21; held until Monday Dec 28 (inside the 7-day hold).
            con.execute(
                "insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at, payout_id) values(?,?,?,?,?,?,null)",
                (f"sess_{astro_id}_{i}", astro_id, cents, 0, 0, (base + timedelta(days=7, seconds=i)).isoformat()),
            )
    return astro_id


def _earnings(astro_id):
    import db
    with db.connect() as con:
        return con.execute("select session_id, payout_id from ac_earning where astrologer_id=? order by session_id", (astro_id,)).fetchall()


def _count(sql, params=()):
    import db
    with db.connect() as con:
        store.ensure(con)
        return con.execute(sql, params).fetchone()[0]


ADMIN = {"Authorization": "Bearer admin-test-token"}


def test_admin_list_shows_unpaid_balance_and_method(tmp_path, monkeypatch):
    client = _paynow_client(tmp_path, monkeypatch)
    astro_id = _seed_astro_with_held_earnings()
    rows = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    row = next(r for r in rows if r["id"] == astro_id)
    assert row["unpaid_cents"] == 3521
    assert row["unpaid_label"] == "$35.21"
    assert row["payout_method"] == "paypal"
    assert row["payout_ready"] is True


def test_pay_now_requires_admin(tmp_path, monkeypatch):
    import connect_paypal
    client = _paynow_client(tmp_path, monkeypatch)
    astro_id = _seed_astro_with_held_earnings()
    calls = []
    monkeypatch.setattr(connect_paypal, "send_payout", lambda *a, **k: calls.append(a) or {"batch_id": "X"})
    assert client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now").status_code == 401
    assert client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert calls == []


def test_pay_now_pays_held_earnings_and_monday_cron_does_not_repay(tmp_path, monkeypatch):
    import connect_paypal
    client = _paynow_client(tmp_path, monkeypatch)
    astro_id = _seed_astro_with_held_earnings()
    calls = []

    def fake_send(email, cents, batch):
        calls.append((email, cents, batch))
        return {"batch_id": "PPBATCH123"}

    monkeypatch.setattr(connect_paypal, "send_payout", fake_send)
    # Before the hold ends, Monday's cron sees nothing for this astrologer.
    assert [c for c in store.payout_candidates(datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)) if c["astrologer_id"] == astro_id] == []

    res = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert res.status_code == 200, res.text
    got = res.json()
    assert got["amount_cents"] == 3521 and got["amount_label"] == "$35.21"
    assert got["method"] == "paypal" and got["external_id"] == "PPBATCH123" and got["count"] == 3
    assert got["id"].startswith("paynow-" + astro_id + "-")
    assert len(calls) == 1 and calls[0][0] == "sheela@example.com" and calls[0][1] == 3521
    assert calls[0][2] == got["id"]  # unique sender batch id, never the ISO-week id

    assert all(p == got["id"] for _, p in _earnings(astro_id))
    assert _count("select count(*) from ac_payout where id=? and status='paid' and paypal_batch='PPBATCH123'", (got["id"],)) == 1
    assert _count("select count(*) from ac_ledger where tx_id=?", ("payout-" + got["id"],)) == 2  # debit payable + credit cash

    # (b) Monday's cron, even after the 7-day hold ends, finds nothing: no double payout.
    for when in (datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc), datetime(2027, 1, 11, 12, 0, tzinfo=timezone.utc)):
        assert [c for c in store.payout_candidates(when) if c["astrologer_id"] == astro_id] == []
    listed = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    assert next(r for r in listed if r["id"] == astro_id)["unpaid_cents"] == 0

    # (c) Second click: clean error, PayPal not called again.
    again = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert again.status_code == 400
    assert again.json()["detail"]["error"] == "nothing_to_pay"
    assert len(calls) == 1


def test_pay_now_failure_leaves_earnings_unpaid(tmp_path, monkeypatch):
    import connect_paypal
    client = _paynow_client(tmp_path, monkeypatch)
    astro_id = _seed_astro_with_held_earnings()

    def boom(*a, **k):
        raise connect_paypal.PayPalError("paypal_rejected")

    monkeypatch.setattr(connect_paypal, "send_payout", boom)
    res = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert res.status_code == 502
    assert res.json()["detail"]["error"] == "payout_failed"
    assert all(p is None for _, p in _earnings(astro_id))
    assert _count("select count(*) from ac_payout where astrologer_id=?", (astro_id,)) == 0
    # Still payable later by Monday's cron once the hold ends.
    later = [c for c in store.payout_candidates(datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)) if c["astrologer_id"] == astro_id]
    assert len(later) == 1 and later[0]["amount_cents"] == 3521


def test_pay_now_rejects_under_one_dollar_and_missing_method(tmp_path, monkeypatch):
    import connect_paypal
    client = _paynow_client(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(connect_paypal, "send_payout", lambda *a, **k: calls.append(a) or {"batch_id": "X"})
    small = _seed_astro_with_held_earnings("astro_small", amounts=(50,))
    r1 = client.post(f"/api/connect/admin/astrologers/{small}/payout-now", headers=ADMIN)
    assert r1.status_code == 400 and r1.json()["detail"]["error"] == "nothing_to_pay"
    nomethod = _seed_astro_with_held_earnings("astro_nomethod", method="")
    r2 = client.post(f"/api/connect/admin/astrologers/{nomethod}/payout-now", headers=ADMIN)
    assert r2.status_code == 400 and r2.json()["detail"]["error"] == "payout_method_missing"
    listed = {r["id"]: r for r in client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]}
    assert listed[small]["payout_ready"] is False and listed[nomethod]["payout_ready"] is False
    assert calls == []


def test_pay_now_stripe_uses_unique_idempotency_key(tmp_path, monkeypatch):
    import connect_stripe
    import db
    client = _paynow_client(tmp_path, monkeypatch)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_x")
    astro_id = _seed_astro_with_held_earnings("astro_stripe", method="")
    with db.connect() as con:
        con.execute("update ac_astrologer set payout_method='stripe', stripe_account='acct_123' where id=?", (astro_id,))
    monkeypatch.setattr(connect_stripe, "retrieve_account", lambda secret, acct: {"ok": True})
    monkeypatch.setattr(connect_stripe, "payouts_ready", lambda account: True)
    keys = []

    def fake_transfer(secret, cents, dest, key):
        keys.append((cents, dest, key))
        return {"id": "tr_999"}

    monkeypatch.setattr(connect_stripe, "create_transfer", fake_transfer)
    res = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert res.status_code == 200, res.text
    got = res.json()
    assert got["method"] == "stripe" and got["external_id"] == "tr_999" and got["amount_cents"] == 3521
    assert keys == [(3521, "acct_123", got["id"])]
    assert _count("select count(*) from ac_payout where id=? and status='paid' and stripe_transfer='tr_999'", (got["id"],)) == 1
    assert all(p == got["id"] for _, p in _earnings(astro_id))


def test_admin_frontend_has_pay_now_button():
    js = open(os.path.join(ROOT, "web", "connect.js"), encoding="utf-8").read()
    assert "data-paynow" in js and "payout-now" in js and "window.confirm(" in js
