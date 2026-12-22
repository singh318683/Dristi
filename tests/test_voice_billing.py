"""A call is billed only once both people can hear each other, and support can refund a session."""
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
from test_connect import auth, client, fund, seed  # noqa: E402,F401
import connect_store as store  # noqa: E402

BASE = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
ADMIN = {"Authorization": "Bearer admin-test-token"}
ROOT = os.path.join(os.path.dirname(__file__), "..")


def at(monkeypatch, seconds):
    monkeypatch.setattr(store, "now", lambda: BASE + timedelta(seconds=seconds))


def start_call(client, monkeypatch, device="phone", rate=100, key="voice"):
    at(monkeypatch, 0)
    astro_id, token = seed(client, rate=rate)
    fund(device, "wallet_5", "pi_" + key)
    session = client.post("/api/connect/sessions", json={
        "device": device, "astrologer_id": astro_id, "mode": "call", "idempotency_key": key,
    }).json()
    at(monkeypatch, 5)
    active = client.post("/api/connect/sessions/" + session["id"] + "/accept", headers=auth(token)).json()
    return session["id"], astro_id, token, active


def media(client, sid, role, token=None, device="phone", **flags):
    body = {"role": role, "device": device if role == "user" else ""}
    body.update(flags)
    return client.post("/api/connect/sessions/" + sid + "/media", json=body, headers=auth(token) if token else {})


def both_hear(client, sid, token, device="phone"):
    media(client, sid, "user", device=device, sent=True, heard=True)
    return media(client, sid, "astrologer", token, sent=True, heard=True).json()


def beat(client, sid, token, device="phone"):
    client.post("/api/connect/sessions/" + sid + "/heartbeat", json={"role": "astrologer", "device": ""}, headers=auth(token))
    return client.post("/api/connect/sessions/" + sid + "/heartbeat", json={"role": "user", "device": device}).json()


def balance(device="phone"):
    return store.wallet_view(device)["balance_cents"]


def test_accepted_call_waits_for_sound_before_the_clock_starts(client, monkeypatch):
    sid, _astro, _token, active = start_call(client, monkeypatch)
    assert active["status"] == "active" and active["media_state"] == "pending"
    assert active["billing_started_at"] is None and active["cost_cents"] == 0
    at(monkeypatch, 40)
    beat = client.post("/api/connect/sessions/" + sid + "/heartbeat", json={"role": "user", "device": "phone"}).json()
    assert beat["status"] == "active" and beat["elapsed_seconds"] == 0 and beat["cost_cents"] == 0


def test_one_way_audio_never_starts_billing_and_ends_free(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    # The astrologer is sending and hearing, the customer sends but cannot hear.
    media(client, sid, "user", sent=True)
    view = media(client, sid, "astrologer", token, sent=True, heard=True).json()
    assert view["media_state"] == "pending"
    for second in range(10, 5 + 60, 10):
        at(monkeypatch, second)
        assert beat(client, sid, token)["status"] == "active"
    at(monkeypatch, 5 + 61)
    view = beat(client, sid, token)
    assert view["status"] == "ended" and view["end_reason"] == "no_media" and view["cost_cents"] == 0
    assert balance() == 500
    assert client.get("/api/connect/astro/earnings", headers=auth(token)).json()["net_cents"] == 0


def test_sound_both_ways_starts_the_clock_at_that_moment(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 15)
    live = both_hear(client, sid, token)
    assert live["media_state"] == "live" and live["billing_started_at"].startswith("2026-12-10T12:00:15")
    for second in range(40, 15 + 90, 10):
        at(monkeypatch, second)
        beat(client, sid, token)
    at(monkeypatch, 15 + 90)
    view = beat(client, sid, token)
    assert view["elapsed_seconds"] == 90 and view["cost_cents"] == 150
    ended = client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone"}).json()
    assert ended["end_reason"] == "ended" and ended["cost_cents"] == 150
    assert balance() == 350


def test_a_call_shorter_than_thirty_seconds_of_sound_is_free(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 10)
    both_hear(client, sid, token)
    at(monkeypatch, 10 + 29)
    ended = client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone"}).json()
    assert ended["status"] == "ended" and ended["cost_cents"] == 0
    assert balance() == 500
    assert client.get("/api/connect/astro/earnings", headers=auth(token)).json()["net_cents"] == 0


def test_the_free_window_can_be_changed_by_env(client, monkeypatch):
    monkeypatch.setenv("CONNECT_CALL_FREE_SECONDS", "0")
    sid, _astro, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 10)
    both_hear(client, sid, token)
    at(monkeypatch, 10 + 29)
    ended = client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone"}).json()
    assert ended["cost_cents"] == 48


def test_blocked_microphone_ends_the_call_with_no_charge(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 12)
    view = media(client, sid, "astrologer", token, blocked=True).json()
    assert view["status"] == "ended" and view["end_reason"] == "mic_blocked" and view["cost_cents"] == 0
    assert balance() == 500


