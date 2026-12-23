"""Weekly PayPal payout cron: failure reporting, unique batch ids, claim/lock, reconciliation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import alerts
import connect_paypal
import connect_store as store

ADMIN = {"Authorization": "Bearer admin-test-token"}
CRON = {"Authorization": "Bearer cron-secret"}


class Res:
    def __init__(self, payload, status=200):
        self.status_code = status
        self.payload = payload

    def json(self):
        return self.payload


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "cron.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ASTROLOGER_CONNECT_ENABLED", "1")
    monkeypatch.setenv("ASTROLOGER_CONNECT_ALLOW_SQLITE", "1")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test-token")
    monkeypatch.setenv("CRON_SECRET", "cron-secret")
    monkeypatch.setenv("PAYPAL_ENV", "sandbox")
    monkeypatch.setenv("PAYPAL_CLIENT_ID", "client-id")
    monkeypatch.setenv("PAYPAL_CLIENT_SECRET", "super-secret")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    import app
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def _seed(astro_id="astro_cron", amounts=(500,), email="cron@example.com"):
    import db
    base = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)
    with db.connect() as con:
        store.ensure(con)
        con.execute(
            """insert into ac_astrologer(id, email, password_hash, name, specialties, languages, years, bio, rate_cents, status, online, plan_status, trial_ends, created)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (astro_id, astro_id + "@example.com", store.hash_password("password123"), "Cron Test",
             '["Vedic"]', '["English"]', 5, "Bio", 100, "approved", 1, "trialing",
             (base + timedelta(days=90)).isoformat(), base.isoformat()),
        )
        con.execute("update ac_astrologer set payout_method='paypal', paypal_email=? where id=?", (email, astro_id))
        for i, cents in enumerate(amounts):
            con.execute(
                "insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at, payout_id) values(?,?,?,?,?,?,null)",
                (f"sess_{astro_id}_{i}", astro_id, cents, 0, 0, "2020-01-01T00:00:00+00:00"),
            )
    return astro_id


def _add_earning(astro_id, sid, cents):
    import db
    with db.connect() as con:
        con.execute(
            "insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at, payout_id) values(?,?,?,?,?,?,null)",
            (sid, astro_id, cents, 0, 0, "2020-01-01T00:00:00+00:00"))


def _earnings(astro_id):
    import db
    with db.connect() as con:
        return con.execute(
            "select session_id, payout_id from ac_earning where astrologer_id=? order by session_id",
            (astro_id,)).fetchall()


def _payouts(astro_id):
    import db
    with db.connect() as con:
        store.ensure(con)
        return con.execute(
            """select id, status, paypal_batch, paypal_status, paypal_item_status, amount_cents
               from ac_payout where astrologer_id=? order by created, id""",
            (astro_id,)).fetchall()


def _unpaid(client, astro_id):
    rows = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    return next(r for r in rows if r["id"] == astro_id)["unpaid_cents"]


def _admin_row(client, astro_id):
    rows = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    return next(r for r in rows if r["id"] == astro_id)


def _age_payout(payout_id, seconds=120):
    import db
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    with db.connect() as con:
        store.ensure(con)
        con.execute("update ac_payout set created=? where id=?", (stamp, payout_id))


def _ledger_totals():
    import db
    with db.connect() as con:
        store.ensure(con)
        row = con.execute(
            "select coalesce(sum(debit_cents),0), coalesce(sum(credit_cents),0) from ac_ledger").fetchone()
        return int(row[0] or 0), int(row[1] or 0)


def _seed_session(astro_id, session_id, cents):
    import db
    with db.connect() as con:
        store.ensure(con)
        con.execute(
            """insert into ac_session(id, device, astrologer_id, mode, rate_cents, status, billed_cents, created_at, ended_at)
               values(?,?,?,?,?,?,?,?,?)""",
            (session_id, "phone", astro_id, "chat", 100, "ended", cents, "2020-01-01T00:00:00+00:00",
             "2020-01-01T00:10:00+00:00"))


def _oauth_or(handler):
    def post(url, data=None, json=None, auth=None, headers=None, timeout=None):
        if url.endswith("/v1/oauth2/token"):
            return Res({"access_token": "tok"})
        return handler(url, json)
    return post


