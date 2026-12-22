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
        {"astro_cents": 314, "paid": False, "available_at": "2026-12-27T14:15:01.111111+00:00"},
        {"astro_cents": 2850, "paid": False, "available_at": "2026-12-28T09:22:09.222222+00:00"},
        {"astro_cents": 357, "paid": False, "available_at": "2026-12-28T11:40:55.333333+00:00"},
        # A session clearing Monday afternoon (after 12:00 UTC) pays the following Monday Jan 4.
        {"astro_cents": 400, "paid": False, "available_at": "2026-12-28T14:22:09.000000+00:00"},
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
    # Calls stay pending until both sides send and hear; report that so this test covers heartbeat grace.
    store.report_media(sess["id"], "user", "dev1", None, True, True, False)
    store.report_media(sess["id"], "astrologer", None, astro_id, True, True, False)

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
    join_path = os.path.join(ROOT, "web", "join.html")
    join_html = open(join_path, encoding="utf-8").read() if os.path.exists(join_path) else ""

    # Syntax check web/connect.js
    res = subprocess.run(["node", "--check", os.path.join(ROOT, "web", "connect.js")], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    # Syntax check inline <script> blocks in web/index.html (and web/join.html if present)
    pages = [("index.html", index_html)] + ([("join.html", join_html)] if join_html else [])
    for name, html in pages:
        scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
        assert scripts, f"no inline scripts in {name}"
        for i, block in enumerate(scripts):
            js_file = tmp_path / f"{name}_{i}.js"
            js_file.write_text(block, encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
            assert chk.returncode == 0, f"{name} script #{i}: {chk.stderr}"

    # Verify key Phase 1 & Phase 2 features
    assert "localStorage.getItem(ASTRO_TOKEN_KEY)" in connect_js
    if join_html:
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


def test_payout_monday_afternoon_advances_to_next_monday(monkeypatch):
    # Monday morning before 12:00 UTC -> same Monday 12:00 UTC
    assert store._payout_monday(datetime(2026, 12, 21, 11, 59, 0, tzinfo=timezone.utc)) == datetime(
        2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc
    )
    # Monday at 12:00 UTC exact -> already passed/running, advance to next Monday
    assert store._payout_monday(datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)) == datetime(
        2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc
    )
    # Monday afternoon 17:00 UTC (12:00 PM EST) -> next Monday Dec 28 12:00 UTC
    assert store._payout_monday(datetime(2026, 12, 21, 17, 0, 0, tzinfo=timezone.utc)) == datetime(
        2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc
    )
    # And _next_payout on Monday afternoon with past-due unpaid sessions targets Dec 28, not Dec 21
    monkeypatch.setattr(store, "now", lambda: datetime(2026, 12, 21, 17, 8, 0, tzinfo=timezone.utc))
    out = store._next_payout([{"astro_cents": 5130, "paid": False, "available_at": "2026-12-19T10:00:00+00:00"}])
    assert out["next_payout_at"] == "2026-12-28T12:00:00+00:00"
    assert out["next_payout_cents"] == 5130
    assert out["next_payout_label"] == "$51.30"


def test_connect_js_dom_smoke_render_astro_and_open_session():
    script = r'''
const fs = require('fs');
const path = require('path');

class ClassList {
  constructor() { this.set = new Set(); }
  add(...xs) { xs.forEach(x => this.set.add(x)); }
  remove(...xs) { xs.forEach(x => this.set.delete(x)); }
  toggle(x, force) {
    if (force === undefined) { if (this.set.has(x)) this.set.delete(x); else this.set.add(x); return this.set.has(x); }
    if (force) this.set.add(x); else this.set.delete(x);
    return !!force;
  }
  contains(x) { return this.set.has(x); }
}

class El {
  constructor(tag) {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = '';
    this.className = '';
    this.classList = new ClassList();
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.attrs = {};
    this.hidden = false;
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this._html = '';
    this.textContent = '';
    this.onclick = null;
    this.onsubmit = null;
    this.onchange = null;
    this.listeners = {};
  }
  get isConnected() {
    let cur = this;
    while (cur) { if (cur === document.body) return true; cur = cur.parentNode; }
    return false;
  }
  appendChild(child) {
    if (child.parentNode) child.remove();
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  remove() {
    if (!this.parentNode) return;
    const i = this.parentNode.children.indexOf(this);
    if (i >= 0) this.parentNode.children.splice(i, 1);
    this.parentNode = null;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] || null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  removeEventListener(ev, fn) { if (this.listeners[ev]) this.listeners[ev] = this.listeners[ev].filter(f => f !== fn); }
  focus() {}
  set innerHTML(val) {
    this._html = String(val || '');
    this.children = [];
    const navMatch = this._html.match(/<nav[^>]*>([\s\S]*?)<\/nav>/i);
    if (navMatch) {
      const nav = new El('nav');
      const btnRe = /<button([^>]*)>([\s\S]*?)<\/button>/gi;
      let m;
      while ((m = btnRe.exec(navMatch[1])) !== null) {
        const b = new El('button');
        const at = m[1].match(/data-tab="([^"]+)"/);
        if (at) b.dataset.tab = at[1];
        const idm = m[1].match(/id="([^"]+)"/);
        if (idm) b.id = idm[1];
        nav.appendChild(b);
      }
      this.appendChild(nav);
    }
    const idRe = /<([a-z0-9]+)[^>]*\bid="([^"]+)"[^>]*>/gi;
    const seen = new Set();
    let im;
    while ((im = idRe.exec(this._html)) !== null) {
      if (seen.has(im[2])) continue;
      seen.add(im[2]);
      const child = new El(im[1]);
      child.id = im[2];
      this.appendChild(child);
    }
  }
  get innerHTML() { return this._html; }
  _walk(out) {
    for (const c of this.children) { out.push(c); c._walk(out); }
  }
  _matches(sel) {
    if (sel.startsWith('#')) return this.id === sel.slice(1);
    return this.tagName.toLowerCase() === sel.toLowerCase();
  }
  querySelectorAll(sel) {
    const all = [];
    this._walk(all);
    const parts = sel.trim().split(/\s+/);
    if (parts.length === 1) return all.filter(n => n._matches(parts[0]));
    if (sel === '#astroApp nav button') {
      const app = all.find(n => n.id === 'astroApp') || (this.id === 'astroApp' ? this : null);
      if (!app) return [];
      const nav = all.find(n => n.tagName === 'NAV');
      return nav ? nav.children.filter(c => c.tagName === 'BUTTON') : [];
    }
    return all.filter(n => n._matches(parts[parts.length - 1]));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

const body = new El('body');
const root = new El('div'); root.id = 'root'; body.appendChild(root);
const sheet = new El('div'); sheet.id = 'sheet'; sheet.hidden = true; body.appendChild(sheet);

const docListeners = {};
global.document = {
  body,
  title: 'Drishti',
  visibilityState: 'visible',
  createElement: tag => new El(tag),
  createDocumentFragment: () => new El('frag'),
  getElementById: id => {
    const all = [body]; body._walk(all);
    return all.find(n => n.id === id) || null;
  },
  querySelector: sel => body.querySelector(sel),
  querySelectorAll: sel => body.querySelectorAll(sel),
  addEventListener: (ev, fn) => { (docListeners[ev] ||= []).push(fn); },
  removeEventListener: (ev, fn) => { if (docListeners[ev]) docListeners[ev] = docListeners[ev].filter(f => f !== fn); },
};

const mkStorage = () => {
  const m = new Map();
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: k => m.delete(k),
  };
};
global.localStorage = mkStorage();
global.sessionStorage = mkStorage();
global.location = { hash: '#astro', search: '', origin: 'https://drishti.ikshana-solutions.com', href: 'https://drishti.ikshana-solutions.com/#astro' };
global.history = { replaceState: () => {} };
global.navigator = { userAgent: 'node-test' };
global.window = global;
global.addEventListener = () => {};
global.removeEventListener = () => {};
global.scrollTo = () => {};
global.document.head = new El('head');
global.API = '';
global.DEVICE = 'dev-smoke';
global.S = { lang: 'en', style: 'north', status: { astrologer_connect: true, plans: { provider_monthly_cents: 999, provider_yearly_cents: 9900, provider_trial_days: 90, rate_min_cents: 30, rate_max_cents: 500 } } };
global.store = { get: (k, d) => d, set: () => {} };
global.render = () => {};
global.closeSheet = () => { sheet.hidden = true; };
global.toast = () => {};
global.$ = s => document.querySelector(s);
global.$$ = s => document.querySelectorAll(s);
global.setInterval = () => 1;
global.clearInterval = () => {};

const activeSession = {
  id: 'sess-live-1',
  status: 'active',
  mode: 'chat',
  seeker_name: 'Neetu',
  question: 'Career outlook?',
  cost_label: '$3.00',
  fee_label: '$0.15',
  net_label: '$2.85',
  started_at: new Date().toISOString(),
  chart: { date: '1990-01-01', time: '09:00', place: { name: 'New Delhi, India', lat: 28.6139, lon: 77.2090, tz: 'Asia/Kolkata' } },
};

localStorage.setItem('dr-astro-token', 'tok-smoke');
localStorage.setItem('dr-astro-status', 'approved');

global.fetch = async (url) => {
  const ok = data => ({ ok: true, status: 200, text: async () => JSON.stringify(data), json: async () => data });
  if (String(url).includes('/api/connect/astro/live')) {
    return ok({ online: true, in_session: true, session: activeSession, ringing: [] });
  }
  if (String(url).includes('/api/connect/astro/earnings')) {
    return ok({
      gross_label: '$15.00', fee_label: '$0.75', net_label: '$14.25', unpaid_label: '$14.25',
      next_payout_at: '2026-12-28T12:00:00+00:00', next_payout_label: '$14.25',
      plan_status: 'trialing', renews_at: '2027-03-20T00:00:00+00:00',
      sessions: [{ id: 's1', mode: 'call', paid: false, ended_at: '2026-12-21T16:00:00+00:00', gross_cents: 1500, platform_cents: 75, astro_cents: 1425 }],
      payouts: [],
    });
  }
  if (String(url).includes('/api/connect/astro/me')) {
    return ok({ name: 'Sheela', status: 'approved', online: true, rate_cents: 300, hours: {} });
  }
  if (String(url).includes('/api/panchang')) {
    return ok({ tithi: { en: 'Shukla' }, nakshatra: { en: 'Rohini' }, tz: 'Asia/Kolkata' });
  }
  if (String(url).includes('/api/horoscope')) {
    return ok({ transits: {} });
  }
  return ok({});
};

const code = fs.readFileSync(path.join(process.cwd(), 'web', 'connect.js'), 'utf8');
eval(code);

(async () => {
  const took = window.DrishtiConnect.takeover();
  if (!took) throw new Error('takeover() did not engage for #astro');
  for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));

  const navBtns = document.querySelectorAll('#astroApp nav button');
  if (navBtns.length !== 4) throw new Error('Expected 4 astro nav buttons, got ' + navBtns.length);
  for (const b of navBtns) {
    if (typeof b.onclick !== 'function') throw new Error('Missing onclick on astro nav button ' + b.dataset.tab);
  }
  const dock = document.getElementById('astroCallDock');
  if (!dock || !dock.isConnected) throw new Error('#astroCallDock was removed or not mounted after openAstroSession');

  const sessBtn = navBtns.find(b => b.dataset.tab === 'sessions');
  sessBtn.onclick();
  const mainEl = document.getElementById('portalBody');
  if (!mainEl || !mainEl.innerHTML.includes('$15.00') || !mainEl.innerHTML.includes('$0.75') || !mainEl.innerHTML.includes('$14.25')) {
    throw new Error('Sessions tab missing $ currency symbols: ' + (mainEl && mainEl.innerHTML));
  }

  const navBtns2 = document.querySelectorAll('#astroApp nav button');
  const setBtn = navBtns2.find(b => b.dataset.tab === 'settings');
  setBtn.onclick();
  const mainEl2 = document.getElementById('portalBody');
  if (!mainEl2 || !mainEl2.innerHTML.includes('$0.30–$5.00')) {
    throw new Error('Settings tab missing $ rate range: ' + (mainEl2 && mainEl2.innerHTML));
  }

  console.log('DOM_SMOKE_OK');
})().catch(e => { console.error(e); process.exit(1); });
'''
    res = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"Node DOM smoke failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    assert "DOM_SMOKE_OK" in res.stdout
