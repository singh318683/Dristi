"""Tests for POST /api/connect/admin/astrologers/{id}/record-manual-payout."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import connect_store as store

ADMIN = {"Authorization": "Bearer admin-test-token"}
SHEELA = "astro_be2f2079eba61f30"
TX = "3LY73528CJ7729336"


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "manual.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.setenv("PAYPAL_ENV", "sandbox")
    monkeypatch.setenv("PAYPAL_CLIENT_ID", "test-id")
    monkeypatch.setenv("PAYPAL_CLIENT_SECRET", "test-secret")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    import app
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def _seed(astro_id=SHEELA, amounts=(314, 2850, 357), method="paypal"):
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
            con.execute(
                "insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at, payout_id) values(?,?,?,?,?,?,null)",
                (f"sess_{astro_id}_{i}", astro_id, cents, 0, 0, (base + timedelta(days=7, seconds=i)).isoformat()),
            )
    return astro_id


def _add_earning(astro_id, sid, cents):
    import db
    with db.connect() as con:
        con.execute(
            "insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at, payout_id) values(?,?,?,?,?,?,null)",
            (sid, astro_id, cents, 0, 0, "2026-12-30T12:00:00+00:00"))


def _earnings(astro_id):
    import db
    with db.connect() as con:
        return con.execute("select session_id, payout_id from ac_earning where astrologer_id=? order by session_id", (astro_id,)).fetchall()


def _count(sql, params=()):
    import db
    with db.connect() as con:
        store.ensure(con)
        return con.execute(sql, params).fetchone()[0]


def _unpaid(client, astro_id):
    rows = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    return next(r for r in rows if r["id"] == astro_id)["unpaid_cents"]


def _url(astro_id):
    return f"/api/connect/admin/astrologers/{astro_id}/record-manual-payout"


BODY = {"external_id": TX, "method": "paypal_manual", "note": "Drishti astrologer payout - Sheela Goklani", "expected_cents": 3521}
AFTER_HOLD = (datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc), datetime(2027, 1, 11, 12, 0, tzinfo=timezone.utc))


def test_requires_admin(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    assert client.post(_url(astro_id), json=BODY).status_code == 401
    assert client.post(_url(astro_id), json=BODY, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert _unpaid(client, astro_id) == 3521
    assert _count("select count(*) from ac_payout") == 0


def test_happy_path_records_and_cron_does_not_double_pay(tmp_path, monkeypatch):
    import connect_paypal
    client = _client(tmp_path, monkeypatch)
    sends = []
    monkeypatch.setattr(connect_paypal, "send_payout", lambda *a, **k: sends.append(a) or {"batch_id": "X"})
    astro_id = _seed()
    assert _unpaid(client, astro_id) == 3521

    res = client.post(_url(astro_id), json=BODY, headers=ADMIN)
    assert res.status_code == 200, res.text
    got = res.json()
    assert got["id"] == "manual-" + TX
    assert got["amount_cents"] == 3521 and got["amount_label"] == "$35.21"
    assert got["external_id"] == TX and got["method"] == "paypal_manual"
    assert got["count"] == 3 and got["created"] is True and got["unpaid_cents"] == 0
    assert sends == []  # recording never sends money

    assert all(p == "manual-" + TX for _, p in _earnings(astro_id))
    assert _count("select count(*) from ac_payout where id=? and status='paid' and paypal_batch=? and manual_method='paypal_manual' and note=?",
                  ("manual-" + TX, TX, BODY["note"])) == 1
    assert _count("select count(*) from ac_ledger where tx_id=?", ("payout-manual-" + TX,)) == 2
    assert _unpaid(client, astro_id) == 0

    # Monday Dec 28 cron (and later weeks) see nothing for her: no double payout.
    for when in AFTER_HOLD:
        assert [c for c in store.payout_candidates(when) if c["astrologer_id"] == astro_id] == []
    # Admin Pay now also finds nothing.
    pn = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert pn.status_code == 400 and pn.json()["detail"]["error"] == "nothing_to_pay"
    assert sends == []


def test_new_earnings_after_recording_stay_payable(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    assert client.post(_url(astro_id), json=BODY, headers=ADMIN).status_code == 200
    _add_earning(astro_id, "sess_later", 500)
    assert _unpaid(client, astro_id) == 500
    later = [c for c in store.payout_candidates(datetime(2027, 1, 11, 12, 0, tzinfo=timezone.utc)) if c["astrologer_id"] == astro_id]
    assert len(later) == 1 and later[0]["amount_cents"] == 500


def test_expected_cents_mismatch_rejected(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    res = client.post(_url(astro_id), json={**BODY, "expected_cents": 3500}, headers=ADMIN)
    assert res.status_code == 409, res.text
    d = res.json()["detail"]
    assert d["error"] == "expected_cents_mismatch" and d["unpaid_cents"] == 3521
    assert _unpaid(client, astro_id) == 3521
    assert all(p is None for _, p in _earnings(astro_id))
    assert _count("select count(*) from ac_payout") == 0


def test_expected_cents_optional(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    res = client.post(_url(astro_id), json={"external_id": TX}, headers=ADMIN)
    assert res.status_code == 200, res.text
    assert res.json()["amount_cents"] == 3521 and res.json()["method"] == "paypal_manual"
    assert _unpaid(client, astro_id) == 0


def test_duplicate_external_id_is_idempotent(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    first = client.post(_url(astro_id), json=BODY, headers=ADMIN)
    assert first.status_code == 200
    _add_earning(astro_id, "sess_later", 500)

    again = client.post(_url(astro_id), json=BODY, headers=ADMIN)
    assert again.status_code == 200, again.text
    got = again.json()
    assert got["duplicate"] is True and got["created"] is False
    assert got["id"] == first.json()["id"] and got["amount_cents"] == 3521 and got["count"] == 3
    # The replay did not touch the new earning.
    assert _unpaid(client, astro_id) == 500
    assert _count("select count(*) from ac_payout where astrologer_id=?", (astro_id,)) == 1
    assert _count("select count(*) from ac_ledger where tx_id=?", ("payout-manual-" + TX,)) == 2

    # Same external_id for a different astrologer is refused.
    other = _seed("astro_other", amounts=(1000,))
    clash = client.post(_url(other), json={"external_id": TX}, headers=ADMIN)
    assert clash.status_code == 409 and clash.json()["detail"]["error"] == "external_id_used"
    assert _unpaid(client, other) == 1000

    # A different external_id after everything is paid records nothing.
    second = client.post(_url(astro_id), json={"external_id": "OTHER123", "expected_cents": 0}, headers=ADMIN)
    assert second.status_code == 409 and second.json()["detail"]["unpaid_cents"] == 500
    assert _unpaid(client, astro_id) == 500


def test_second_record_with_nothing_unpaid_rejected(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    assert client.post(_url(astro_id), json=BODY, headers=ADMIN).status_code == 200
    res = client.post(_url(astro_id), json={"external_id": "DIFFERENT999"}, headers=ADMIN)
    assert res.status_code == 400 and res.json()["detail"]["error"] == "nothing_to_pay"
    assert _count("select count(*) from ac_payout where astrologer_id=?", (astro_id,)) == 1


def test_bad_input_and_unknown_astrologer(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    assert client.post(_url(astro_id), json={"external_id": "bad id!"}, headers=ADMIN).status_code == 400
    bad_method = client.post(_url(astro_id), json={"external_id": TX, "method": "paypal"}, headers=ADMIN)
    assert bad_method.status_code == 400 and bad_method.json()["detail"]["error"] == "bad_method"
    assert client.post(_url(astro_id), json={"note": "x"}, headers=ADMIN).status_code == 422
    missing = client.post(_url("astro_missing"), json=BODY, headers=ADMIN)
    assert missing.status_code == 404
    assert _unpaid(client, astro_id) == 3521
    assert _count("select count(*) from ac_payout") == 0


def test_sending_pay_now_blocks_manual_record(tmp_path, monkeypatch):
    import db
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    with db.connect() as con:
        con.execute("insert into ac_payout(id, astrologer_id, amount_cents, stripe_transfer, status, created) values(?,?,?,?,?,?)",
                    ("paynow-x", astro_id, 3521, "", "sending", "2026-12-22T10:00:00+00:00"))
    res = client.post(_url(astro_id), json=BODY, headers=ADMIN)
    assert res.status_code == 409 and res.json()["detail"]["error"] == "payout_in_progress"
    assert all(p is None for _, p in _earnings(astro_id))