def test_a_blocked_report_after_sound_is_live_does_not_cancel_the_call(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 10)
    both_hear(client, sid, token)
    view = media(client, sid, "user", blocked=True).json()
    assert view["status"] == "active" and view["media_state"] == "live"


def test_media_reports_need_the_right_person(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    assert media(client, sid, "user", device="stranger", sent=True).status_code == 401
    assert media(client, sid, "astrologer", sent=True).status_code in (401, 403)
    swapped = client.post("/api/connect/sessions/" + sid + "/media", json={"role": "user", "device": "", "sent": True}, headers=auth(token))
    assert swapped.status_code == 401


def test_chat_sessions_are_not_changed_by_the_call_rules(client, monkeypatch):
    at(monkeypatch, 0)
    astro_id, token = seed(client, rate=100)
    fund("phone", "wallet_5", "pi_chat_rules")
    chat = client.post("/api/connect/sessions", json={
        "device": "phone", "astrologer_id": astro_id, "mode": "chat", "idempotency_key": "chat-rules",
    }).json()
    at(monkeypatch, 5)
    active = client.post("/api/connect/sessions/" + chat["id"] + "/accept", headers=auth(token)).json()
    assert active["media_state"] == "na"
    at(monkeypatch, 5 + 20)
    ended = client.post("/api/connect/sessions/" + chat["id"] + "/end", json={"device": "phone"}).json()
    assert ended["cost_cents"] == 33


def _charged_call(client, monkeypatch):
    sid, astro_id, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 10)
    both_hear(client, sid, token)
    at(monkeypatch, 10 + 120)
    ended = client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone"}).json()
    assert ended["cost_cents"] == 200
    return sid, astro_id, token


def test_admin_can_refund_a_charged_session(client, monkeypatch):
    sid, astro_id, token = _charged_call(client, monkeypatch)
    assert balance() == 300
    earned = client.get("/api/connect/astro/earnings", headers=auth(token)).json()
    assert earned["net_cents"] == 190
    assert client.get("/api/connect/admin/sessions").status_code == 401
    assert client.post("/api/connect/admin/sessions/" + sid + "/refund").status_code == 401
    listing = client.get("/api/connect/admin/sessions", headers=ADMIN).json()["sessions"]
    row = [x for x in listing if x["id"] == sid][0]
    assert row["billed_cents"] == 200 and row["can_refund"] is True and row["astrologer_name"] == "Meera Sharma"
    assert row["seconds"] == 120 and row["mode"] == "call"
    done = client.post("/api/connect/admin/sessions/" + sid + "/refund", headers=ADMIN)
    assert done.status_code == 200 and done.json()["refunded_cents"] == 200
    assert balance() == 500
    assert client.get("/api/connect/astro/earnings", headers=auth(token)).json()["net_cents"] == 0
    again = client.post("/api/connect/admin/sessions/" + sid + "/refund", headers=ADMIN)
    assert again.status_code == 409
    assert balance() == 500
    row = [x for x in client.get("/api/connect/admin/sessions", headers=ADMIN).json()["sessions"] if x["id"] == sid][0]
    assert row["can_refund"] is False and row["refunded_cents"] == 200
    activity = store.wallet_view("phone")["activity"]
    assert activity[0]["kind"] == "support_refund" and activity[0]["cents"] == 200


def test_refund_keeps_the_ledger_balanced(client, monkeypatch):
    sid, astro_id, _token = _charged_call(client, monkeypatch)
    client.post("/api/connect/admin/sessions/" + sid + "/refund", headers=ADMIN)
    import db
    with db.connect() as con:
        rows = con.execute("select account, debit_cents, credit_cents from ac_ledger where tx_id=?", ("refund-" + sid,)).fetchall()
    assert sum(r[1] for r in rows) == sum(r[2] for r in rows) == 200
    assert ("wallet:phone", 0, 200) in [tuple(r) for r in rows]


