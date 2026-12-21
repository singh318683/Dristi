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