def test_paypal_403_surfaces_error_and_alerts(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    alerts_sent = []
    monkeypatch.setattr(alerts, "send", lambda subject, body, **k: alerts_sent.append((subject, body)) or True)

    def handler(url, payload):
        return Res({"name": "AUTHORIZATION_ERROR", "message": "Authorization error"}, 403)

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    res = client.get("/api/cron/connect-payouts", headers=CRON)
    body = res.json()
    assert res.status_code == 502
    assert body["ok"] is False
    assert body["payouts"] == []
    assert body["errors"]
    err = body["errors"][0]
    assert err["astrologer_id"] == astro_id
    assert err["error"] == "paypal_rejected"
    assert err["status_code"] == 403
    assert err["paypal_name"] == "AUTHORIZATION_ERROR"
    assert "super-secret" not in str(body)
    assert alerts_sent and "payout failed" in alerts_sent[0][0].lower()
    assert all(p is None for _, p in _earnings(astro_id))
    assert _unpaid(client, astro_id) == 500
    rows = _payouts(astro_id)
    assert len(rows) == 1 and rows[0][1] == "failed"


def test_paypal_500_surfaces_error_and_keeps_claim_for_retry(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    alerts_sent = []
    monkeypatch.setattr(alerts, "send", lambda subject, body, **k: alerts_sent.append((subject, body)) or True)
    calls = []

    def handler(url, payload):
        calls.append(payload["sender_batch_header"]["sender_batch_id"])
        return Res({"name": "INTERNAL_SERVER_ERROR"}, 500)

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    res = client.get("/api/cron/connect-payouts", headers=CRON)
    body = res.json()
    assert res.status_code == 502 and body["ok"] is False
    assert body["errors"][0]["status_code"] == 500
    assert alerts_sent
    rows = _payouts(astro_id)
    assert len(rows) == 1 and rows[0][1] == "sending"
    payout_id = rows[0][0]
    assert all(p == payout_id for _, p in _earnings(astro_id))
    assert _unpaid(client, astro_id) == 0
    _age_payout(payout_id)

    def success(url, payload):
        calls.append(payload["sender_batch_header"]["sender_batch_id"])
        return Res({
            "batch_header": {"payout_batch_id": "BATCH500", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "SUCCESS"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(success))
    retry = client.get("/api/cron/connect-payouts", headers=CRON)
    assert retry.status_code == 200 and retry.json()["ok"] is True
    assert calls[-1] == payout_id
    assert _payouts(astro_id)[0][1] == "paid"
    assert _payouts(astro_id)[0][2] == "BATCH500"


def test_same_week_second_payout_uses_distinct_batch_id(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed(amounts=(500,))
    sent_ids = []

    def handler(url, payload):
        sent_ids.append(payload["sender_batch_header"]["sender_batch_id"])
        n = len(sent_ids)
        return Res({
            "batch_header": {"payout_batch_id": f"BATCH{n}", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "SUCCESS"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    first = client.get("/api/cron/connect-payouts", headers=CRON)
    assert first.status_code == 200 and first.json()["payouts"][0]["status"] == "paid"
    first_id = sent_ids[0]
    assert first_id.startswith("cron-" + astro_id + "-")
    assert first_id != store.payout_batch_id(astro_id)

    _add_earning(astro_id, "sess_same_week", 700)
    assert _unpaid(client, astro_id) == 700
    second = client.get("/api/cron/connect-payouts", headers=CRON)
    assert second.status_code == 200, second.text
    assert len(sent_ids) == 2
    assert sent_ids[1] != sent_ids[0]
    assert sent_ids[1].startswith("cron-" + astro_id + "-")
    rows = _payouts(astro_id)
    assert len(rows) == 2
    assert {r[1] for r in rows} == {"paid"}
    assert {r[2] for r in rows} == {"BATCH1", "BATCH2"}
    paid_ids = {p for _, p in _earnings(astro_id)}
    assert None not in paid_ids and len(paid_ids) == 2
    assert _unpaid(client, astro_id) == 0


def test_retry_of_same_batch_does_not_double_pay_across_weeks(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    sends = []

    def handler(url, payload):
        sends.append(payload["sender_batch_header"]["sender_batch_id"])
        return Res({
            "batch_header": {"payout_batch_id": "BATCHWEEK", "batch_status": "PENDING"},
            "items": [{"transaction_status": "PENDING"}],
        })

    def get_pending(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHWEEK", "batch_status": "PENDING"},
            "items": [{"transaction_status": "PENDING"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_pending)
    first = client.get("/api/cron/connect-payouts", headers=CRON)
    assert first.status_code == 200
    payout_id = _payouts(astro_id)[0][0]
    assert _payouts(astro_id)[0][1] == "pending"
    assert sends == [payout_id]

    later = datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "now", lambda: later)
    again = client.get("/api/cron/connect-payouts", headers=CRON)
    assert again.status_code == 200
    assert sends == [payout_id]
    assert _payouts(astro_id)[0][0] == payout_id
    assert all(p == payout_id for _, p in _earnings(astro_id))


def test_concurrent_claim_prevents_double_pay(tmp_path, monkeypatch):
    _client(tmp_path, monkeypatch)
    astro_id = _seed(amounts=(400, 400))
    results = []
    errors = []

    def worker():
        try:
            results.append(store.claim_weekly_payout(astro_id))
        except store.ConnectError:
            results.append(None)
        except Exception as err:  # noqa: BLE001
            errors.append(err)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    claimed = [r for r in results if r]
    assert errors == []
    assert len(claimed) == 1
    payout_id = claimed[0]["payout_id"]
    assert all(p == payout_id for _, p in _earnings(astro_id))
    assert store.claim_weekly_payout(astro_id) is None
    assert len(_payouts(astro_id)) == 1


def test_cron_claim_blocks_overlapping_payout_now(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    claimed = store.claim_weekly_payout(astro_id)
    assert claimed and claimed["status"] == "sending"
    sends = []
    monkeypatch.setattr(connect_paypal, "send_payout", lambda *a, **k: sends.append(a) or {"batch_id": "X", "status": "SUCCESS"})
    res = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert res.status_code == 409
    assert res.json()["detail"]["error"] == "payout_in_progress"
    assert sends == []
    recorded = client.post(
        f"/api/connect/admin/astrologers/{astro_id}/record-manual-payout",
        json={"external_id": "MANUAL1"}, headers=ADMIN)
    assert recorded.status_code == 409
    assert recorded.json()["detail"]["error"] == "payout_in_progress"


def test_pending_paypal_batch_is_not_marked_paid_until_success(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    state = {"item": "PENDING", "batch": "PENDING"}

    def handler(url, payload):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHPEND", "batch_status": "PENDING"},
            "items": [{"transaction_status": "PENDING"}],
        })

    def get_batch(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHPEND", "batch_status": state["batch"]},
            "items": [{"transaction_status": state["item"]}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_batch)
    first = client.get("/api/cron/connect-payouts", headers=CRON)
    assert first.status_code == 200
    row = _payouts(astro_id)[0]
    assert row[1] == "pending" and row[2] == "BATCHPEND"
    assert _unpaid(client, astro_id) == 0  # claimed, not payable again
    listed = client.get("/api/connect/admin/astrologers", headers=ADMIN).json()["astrologers"]
    assert next(r for r in listed if r["id"] == astro_id)["payout_ready"] is False

    state["item"] = "SUCCESS"
    state["batch"] = "SUCCESS"
    done = client.get("/api/cron/connect-payouts", headers=CRON)
    assert done.status_code == 200 and done.json()["payouts"][0]["status"] == "paid"
    assert _payouts(astro_id)[0][1] == "paid"
    assert _payouts(astro_id)[0][4] == "SUCCESS"


def test_failed_paypal_item_releases_earnings(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    alerts_sent = []
    monkeypatch.setattr(alerts, "send", lambda subject, body, **k: alerts_sent.append(subject) or True)

    def handler(url, payload):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHFAIL", "batch_status": "PENDING"},
            "items": [{"transaction_status": "PENDING"}],
        })

    def get_failed(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHFAIL", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "FAILED"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_failed)
    res = client.get("/api/cron/connect-payouts", headers=CRON)
    body = res.json()
    assert res.status_code == 502 and body["ok"] is False
    assert body["errors"][0]["error"] == "paypal_item_failed"
    assert alerts_sent
    assert all(p is None for _, p in _earnings(astro_id))
    assert _payouts(astro_id)[0][1] == "failed"
    assert _unpaid(client, astro_id) == 500
    later = [c for c in store.payout_candidates() if c["astrologer_id"] == astro_id]
    assert len(later) == 1 and later[0]["amount_cents"] == 500


def test_unclaimed_paypal_item_is_not_permanently_paid(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    alerts_sent = []
    monkeypatch.setattr(alerts, "send", lambda subject, body, **k: alerts_sent.append(subject) or True)
    state = {"item": "UNCLAIMED"}

    def handler(url, payload):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHUN", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "UNCLAIMED"}],
        })

    def get_item(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHUN", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": state["item"]}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_item)
    first = client.get("/api/cron/connect-payouts", headers=CRON)
    body = first.json()
    assert first.status_code == 502 and body["ok"] is False
    assert body["errors"][0]["error"] == "paypal_unclaimed"
    assert alerts_sent
    row = _payouts(astro_id)[0]
    assert row[1] == "unclaimed"
    payout_id = row[0]
    assert all(p == payout_id for _, p in _earnings(astro_id))
    assert _unpaid(client, astro_id) == 0
    # Still open: a second cron must not send a new PayPal batch.
    sends = []
    monkeypatch.setattr(connect_paypal, "send_payout", lambda *a, **k: sends.append(a) or {"batch_id": "NEW"})
    again = client.get("/api/cron/connect-payouts", headers=CRON)
    assert sends == []
    assert again.json()["errors"][0]["error"] == "paypal_unclaimed"

    state["item"] = "RETURNED"
    returned = client.get("/api/cron/connect-payouts", headers=CRON)
    assert returned.status_code == 502
    assert returned.json()["errors"][0]["error"] == "paypal_item_failed"
    assert all(p is None for _, p in _earnings(astro_id))
    assert _payouts(astro_id)[0][1] == "failed"
    assert _unpaid(client, astro_id) == 500

    # Manual recording still works after the failed item is released.
    recorded = client.post(
        f"/api/connect/admin/astrologers/{astro_id}/record-manual-payout",
        json={"external_id": "MANUALUNCLAIM", "expected_cents": 500}, headers=ADMIN)
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["unpaid_cents"] == 0


def _pending_then_item(item_status):
    state = {"item": "PENDING", "batch": "PENDING", "posts": 0}

    def handler(url, payload):
        state["posts"] += 1
        return Res({
            "batch_header": {"payout_batch_id": "BATCHEDGE", "batch_status": "PENDING"},
            "items": [{"transaction_status": "PENDING"}],
        })

    def get_batch(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHEDGE", "batch_status": state["batch"]},
            "items": [{"transaction_status": state["item"]}],
        })

    return state, handler, get_batch


@pytest.mark.parametrize("item_status", ["FAILED", "DENIED", "RETURNED", "BLOCKED"])
def test_same_run_does_not_reclaim_after_failed_reconciliation(tmp_path, monkeypatch, item_status):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    alerts_sent = []
    monkeypatch.setattr(alerts, "send", lambda subject, body, **k: alerts_sent.append(subject) or True)
    state, handler, get_batch = _pending_then_item(item_status)
    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_batch)
    first = client.get("/api/cron/connect-payouts", headers=CRON)
    assert first.status_code == 200, first.text
    assert _payouts(astro_id)[0][1] == "pending"
    assert state["posts"] == 1

    state["item"] = item_status
    state["batch"] = "SUCCESS"
    failed = client.get("/api/cron/connect-payouts", headers=CRON)
    body = failed.json()
    assert failed.status_code == 502 and body["ok"] is False
    assert body["errors"][0]["error"] == "paypal_item_failed"
    assert alerts_sent
    assert state["posts"] == 1
    rows = _payouts(astro_id)
    assert len(rows) == 1 and rows[0][1] == "failed"
    assert all(p is None for _, p in _earnings(astro_id))
    assert _unpaid(client, astro_id) == 500
    debit, credit = _ledger_totals()
    assert debit == credit

    state["item"] = "PENDING"
    state["batch"] = "PENDING"
    later = client.get("/api/cron/connect-payouts", headers=CRON)
    assert later.status_code == 200, later.text
    assert state["posts"] == 2
    assert _payouts(astro_id)[-1][1] == "pending"


def test_duplicate_batch_id_matches_paypal_header_field():
    assert connect_paypal._duplicate({
        "name": "USER_BUSINESS_ERROR",
        "details": [{"field": "sender_batch_header.sender_batch_id", "issue": "DUPLICATE_BATCH_ID"}],
    })
    assert connect_paypal._duplicate({
        "name": "DUPLICATE_BATCH_ID",
        "message": "Batch ID already exists",
    })
    assert connect_paypal._duplicate({
        "details": [{"field": "SENDER_BATCH_ID", "issue": "Batch with given sender_batch_id already exists"}],
    })
    assert connect_paypal._duplicate({"field": "sender_batch_header.sender_batch_id"})
    assert not connect_paypal._duplicate({
        "name": "VALIDATION_ERROR",
        "details": [{"field": "items[0].receiver", "issue": "RECEIVER_UNREGISTERED"}],
    })


def test_duplicate_batch_id_does_not_release_earnings(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    claimed = store.claim_weekly_payout(astro_id)
    payout_id = claimed["payout_id"]
    _age_payout(payout_id)

    def duplicate(url, payload):
        return Res({
            "name": "USER_BUSINESS_ERROR",
            "message": "User business error.",
            "details": [{
                "field": "sender_batch_header.sender_batch_id",
                "issue": "DUPLICATE_BATCH_ID",
            }],
            "links": [{"href": "https://api-m.sandbox.paypal.com/v1/payments/payouts/BATCHDUP", "rel": "self"}],
        }, 400)

    def get_batch(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHDUP", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "SUCCESS"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(duplicate))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_batch)
    res = client.get("/api/cron/connect-payouts", headers=CRON)
    assert res.status_code == 200, res.text
    assert _payouts(astro_id)[0][1] == "paid"
    assert _payouts(astro_id)[0][2] == "BATCHDUP"
    assert all(p == payout_id for _, p in _earnings(astro_id))
    debit, credit = _ledger_totals()
    assert debit == credit


def test_sending_lease_blocks_concurrent_cron_resend(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    monkeypatch.setenv("PAYOUT_SENDING_LEASE_SECONDS", "60")
    astro_id = _seed()
    claimed = store.claim_weekly_payout(astro_id)
    payout_id = claimed["payout_id"]
    sends = []

    def handler(url, payload):
        sends.append(payload["sender_batch_header"]["sender_batch_id"])
        return Res({
            "batch_header": {"payout_batch_id": "BATCHLEASE", "batch_status": "SUCCESS"},
            "items": [{"transaction_status": "SUCCESS"}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    young = store.list_open_weekly_payouts()
    assert young == []
    blocked = client.get("/api/cron/connect-payouts", headers=CRON)
    assert blocked.status_code == 200
    assert sends == []
    assert _payouts(astro_id)[0][1] == "sending"
    assert all(p == payout_id for _, p in _earnings(astro_id))

    monkeypatch.setenv("PAYOUT_SENDING_LEASE_SECONDS", "0")
    opened = store.list_open_weekly_payouts()
    assert len(opened) == 1 and opened[0]["payout_id"] == payout_id
    monkeypatch.setenv("PAYOUT_SENDING_LEASE_SECONDS", "60")
    _age_payout(payout_id)
    retry = client.get("/api/cron/connect-payouts", headers=CRON)
    assert retry.status_code == 200, retry.text
    assert sends == [payout_id]
    assert _payouts(astro_id)[0][1] == "paid"


def test_pending_and_unclaimed_earnings_are_not_marked_paid(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    _seed_session(astro_id, "sess_" + astro_id + "_0", 500)
    alerts_sent = []
    monkeypatch.setattr(alerts, "send", lambda subject, body, **k: alerts_sent.append(subject) or True)
    state = {"item": "PENDING", "batch": "PENDING"}

    def handler(url, payload):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHVIEW", "batch_status": "PENDING"},
            "items": [{"transaction_status": "PENDING"}],
        })

    def get_batch(url, headers=None, timeout=None):
        return Res({
            "batch_header": {"payout_batch_id": "BATCHVIEW", "batch_status": state["batch"]},
            "items": [{"transaction_status": state["item"]}],
        })

    monkeypatch.setattr(connect_paypal.httpx, "post", _oauth_or(handler))
    monkeypatch.setattr(connect_paypal.httpx, "get", get_batch)
    first = client.get("/api/cron/connect-payouts", headers=CRON)
    assert first.status_code == 200, first.text
    view = store.earnings(astro_id)
    session = view["sessions"][0]
    assert session["paid"] is False
    assert session["payout_status"] == "pending"
    assert view["unpaid_cents"] == 0
    assert view["pending_cents"] == 500
    assert view["paid_cents"] == 0
    admin = _admin_row(client, astro_id)
    assert admin["unpaid_cents"] == 0
    assert admin["pending_cents"] == 500
    assert admin["paid_cents"] == 0

    state["item"] = "UNCLAIMED"
    state["batch"] = "SUCCESS"
    unclaimed = client.get("/api/cron/connect-payouts", headers=CRON)
    assert unclaimed.status_code == 502
    view = store.earnings(astro_id)
    assert view["sessions"][0]["paid"] is False
    assert view["sessions"][0]["payout_status"] == "unclaimed"
    assert view["pending_cents"] == 500 and view["paid_cents"] == 0
    admin = _admin_row(client, astro_id)
    assert admin["pending_cents"] == 500 and admin["paid_cents"] == 0

    state["item"] = "SUCCESS"
    done = client.get("/api/cron/connect-payouts", headers=CRON)
    assert done.status_code == 200, done.text
    view = store.earnings(astro_id)
    assert view["sessions"][0]["paid"] is True
    assert view["sessions"][0]["payout_status"] == "paid"
    assert view["pending_cents"] == 0 and view["paid_cents"] == 500
    admin = _admin_row(client, astro_id)
    assert admin["pending_cents"] == 0 and admin["paid_cents"] == 500
    debit, credit = _ledger_totals()
    assert debit == credit


def test_admin_payout_now_paypal_pending_is_not_marked_paid(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()
    monkeypatch.setattr(
        connect_paypal, "send_payout",
        lambda *a, **k: {"batch_id": "PAYNOWPEND", "status": "PENDING", "item_status": "PENDING"})
    res = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert res.status_code == 200, res.text
    got = res.json()
    assert got["status"] == "pending"
    assert got["external_id"] == "PAYNOWPEND"
    rows = _payouts(astro_id)
    assert len(rows) == 1 and rows[0][1] == "pending" and rows[0][2] == "PAYNOWPEND"
    payout_id = rows[0][0]
    assert all(p == payout_id for _, p in _earnings(astro_id))
    admin = _admin_row(client, astro_id)
    assert admin["unpaid_cents"] == 0 and admin["pending_cents"] == 500 and admin["paid_cents"] == 0
    import db
    with db.connect() as con:
        posted = con.execute("select count(*) from ac_ledger where tx_id=?", ("payout-" + payout_id,)).fetchone()[0]
    assert posted == 0
    debit, credit = _ledger_totals()
    assert debit == credit


def test_admin_payout_now_paypal_500_keeps_sending_claim(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    astro_id = _seed()

    def boom(*a, **k):
        raise connect_paypal.PayPalError("paypal_rejected", status_code=500, paypal_name="INTERNAL_SERVER_ERROR")

    monkeypatch.setattr(connect_paypal, "send_payout", boom)
    res = client.post(f"/api/connect/admin/astrologers/{astro_id}/payout-now", headers=ADMIN)
    assert res.status_code == 502
    assert res.json()["detail"]["error"] == "payout_failed"
    rows = _payouts(astro_id)
    assert len(rows) == 1 and rows[0][1] == "sending"
    payout_id = rows[0][0]
    assert all(p == payout_id for _, p in _earnings(astro_id))
    admin = _admin_row(client, astro_id)
    assert admin["unpaid_cents"] == 0 and admin["pending_cents"] == 500
    debit, credit = _ledger_totals()
    assert debit == credit

    sends = []
    monkeypatch.setattr(
        connect_paypal, "send_payout",
        lambda email, cents, batch: sends.append(batch) or {
            "batch_id": "PAYNOW500", "status": "SUCCESS", "item_status": "SUCCESS"})
    blocked = client.get("/api/cron/connect-payouts", headers=CRON)
    assert sends == []
    assert blocked.status_code == 200
    _age_payout(payout_id)
    recovered = client.get("/api/cron/connect-payouts", headers=CRON)
    assert recovered.status_code == 200, recovered.text
    assert sends == [payout_id]
    assert _payouts(astro_id)[0][1] == "paid"
    debit, credit = _ledger_totals()
    assert debit == credit