def test_refund_is_refused_for_unfinished_free_or_paid_out_sessions(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    assert client.post("/api/connect/admin/sessions/" + sid + "/refund", headers=ADMIN).status_code == 409
    at(monkeypatch, 10)
    both_hear(client, sid, token)
    at(monkeypatch, 10 + 120)
    client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone"})
    import db
    with db.connect() as con:
        con.execute("update ac_earning set payout_id='po_1' where session_id=?", (sid,))
    refused = client.post("/api/connect/admin/sessions/" + sid + "/refund", headers=ADMIN)
    assert refused.status_code == 409 and balance() == 300
    assert client.post("/api/connect/admin/sessions/nope/refund", headers=ADMIN).status_code == 404


def test_free_session_has_nothing_to_refund(client, monkeypatch):
    sid, _astro, token, _active = start_call(client, monkeypatch)
    at(monkeypatch, 10)
    both_hear(client, sid, token)
    at(monkeypatch, 20)
    client.post("/api/connect/sessions/" + sid + "/end", json={"device": "phone"})
    assert client.post("/api/connect/admin/sessions/" + sid + "/refund", headers=ADMIN).status_code == 409
    row = [x for x in client.get("/api/connect/admin/sessions", headers=ADMIN).json()["sessions"] if x["id"] == sid][0]
    assert row["can_refund"] is False


def test_the_page_checks_the_microphone_and_the_sound_before_billing():
    connect = open(os.path.join(ROOT, "web", "connect.js"), encoding="utf-8").read()
    assert "async function requireMic" in connect and "Microphone blocked. Allow it in settings" in connect
    begin = connect.split("async function begin(id, mode)", 1)[1].split("function clockReading", 1)[0]
    assert begin.index("requireMic()") < begin.index("'/api/connect/sessions'")
    accept = connect.split("data-accept]').forEach", 1)[1].split("function watchIncoming", 1)[0]
    assert accept.index("requireMic()") < accept.index("/accept")
    assert "function startMediaWatch" in connect and "getSenderStats" in connect and "getReceiverStats" in connect
    assert "reportMedia({blocked: true})" in connect and "'/media'" in connect
    assert "media.muted === true" in connect or "media.muted !== true" in connect
    assert "data-refund" in connect and "/api/connect/admin/sessions" in connect
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
eval(src.slice(src.indexOf('function clockReading'), src.indexOf('function paintClock')));
const pending = clockReading({status: 'active', started_at: '2026-12-10T12:00:05+00:00', media_state: 'pending', cost_label: '$0.00'}, Date.parse('2026-12-10T12:00:50+00:00'));
if (pending.ticking || pending.time !== '00:00') process.exit(2);
const live = clockReading({status: 'active', started_at: '2026-12-10T12:00:05+00:00', billing_started_at: '2026-12-10T12:00:15+00:00', media_state: 'live', cost_label: '$0.50'}, Date.parse('2026-12-10T12:01:15+00:00'));
if (!live.ticking || live.time !== '01:00') process.exit(3);
const chat = clockReading({status: 'active', started_at: '2026-12-10T12:00:05+00:00', media_state: 'na', cost_label: '$0.50'}, Date.parse('2026-12-10T12:00:35+00:00'));
if (!chat.ticking || chat.time !== '00:30') process.exit(4);
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(ROOT, "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout

def test_mic_gate_and_audio_checks_behave_with_stubbed_browser_apis():
    script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const tr = (en) => en;
let primedMic = null, primedMicPromise = null, primedMicError = null;
let calls = 0, allow = false;
Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {mediaDevices: {getUserMedia: () => { calls += 1; return allow ? Promise.resolve({getTracks: () => [{stop() {}}]}) : Promise.reject(Object.assign(new Error('denied'), {name: 'NotAllowedError'})); }}}});
global.document = {getElementById: () => ({paused: false, muted: false})};
eval(src.slice(src.indexOf('function releasePrimedMic'), src.indexOf('function preloadLiveKit')));
eval(src.slice(src.indexOf('function micTrackLive'), src.indexOf('function startMediaWatch')));
(async () => {
  let blocked = null;
  try { await requireMic(); } catch (e) { blocked = e; }
  if (!blocked || blocked.code !== 'mic_blocked' || blocked.message.indexOf('Microphone blocked') !== 0 || blocked.message.indexOf('not charged') < 0) process.exit(2);
  if (primedMic || primedMicPromise || primedMicError) process.exit(3);
  allow = true;
  await requireMic();
  if (!primedMic || calls !== 2) process.exit(4);
  const live = {kind: 'audio', mediaStreamTrack: {readyState: 'live', enabled: true, muted: false}, getSenderStats: async () => ({bytesSent: 900})};
  const heard = {kind: 'audio', getReceiverStats: async () => ({bytesReceived: 700})};
  const room = {canPlaybackAudio: true,
    localParticipant: {trackPublications: {forEach(fn) { fn({isMuted: false, track: live}); }}},
    remoteParticipants: {forEach(fn) { fn({trackPublications: {forEach(g) { g({track: heard}); }}}); }}};
  const flow = await readFlow(room);
  if (!flow.micLive || flow.sentBytes !== 900 || flow.heardBytes !== 700 || flow.remoteTracks !== 1 || !flow.playbackOk) process.exit(5);
  live.mediaStreamTrack.muted = true;
  if (micTrackLive(room)) process.exit(6);
  room.canPlaybackAudio = false;
  if ((await readFlow(room)).playbackOk) process.exit(7);
})().catch(e => { console.error(e); process.exit(9); });
"""
    ran = subprocess.run(["node", "-e", script, os.path.join(ROOT, "web", "connect.js")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr or ran.stdout

