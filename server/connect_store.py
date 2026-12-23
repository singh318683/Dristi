"""Sessions, wallets, and the double-entry ledger.

Postgres row locks are used when DATABASE_URL is Postgres. SQLite, used by tests,
takes the writer lock on the balance update itself. Amounts are integer cents.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import db
import connect_demo
import connect_money as money
import connect_hours
import alerts

log = logging.getLogger("drishti.connect")

PBKDF2_ROUNDS = 50_000
RING_WAIT_SECONDS = 120
HEARTBEAT_TIMEOUT_SECONDS = 90


def _int_env(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def call_free_seconds() -> int:
    """A call whose two-way audio lasted less than this is free. 0 turns the rule off."""
    return _int_env("CONNECT_CALL_FREE_SECONDS", 30)


def no_media_seconds() -> int:
    """How long after Accept a call may wait for two-way audio before it ends free."""
    return _int_env("CONNECT_NO_MEDIA_SECONDS", 60) or 60


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 400, message: str = "", extra: dict | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.message = message or code
        self.extra = extra or {}


def now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime | None = None) -> str:
    return (moment or now()).isoformat()


def _id_col(dialect: str) -> str:
    return "id bigserial primary key" if dialect == "postgres" else "id integer primary key"


def ensure(con) -> None:
    ident = _id_col(con.dialect)
    statements = [
        """create table if not exists ac_astrologer(
            id text primary key,
            email text not null unique,
            password_hash text not null,
            name text not null,
            specialties text not null,
            languages text not null,
            years int not null,
            bio text not null,
            rate_cents int not null default 0,
            rating_tenths int not null default 0,
            photo text not null default '',
            status text not null,
            online int not null default 0,
            stripe_account text,
            plan_status text not null default 'none',
            plan_interval text not null default '',
            trial_ends text,
            period_end text,
            grace_until text,
            stripe_customer text,
            stripe_subscription text,
            trial_used int not null default 0,
            must_change int not null default 0,
            created text not null)""",
        """create table if not exists ac_astro_token(
            token text primary key,
            astrologer_id text not null,
            created text not null)""",
        """create table if not exists ac_wallet(
            device text primary key,
            stripe_cents int not null default 0,
            apple_cents int not null default 0)""",
        f"""create table if not exists ac_ledger(
            {ident},
            tx_id text not null,
            account text not null,
            debit_cents int not null,
            credit_cents int not null,
            reason text not null,
            ref text,
            created text not null)""",
        """create table if not exists ac_payment(
            id text primary key,
            provider text not null,
            product_id text not null,
            device text not null,
            gross_cents int not null,
            created text not null)""",
        """create table if not exists ac_session(
            id text primary key,
            device text not null,
            astrologer_id text not null,
            mode text not null,
            rate_cents int not null,
            status text not null,
            hold_stripe int not null default 0,
            hold_apple int not null default 0,
            billed_cents int not null default 0,
            question text not null default '',
            chart_json text not null default '',
            idem_key text,
            room text,
            end_reason text,
            created_at text not null,
            started_at text,
            ended_at text,
            user_heartbeat text,
            astro_heartbeat text,
            resume_online int not null default 0)""",
        f"""create table if not exists ac_message(
            {ident},
            session_id text not null,
            sender text not null,
            body text not null,
            created text not null)""",
        """create table if not exists ac_payout(
            id text primary key,
            astrologer_id text not null,
            amount_cents int not null,
            stripe_transfer text,
            status text not null,
            created text not null)""",
        """create table if not exists ac_earning(
            session_id text primary key,
            astrologer_id text not null,
            amount_cents int not null,
            platform_cents int not null,
            fee_cents int not null,
            available_at text not null,
            payout_id text)""",
        """create table if not exists ac_block(
            device text not null,
            astrologer_id text not null,
            created text not null,
            primary key(device, astrologer_id))""",
        """create table if not exists ac_report(
            id text primary key,
            device text not null,
            astrologer_id text not null,
            session_id text,
            reason text not null,
            created text not null)""",
        """create table if not exists ac_rating(
            id text primary key,
            session_id text not null unique,
            astrologer_id text not null,
            device text not null,
            stars int not null,
            comment text not null default '',
            created text not null)""",
        """create table if not exists ac_apple_question(
            transaction_id text primary key,
            device text not null,
            state text not null,
            ts text not null,
            consumed_at text)""",
        """create table if not exists ac_demo_device(
            device text primary key,
            created text not null,
            granted_cents int not null default 0)""",
        """create table if not exists ac_favorite(
            device text not null,
            astrologer_id text not null,
            created text not null,
            primary key(device, astrologer_id))""",
        """create table if not exists ac_notify(
            device text not null,
            astrologer_id text not null,
            created text not null,
            last_sent text,
            primary key(device, astrologer_id))""",
        """create table if not exists ac_push_token(
            device text primary key,
            platform text not null,
            token text not null,
            lang text not null default 'en',
            updated text not null)""",
        """create table if not exists ac_invite(
            id text primary key,
            code text not null,
            email text not null,
            name text not null default '',
            created text not null,
            expires text not null,
            opened_at text,
            applied_at text,
            revoked_at text,
            astrologer_id text,
            verify_hash text not null default '',
            verify_expires text,
            verify_attempts int not null default 0,
            verify_sent_at text)""",
        f"""create table if not exists ac_invite_attempt(
            {ident},
            email text not null default '',
            code text not null default '',
            invite_id text not null default '',
            ip text not null default '',
            kind text not null,
            created text not null,
            ok int not null default 0)""",
    ]
    for stmt in statements:
        con.execute(stmt)
    _add_column(con, "ac_astrologer", "must_change", "must_change int not null default 0")
    _add_column(con, "ac_astrologer", "payout_method", "payout_method text not null default ''")
    _add_column(con, "ac_astrologer", "paypal_email", "paypal_email text not null default ''")
    _add_column(con, "ac_payout", "paypal_batch", "paypal_batch text not null default ''")
    _add_column(con, "ac_payout", "manual_method", "manual_method text not null default ''")
    _add_column(con, "ac_payout", "note", "note text not null default ''")
    _add_column(con, "ac_payout", "paypal_status", "paypal_status text not null default ''")
    _add_column(con, "ac_payout", "paypal_item_status", "paypal_item_status text not null default ''")
    _add_column(con, "ac_session", "resume_online", "resume_online int not null default 0")
    _add_column(con, "ac_payment", "refunded_cents", "refunded_cents int not null default 0")
    _add_column(con, "ac_wallet", "demo_cents", "demo_cents int not null default 0")
    _add_column(con, "ac_astrologer", "demo", "demo int not null default 0")
    _add_column(con, "ac_report", "reviewed", "reviewed int not null default 0")
    _add_column(con, "ac_astrologer", "hours", "hours text not null default ''")
    _add_column(con, "ac_session", "media_aware", "media_aware int not null default 0")
    _add_column(con, "ac_session", "user_sent_at", "user_sent_at text")
    _add_column(con, "ac_session", "astro_sent_at", "astro_sent_at text")
    _add_column(con, "ac_session", "user_heard_at", "user_heard_at text")
    _add_column(con, "ac_session", "astro_heard_at", "astro_heard_at text")
    _add_column(con, "ac_session", "media_at", "media_at text")
    _add_column(con, "ac_session", "refunded_cents", "refunded_cents int not null default 0")
    con.execute("create index if not exists ac_notify_astro on ac_notify(astrologer_id)")
    con.execute("create index if not exists ac_push_token_token on ac_push_token(token)")
    con.execute("create unique index if not exists ac_session_idem on ac_session(device, idem_key)")
    con.execute("create index if not exists ac_message_session on ac_message(session_id, id)")
    con.execute("create index if not exists ac_rating_astro on ac_rating(astrologer_id, created)")
    con.execute("create index if not exists ac_ledger_tx on ac_ledger(tx_id)")
    con.execute("create index if not exists ac_ledger_account on ac_ledger(account, id)")
    con.execute("create index if not exists ac_invite_code on ac_invite(code, created)")
    con.execute("create index if not exists ac_invite_email on ac_invite(email, created)")
    con.execute("create index if not exists ac_invite_attempt_email on ac_invite_attempt(email, kind, created)")
    con.execute("create index if not exists ac_invite_attempt_code on ac_invite_attempt(code, kind, created)")
    con.execute("create index if not exists ac_invite_attempt_ip on ac_invite_attempt(ip, kind, created)")
    con.execute("create index if not exists ac_invite_attempt_invite on ac_invite_attempt(invite_id, kind, created)")


def _add_column(con, table: str, column: str, ddl: str) -> None:
    if con.dialect == "sqlite":
        cols = [r[1] for r in con.execute(f"pragma table_info({table})").fetchall()]
        if column not in cols:
            con.execute(f"alter table {table} add column {ddl}")
    else:
        con.execute(f"alter table {table} add column if not exists {ddl}")


def _lock_wallet(con, device: str) -> tuple[int, int]:
    con.execute(
        "insert into ac_wallet(device, stripe_cents, apple_cents) values(?, 0, 0) on conflict(device) do nothing",
        (device,))
    sql = "select stripe_cents, apple_cents from ac_wallet where device=?"
    if con.dialect == "postgres":
        sql += " for update"
    row = con.execute(sql, (device,)).fetchone()
    return int(row[0]), int(row[1])


def _lock_demo(con, device: str) -> int:
    _lock_wallet(con, device)
    sql = "select coalesce(demo_cents, 0) from ac_wallet where device=?"
    if con.dialect == "postgres":
        sql += " for update"
    row = con.execute(sql, (device,)).fetchone()
    return int(row[0] if row else 0)


def _set_demo(con, device: str, cents: int) -> None:
    if int(cents) < 0:
        raise ConnectError("insufficient_balance", 402)
    con.execute("update ac_wallet set demo_cents=? where device=?", (int(cents), device))


def _set_wallet(con, device: str, stripe_cents: int, apple_cents: int) -> None:
    if stripe_cents < 0 or apple_cents < 0:
        raise ConnectError("insufficient_balance", 402)
    con.execute(
        "update ac_wallet set stripe_cents=?, apple_cents=? where device=? and stripe_cents>=0 and apple_cents>=0",
        (int(stripe_cents), int(apple_cents), device))


def _post(con, tx_id: str, entries: list[tuple[str, int, int]], reason: str, ref: str) -> None:
    debit = sum(item[1] for item in entries)
    credit = sum(item[2] for item in entries)
    if debit != credit or debit < 0 or any(d < 0 or c < 0 for _, d, c in entries):
        raise ConnectError("unbalanced", 500)
    created = _iso()
    for account, d, c in entries:
        if d == 0 and c == 0:
            continue
        con.execute(
            "insert into ac_ledger(tx_id, account, debit_cents, credit_cents, reason, ref, created) values(?,?,?,?,?,?,?)",
            (tx_id, account, int(d), int(c), reason, ref, created))


def _signed_label(cents: int) -> str:
    cents = int(cents)
    label = money.money_label(abs(cents))
    if cents > 0:
        return "+" + label
    if cents < 0:
        return "-" + label
    return label


def _wallet_activity(con, device: str, limit: int = 10) -> list[dict]:
    """Wallet lines for this device. Other accounts in the same transaction stay out."""
    account = "wallet:" + (device or "")
    rows = con.execute(
        """select id, debit_cents, credit_cents, reason, ref, created
           from ac_ledger where account=? order by id desc limit ?""",
        (account, int(limit))).fetchall()
    refs = [row[4] for row in rows if row[4]]
    sessions = {}
    if refs:
        marks = ",".join("?" for _ in refs)
        found = con.execute(
            f"select id, mode, end_reason, billed_cents from ac_session where id in ({marks})",
            tuple(refs)).fetchall()
        sessions = {row[0]: {"mode": row[1] or "", "end_reason": row[2] or "", "billed_cents": int(row[3] or 0)} for row in found}
    items = []
    for rid, debit, credit, reason, ref, created in rows:
        debit, credit = int(debit), int(credit)
        session = sessions.get(ref) or {}
        if reason == "wallet_topup" and credit:
            kind, cents = "topup", credit
        elif reason == "session_hold" and debit:
            kind, cents = "hold", -debit
        elif reason == "session_extend" and debit:
            kind, cents = "charge", -debit
        elif reason == "session_settle" and credit:
            kind, cents = "refund", credit
        elif reason == "session_refund" and credit:
            kind, cents = "support_refund", credit
        elif credit:
            kind, cents = "credit", credit
        elif debit:
            kind, cents = "debit", -debit
        else:
            continue
        items.append({
            "id": int(rid),
            "at": created,
            "kind": kind,
            "cents": cents,
            "amount_label": _signed_label(cents),
            "mode": session.get("mode") or "",
            "end_reason": (session.get("end_reason") or "") if kind == "refund" else "",
            "billed_cents": int(session.get("billed_cents") or 0) if kind == "refund" else 0,
        })
    return items


def wallet_view(device: str) -> dict:
    with db.connect() as con:
        ensure(con)
        stripe_cents, apple_cents = _lock_wallet(con, device)
        demo_cents = _lock_demo(con, device)
        activity = _wallet_activity(con, device)
    total = stripe_cents + apple_cents
    return {
        "stripe_cents": stripe_cents,
        "apple_cents": apple_cents,
        "demo_cents": demo_cents,
        "demo_label": money.money_label(demo_cents),
        "balance_cents": total,
        "balance_label": money.money_label(total),
        "activity": activity,
    }


def credit_topup(device: str, provider: str, product_id: str, external_id: str) -> dict:
    if provider not in ("stripe", "apple"):
        raise ConnectError("bad_provider", 400)
    try:
        cents = money.product_cents(product_id)
    except money.MoneyError as e:
        raise ConnectError(e.code, 400) from e
    external_id = (external_id or "").strip()
    device = (device or "").strip()
    if not external_id or not device or len(device) > 200 or len(external_id) > 200:
        raise ConnectError("bad_payment", 400)
    with db.connect() as con:
        ensure(con)
        prior = con.execute("select gross_cents from ac_payment where id=?", (external_id,)).fetchone()
        if prior:
            view = wallet_view_in(con, device)
            view["credited"] = False
            return view
        stripe_cents, apple_cents = _lock_wallet(con, device)
        if provider == "stripe":
            stripe_cents += cents
            entries = [(f"cash:stripe", cents, 0), (f"wallet:{device}", 0, cents)]
        else:
            apple_cents += cents
            entries = [(f"cash:apple", cents, 0), (f"wallet:{device}", 0, cents)]
        _set_wallet(con, device, stripe_cents, apple_cents)
        con.execute(
            "insert into ac_payment(id, provider, product_id, device, gross_cents, created) values(?,?,?,?,?,?)",
            (external_id, provider, product_id, device, cents, _iso()))
        _post(con, "pay-" + external_id, entries, "wallet_topup", external_id)
        view = {"stripe_cents": stripe_cents, "apple_cents": apple_cents, "balance_cents": stripe_cents + apple_cents,
                "balance_label": money.money_label(stripe_cents + apple_cents), "credited": True}
    return view


def wallet_view_in(con, device: str) -> dict:
    stripe_cents, apple_cents = _lock_wallet(con, device)
    total = stripe_cents + apple_cents
    return {"stripe_cents": stripe_cents, "apple_cents": apple_cents, "balance_cents": total, "balance_label": money.money_label(total)}


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), PBKDF2_ROUNDS).hex()
    return f"pbkdf2${salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, salt, digest = stored.split("$", 2)
    except ValueError:
        return False
    if kind != "pbkdf2":
        return False
    candidate = hash_password(password, salt).split("$", 2)[2]
    return hmac.compare_digest(candidate, digest)


def _json_list(value) -> str:
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",") if p.strip()]
    else:
        parts = [str(p).strip() for p in (value or []) if str(p).strip()]
    return json.dumps(parts[:8])


def _clean_application(email: str, password: str, name: str, specialties, languages, years: int, bio: str, rate_cents: int, photo: str) -> dict:
    email = (email or "").strip().lower()
    name = (name or "").strip()
    if "@" not in email or len(password or "") < 8 or len(name) < 2 or " " in email or email.count("@") != 1:
        raise ConnectError("bad_application", 400)
    local, domain = email.split("@", 1)
    if not local or "." not in domain or len(email) > 200:
        raise ConnectError("bad_application", 400)
    years = int(years)
    if years < 0 or years > 80:
        raise ConnectError("bad_application", 400)
    try:
        rate = money.check_rate(rate_cents)
    except money.MoneyError as e:
        raise ConnectError(e.code, 400) from e
    return {
        "email": email, "password": password, "name": name[:80], "specialties": specialties, "languages": languages,
        "years": years, "bio": (bio or "")[:500], "rate": rate, "photo": (photo or "").strip()[:200000],
    }


def apply_astrologer(email: str, password: str, name: str, specialties, languages, years: int, bio: str, rate_cents: int,
                     photo: str = "", invite_code: str = "", verification_code: str = "", client_ip: str = "") -> dict:
    """Create a pending astrologer, but only for the email an invite was sent to.

    Without a verification code this sends a 6-digit code to that email and does not
    create an account. The account is created only when the code comes back and matches.
    """
    cleaned = _clean_application(email, password, name, specialties, languages, years, bio, rate_cents, photo)
    raw_code = (invite_code or "").strip()
    if not raw_code:
        raise ConnectError("invite_required", 403)
    code = normalize_invite_code(raw_code)
    if not code:
        _note_unlock_failure(cleaned["email"], raw_code[:40], client_ip)
        raise ConnectError("invite_invalid", 400)

    error = None
    result = None
    send_job = None
    try:
        with db.connect() as con:
            ensure(con)
            if _over_unlock_limit(con, cleaned["email"], code, client_ip):
                error = ConnectError("too_many_attempts", 429)
            else:
                row = _pick_invite(con, code, lock=True)
                if row is None:
                    _record_attempt(con, cleaned["email"], code, "unlock", ok=0, ip=client_ip)
                    error = ConnectError("invite_invalid", 400)
                elif not _same_text(row["email"], cleaned["email"]):
                    _record_attempt(con, cleaned["email"], code, "unlock", ok=0, ip=client_ip)
                    error = ConnectError("invite_mismatch", 400)
                else:
                    status = invite_status(row)
                    if status == "revoked":
                        error = ConnectError("invite_revoked", 400)
                    elif status == "expired":
                        error = ConnectError("invite_expired", 400)
                    elif status == "applied":
                        error = ConnectError("invite_used", 409)
                    elif con.execute("select id from ac_astrologer where email=?", (cleaned["email"],)).fetchone():
                        error = ConnectError("email_taken", 409)
                    else:
                        _mark_opened(con, row)
                        supplied = _digits(verification_code)
                        if not supplied:
                            send_job, result, error = _prepare_verification(con, row, cleaned["name"])
                        else:
                            mismatch = _check_verification(con, row, supplied)
                            if mismatch:
                                error = mismatch
                            else:
                                result = _insert_pending(con, cleaned)
                                _consume_invite(con, row["id"], result["id"], cleaned["email"])
    except ConnectError:
        raise
    except Exception as err:
        if _is_unique(err):
            raise ConnectError("email_taken", 409) from err
        raise
    if error:
        raise error
    if send_job:
        if not alerts.send_verification(send_job["email"], send_job["name"], send_job["code"]):
            with db.connect() as con:
                ensure(con)
                con.execute(
                    "update ac_invite set verify_hash='', verify_expires='', verify_attempts=0 where id=?",
                    (send_job["invite_id"],))
            raise ConnectError("verification_unavailable", 503)
        return {"verification_required": True, "email": cleaned["email"], "already_sent": False}
    if result and result.get("verification_required"):
        return result
    try:
        alerts.application_email({
            "name": cleaned["name"], "email": cleaned["email"], "languages": cleaned["languages"],
            "specialties": cleaned["specialties"], "years": cleaned["years"], "bio": cleaned["bio"],
            "rate_label": money.money_label(cleaned["rate"], True), "photo": cleaned["photo"],
            "created": result.get("created", "") if result else "",
        })
    except Exception:  # noqa: BLE001 - the email must never undo or fail an application
        pass
    if result:
        result.pop("created", None)
    return result


# Invite codes are short on purpose (DRS-4821). Guessing is limited by the counters
# below, and an application still needs a code mailed to the invited inbox.
INVITE_DAYS = 14
UNLOCK_FAIL_LIMIT = 8
UNLOCK_CODE_LIMIT = 20
UNLOCK_IP_LIMIT = 40
UNLOCK_WINDOW_SECONDS = 15 * 60
VERIFY_TTL_SECONDS = 15 * 60
VERIFY_SEND_GAP_SECONDS = 60
VERIFY_SEND_LIMIT = 5
VERIFY_SEND_WINDOW_SECONDS = 60 * 60
VERIFY_ATTEMPT_LIMIT = 5
VERIFY_FAIL_LIMIT = 10
VERIFY_FAIL_WINDOW_SECONDS = 60 * 60

_INVITE_COLS = (
    "id", "code", "email", "name", "created", "expires", "opened_at", "applied_at",
    "revoked_at", "astrologer_id", "verify_hash", "verify_expires", "verify_attempts", "verify_sent_at",
)


def issue_invite_code() -> str:
    return f"DRS-{secrets.randbelow(10000):04d}"


def issue_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def normalize_invite_code(raw: str) -> str:
    text = "".join(ch for ch in (raw or "").upper() if ch.isalnum())
    if text.startswith("DRS") and len(text) == 7 and text[3:].isdigit():
        return "DRS-" + text[3:]
    return ""


def _digits(raw: str) -> str:
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    return digits if len(digits) == 6 else ""


def _same_text(left: str, right: str) -> bool:
    a = (left or "").encode()
    b = (right or "").encode()
    if len(a) != len(b):
        return False
    return hmac.compare_digest(a, b)


def _invite_from_row(row) -> dict:
    return dict(zip(_INVITE_COLS, row))


def invite_status(row: dict, moment: datetime | None = None) -> str:
    moment = moment or now()
    if row.get("revoked_at"):
        return "revoked"
    if row.get("applied_at") or row.get("astrologer_id"):
        return "applied"
    exp = _parse(row.get("expires"))
    if exp is None or exp <= moment:
        return "expired"
    if row.get("opened_at"):
        return "opened"
    return "sent"


def _invite_public(row: dict) -> dict:
    status = invite_status(row)
    return {
        "id": row["id"],
        "code": row["code"],
        "email": row["email"],
        "name": row["name"],
        "status": status,
        "created": row["created"],
        "expires": row["expires"],
        "opened_at": row.get("opened_at") or "",
        "applied_at": row.get("applied_at") or "",
        "link": alerts.join_page_url(row["code"]),
    }


def _valid_invite_email(email: str) -> str:
    email = (email or "").strip().lower()
    if " " in email or email.count("@") != 1 or len(email) > 200:
        return ""
    local, domain = email.split("@", 1)
    if not local or "." not in domain:
        return ""
    return email


def _hash_verification(code: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()
    return f"sha256${salt}${digest}"


def _verification_matches(code: str, stored: str) -> bool:
    try:
        kind, salt, digest = (stored or "").split("$", 2)
    except ValueError:
        return False
    if kind != "sha256" or not salt or len(digest) != 64:
        return False
    candidate = _hash_verification(code, salt).split("$", 2)[2]
    return hmac.compare_digest(candidate, digest)


def _is_unique(err: BaseException) -> bool:
    if isinstance(err, sqlite3.IntegrityError):
        return True
    return getattr(err, "sqlstate", None) == "23505" or err.__class__.__name__ == "UniqueViolation"


def _count_attempts(con, *, kind: str, seconds: int, email: str = "", code: str = "", ip: str = "", invite_id: str = "",
                    failures_only: bool = True) -> int:
    cutoff = _iso(now() - timedelta(seconds=seconds))
    ok_sql = " and ok=0" if failures_only else ""
    if email:
        sql = "select count(*) from ac_invite_attempt where kind=? and email=? and created>?" + ok_sql
        params = (kind, email, cutoff)
    elif code:
        sql = "select count(*) from ac_invite_attempt where kind=? and code=? and created>?" + ok_sql
        params = (kind, code, cutoff)
    elif ip:
        sql = "select count(*) from ac_invite_attempt where kind=? and ip=? and created>?" + ok_sql
        params = (kind, ip, cutoff)
    else:
        sql = "select count(*) from ac_invite_attempt where kind=? and invite_id=? and created>?" + ok_sql
        params = (kind, invite_id, cutoff)
    row = con.execute(sql, params).fetchone()
    return int(row[0] if row else 0)


def _record_attempt(con, email: str, code: str, kind: str, *, ok: int = 0, ip: str = "", invite_id: str = "") -> None:
    cutoff = _iso(now() - timedelta(days=2))
    con.execute("delete from ac_invite_attempt where created<?", (cutoff,))
    con.execute(
        "insert into ac_invite_attempt(email, code, invite_id, ip, kind, created, ok) values(?,?,?,?,?,?,?)",
        ((email or "")[:200], (code or "")[:40], invite_id or "", (ip or "")[:80], kind, _iso(), 1 if ok else 0))


def _over_unlock_limit(con, email: str, code: str, ip: str) -> bool:
    if _count_attempts(con, kind="unlock", seconds=UNLOCK_WINDOW_SECONDS, email=email) >= UNLOCK_FAIL_LIMIT:
        return True
    if code and _count_attempts(con, kind="unlock", seconds=UNLOCK_WINDOW_SECONDS, code=code) >= UNLOCK_CODE_LIMIT:
        return True
    if ip and _count_attempts(con, kind="unlock", seconds=UNLOCK_WINDOW_SECONDS, ip=ip) >= UNLOCK_IP_LIMIT:
        return True
    return False


def _note_unlock_failure(email: str, code: str, ip: str) -> None:
    """Count a bad code shape. Already-over-limit callers still get the limit error, not a new row."""
    with db.connect() as con:
        ensure(con)
        if _over_unlock_limit(con, email, normalize_invite_code(code) or code[:40], ip):
            raise ConnectError("too_many_attempts", 429)
        _record_attempt(con, email, normalize_invite_code(code) or code[:40], "unlock", ip=ip)


def _select_invites(con, code: str, lock: bool) -> list[dict]:
    sql = "select " + ", ".join(_INVITE_COLS) + " from ac_invite where code=? order by created desc"
    if lock and con.dialect == "postgres":
        sql += " for update"
    return [_invite_from_row(row) for row in con.execute(sql, (code,)).fetchall()]


def _pick_invite(con, code: str, lock: bool = False) -> dict | None:
    rows = _select_invites(con, code, lock)
    for row in rows:
        if invite_status(row) in ("sent", "opened"):
            return row
    return rows[0] if rows else None


def _mark_opened(con, row: dict) -> None:
    if row.get("opened_at"):
        return
    stamp = _iso()
    con.execute("update ac_invite set opened_at=? where id=? and opened_at is null", (stamp, row["id"]))
    row["opened_at"] = stamp


def _insert_pending(con, cleaned: dict) -> dict:
    astro_id = "astro_" + secrets.token_hex(8)
    created = _iso()
    con.execute(
        """insert into ac_astrologer(id, email, password_hash, name, specialties, languages, years, bio, rate_cents, rating_tenths, photo, status, online, created)
           values(?,?,?,?,?,?,?,?,?,0,?,'pending',0,?)""",
        (astro_id, cleaned["email"], hash_password(cleaned["password"]), cleaned["name"], _json_list(cleaned["specialties"]),
         _json_list(cleaned["languages"]), cleaned["years"], cleaned["bio"], cleaned["rate"], cleaned["photo"], created))
    return {
        "id": astro_id, "status": "pending", "rate_cents": cleaned["rate"],
        "rate_label": money.money_label(cleaned["rate"], True), "created": created,
    }


def _consume_invite(con, invite_id: str, astro_id: str, email: str) -> None:
    stamp = _iso()
    con.execute(
        "update ac_invite set applied_at=?, astrologer_id=?, verify_hash='', verify_expires='', verify_attempts=0 where id=?",
        (stamp, astro_id, invite_id))
    con.execute(
        """update ac_invite set applied_at=?, astrologer_id=?
           where email=? and id<>? and applied_at is null and revoked_at is null""",
        (stamp, astro_id, email, invite_id))


def _prepare_verification(con, row: dict, name: str):
    """(send_job or None, result or None, error or None). A new code is mailed only when send_job is set."""
    if _count_attempts(con, kind="verify_send", seconds=VERIFY_SEND_WINDOW_SECONDS, invite_id=row["id"], failures_only=False) >= VERIFY_SEND_LIMIT:
        return None, None, ConnectError("too_many_attempts", 429)
    expires = _parse(row.get("verify_expires"))
    sent = _parse(row.get("verify_sent_at"))
    live = bool(row.get("verify_hash")) and expires is not None and expires > now()
    if live and sent is not None and (now() - sent).total_seconds() < VERIFY_SEND_GAP_SECONDS:
        return None, {"verification_required": True, "email": row["email"], "already_sent": True}, None
    code = issue_verification_code()
    con.execute(
        "update ac_invite set verify_hash=?, verify_expires=?, verify_attempts=0, verify_sent_at=? where id=?",
        (_hash_verification(code), _iso(now() + timedelta(seconds=VERIFY_TTL_SECONDS)), _iso(), row["id"]))
    _record_attempt(con, row["email"], "", "verify_send", ok=1, invite_id=row["id"])
    return {"invite_id": row["id"], "email": row["email"], "name": name, "code": code}, None, None


def _check_verification(con, row: dict, supplied: str):
    """None when the code matches. A ConnectError when it does not. Writes are committed by the caller."""
    if _count_attempts(con, kind="verify_fail", seconds=VERIFY_FAIL_WINDOW_SECONDS, invite_id=row["id"]) >= VERIFY_FAIL_LIMIT:
        return ConnectError("too_many_attempts", 429)
    expires = _parse(row.get("verify_expires"))
    if not row.get("verify_hash") or expires is None or expires <= now():
        return ConnectError("verification_expired", 400)
    if int(row.get("verify_attempts") or 0) >= VERIFY_ATTEMPT_LIMIT:
        return ConnectError("verification_locked", 429)
    if not _verification_matches(supplied, row["verify_hash"]):
        attempts = int(row.get("verify_attempts") or 0) + 1
        if attempts >= VERIFY_ATTEMPT_LIMIT:
            con.execute("update ac_invite set verify_hash='', verify_expires='', verify_attempts=? where id=?", (attempts, row["id"]))
            _record_attempt(con, row["email"], "", "verify_fail", invite_id=row["id"])
            return ConnectError("verification_locked", 429)
        con.execute("update ac_invite set verify_attempts=? where id=?", (attempts, row["id"]))
        _record_attempt(con, row["email"], "", "verify_fail", invite_id=row["id"])
        return ConnectError("bad_verification", 400)
    con.execute("update ac_invite set verify_hash='', verify_expires='', verify_attempts=0 where id=?", (row["id"],))
    return None


def check_invite(email: str, code: str, client_ip: str = "") -> dict:
    """Confirm email + code and mark the invite opened. Does not consume it."""
    email = _valid_invite_email(email)
    if not email:
        raise ConnectError("bad_application", 400)
    raw = (code or "").strip()
    normalized = normalize_invite_code(raw)
    if not normalized:
        if raw:
            _note_unlock_failure(email, raw, client_ip)
        raise ConnectError("invite_invalid", 400)
    with db.connect() as con:
        ensure(con)
        if _over_unlock_limit(con, email, normalized, client_ip):
            raise ConnectError("too_many_attempts", 429)
        row = _pick_invite(con, normalized, lock=True)
        if row is None:
            _record_attempt(con, email, normalized, "unlock", ip=client_ip)
            error = ConnectError("invite_invalid", 400)
        elif not _same_text(row["email"], email):
            _record_attempt(con, email, normalized, "unlock", ip=client_ip)
            error = ConnectError("invite_mismatch", 400)
        else:
            error = None
            status = invite_status(row)
            if status not in ("sent", "opened"):
                if con.execute("select id from ac_astrologer where email=?", (email,)).fetchone() and status != "revoked":
                    error = ConnectError("invite_used", 409)
                else:
                    error = {
                        "revoked": ConnectError("invite_revoked", 400),
                        "expired": ConnectError("invite_expired", 400),
                        "applied": ConnectError("invite_used", 409),
                    }.get(status, ConnectError("invite_invalid", 400))
            elif con.execute("select id from ac_astrologer where email=?", (email,)).fetchone():
                error = ConnectError("invite_used", 409)
            else:
                _mark_opened(con, row)
                return {"ok": True, "email": row["email"], "name": row["name"], "expires": row["expires"], "code": row["code"]}
    raise error


def create_invite(email: str, name: str = "", send_email: bool = True) -> dict:
    email = _valid_invite_email(email)
    if not email:
        raise ConnectError("bad_email", 400)
    name = (name or "").strip()[:80]
    with db.connect() as con:
        ensure(con)
        if con.execute("select id from ac_astrologer where email=?", (email,)).fetchone():
            raise ConnectError("email_taken", 409)
        moment = now()
        con.execute(
            """update ac_invite set revoked_at=?
               where email=? and applied_at is null and revoked_at is null and expires>?""",
            (_iso(moment), email, _iso(moment)))
        code = ""
        for _ in range(30):
            candidate = issue_invite_code()
            chosen = _pick_invite(con, candidate)
            if chosen is None or invite_status(chosen) not in ("sent", "opened"):
                code = candidate
                break
        if not code:
            raise ConnectError("invite_unavailable", 503)
        invite_id = "inv_" + secrets.token_hex(8)
        created = _iso(moment)
        expires = _iso(moment + timedelta(days=INVITE_DAYS))
        con.execute(
            """insert into ac_invite(id, code, email, name, created, expires, verify_hash, verify_attempts)
               values(?,?,?,?,?,?, '', 0)""",
            (invite_id, code, email, name, created, expires))
        row = _invite_from_row(con.execute(
            "select " + ", ".join(_INVITE_COLS) + " from ac_invite where id=?", (invite_id,)).fetchone())
    subject, text = alerts.invite_letter(name, email, code, INVITE_DAYS)
    sent = False
    if send_email:
        try:
            sent = alerts.send(subject, text, to=email, default_from=alerts.DEFAULT_TO, reply_to=alerts.DEFAULT_TO, wait=alerts.APPROVAL_WAIT) if alerts.configured() else False
        except Exception:  # noqa: BLE001 - the admin still needs the code on screen
            sent = False
    view = _invite_public(row)
    view["email_subject"] = subject
    view["email_text"] = text
    view["email_sent"] = bool(sent)
    return view


def list_invites(limit: int = 100) -> list[dict]:
    limit = max(1, min(int(limit or 100), 200))
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            "select " + ", ".join(_INVITE_COLS) + " from ac_invite order by created desc limit ?",
            (limit,)).fetchall()
    return [_invite_public(_invite_from_row(row)) for row in rows]


def revoke_invite(invite_id: str) -> dict:
    invite_id = (invite_id or "").strip()
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            "select " + ", ".join(_INVITE_COLS) + " from ac_invite where id=?", (invite_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        item = _invite_from_row(row)
        status = invite_status(item)
        if status == "applied":
            raise ConnectError("invite_used", 409)
        if status != "revoked":
            stamp = _iso()
            con.execute("update ac_invite set revoked_at=? where id=?", (stamp, invite_id))
            item["revoked_at"] = stamp
    return _invite_public(item)


def astro_login(email: str, password: str) -> dict:
    email = (email or "").strip().lower()
    with db.connect() as con:
        ensure(con)
        _sync_demo(con)
        row = con.execute("select id, password_hash, name, status, must_change from ac_astrologer where email=?", (email,)).fetchone()
        if not row or row[3] == "deleted" or not check_password(password or "", row[1]):
            raise ConnectError("unauthorized", 401)
        token = secrets.token_urlsafe(32)
        con.execute("insert into ac_astro_token(token, astrologer_id, created) values(?,?,?)", (token, row[0], _iso()))
    return {"token": token, "astrologer_id": row[0], "name": row[2], "status": row[3], "must_change": bool(row[4])}


def astro_from_token(token: str) -> str:
    token = (token or "").strip()
    if not token:
        raise ConnectError("unauthorized", 401)
    with db.connect() as con:
        ensure(con)
        row = con.execute("select astrologer_id from ac_astro_token where token=?", (token,)).fetchone()
    if not row:
        raise ConnectError("unauthorized", 401)
    return row[0]


def password_must_change(astrologer_id: str) -> bool:
    with db.connect() as con:
        ensure(con)
        row = con.execute("select must_change from ac_astrologer where id=?", (astrologer_id,)).fetchone()
    return bool(row and row[0])


def _temporary_password() -> str:
    while True:
        value = secrets.token_urlsafe(9)
        if len(value) >= 8:
            return value


def reset_astro_password(astrologer_id: str) -> dict:
    protect_demo(astrologer_id)
    temporary = _temporary_password()
    with db.connect() as con:
        ensure(con)
        row = con.execute("select id from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        con.execute(
            "update ac_astrologer set password_hash=?, must_change=1 where id=?",
            (hash_password(temporary), astrologer_id))
        con.execute("delete from ac_astro_token where astrologer_id=?", (astrologer_id,))
    return {"id": astrologer_id, "temporary_password": temporary}


def change_astro_password(astrologer_id: str, password: str) -> dict:
    protect_demo(astrologer_id)
    password = password or ""
    if len(password) < 8:
        raise ConnectError("bad_password", 400)
    with db.connect() as con:
        ensure(con)
        row = con.execute("select id from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        con.execute(
            "update ac_astrologer set password_hash=?, must_change=0 where id=?",
            (hash_password(password), astrologer_id))
    return {"ok": True}


def _plan_live(status: str, trial_ends: str | None, period_end: str | None, grace_until: str | None, moment: datetime | None = None) -> bool:
    moment = moment or now()
    if status == "trialing":
        end = _parse(trial_ends)
        return end is not None and end > moment
    if status == "active":
        end = _parse(period_end)
        return end is None or end > moment
    if status == "past_due":
        grace = _parse(grace_until)
        return grace is not None and grace > moment
    return False


def set_online(astrologer_id: str, online: bool) -> dict:
    if _is_demo(astrologer_id):
        return {"online": True}
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            "select status, plan_status, trial_ends, period_end, grace_until from ac_astrologer where id=?",
            (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        if row[0] != "approved":
            raise ConnectError("not_approved", 403)
        if online and not _plan_live(row[1], row[2], row[3], row[4]):
            raise ConnectError("plan_required", 402)
        con.execute("update ac_astrologer set online=? where id=?", (1 if online else 0, astrologer_id))
    return {"online": bool(online)}


MIN_RATINGS = 3


def rating_tenths_avg(count: int, total: int) -> int:
    """Average stars in tenths, rounded half up, using integers only."""
    if count <= 0:
        return 0
    return (total * 20 + count) // (2 * count)


def rating_text(count: int, total: int) -> str:
    """"4.6 ★ (12)" once there are enough ratings, otherwise "New"."""
    if count < MIN_RATINGS:
        return "New"
    tenths = rating_tenths_avg(count, total)
    return f"{tenths // 10}.{tenths % 10} ★ ({count})"


def _rating_stats(con) -> dict:
    rows = con.execute("select astrologer_id, count(*), sum(stars) from ac_rating group by astrologer_id").fetchall()
    return {r[0]: (int(r[1]), int(r[2] or 0)) for r in rows}


def _astro_public(row, stats: dict | None = None) -> dict:
    astro_id, name, specialties, languages, years, rate_cents, rating, online, status = row[:9]
    photo = row[9] if len(row) > 9 else ""
    count, total = (stats or {}).get(astro_id, (0, 0))
    specs = json.loads(specialties or "[]")
    langs = json.loads(languages or "[]")
    return {
        "id": astro_id,
        "name": name,
        "initial": (name[:1] or "?").upper(),
        "photo": photo or "",
        "specialties": specs,
        "languages": langs,
        "years": years,
        "rate_cents": rate_cents,
        "rate_label": money.money_label(rate_cents, per_minute=True),
        "rating_tenths": rating,
        "rating_label": rating_text(count, total),
        "rating_count": count,
        "rating_avg": (rating_tenths_avg(count, total) / 10) if count >= MIN_RATINGS else None,
        "online": bool(online),
        "status": status,
    }


def _with_hours(card: dict, hours_text: str | None, viewer_tz: str | None) -> dict:
    label = connect_hours.summary(connect_hours.load(hours_text), viewer_tz)
    card["hours_label"] = label["en"]
    card["hours_label_hi"] = label["hi"]
    return card


def _follows(con, device: str) -> tuple[set, set]:
    favs = {r[0] for r in con.execute("select astrologer_id from ac_favorite where device=?", (device,)).fetchall()}
    notes = {r[0] for r in con.execute("select astrologer_id from ac_notify where device=?", (device,)).fetchall()}
    return favs, notes


def list_astrologers(device: str, viewer_tz: str | None = None) -> list[dict]:
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select id, name, specialties, languages, years, rate_cents, rating_tenths, online, status, photo,
                      plan_status, trial_ends, period_end, grace_until, hours
               from ac_astrologer where status='approved' and online=1 and rate_cents>0
               and id not in (select astrologer_id from ac_block where device=?)
               order by name""",
            (device,)).fetchall()
        moment = now()
        visible = [row for row in rows if row[0] != connect_demo.DEMO_ID and _plan_live(row[10], row[11], row[12], row[13], moment)]
        stats = _rating_stats(con)
        favs, notes = _follows(con, device)
        listed = [_with_hours(_astro_public(row, stats), row[14], viewer_tz) for row in visible]
        if _demo_visible(con, device) and not _demo_blocked(con, device):
            demo = _demo_row(con)
            if demo:
                card = _with_hours(_astro_public(demo, stats), "", viewer_tz)
                card["demo"] = True
                card["online"] = True
                listed.append(card)
    for card in listed:
        card["favorite"] = card["id"] in favs
        card["notify"] = card["id"] in notes
    return listed


def favorite_astrologers(device: str, viewer_tz: str | None = None) -> list[dict]:
    """This device's favourites, online or not. Removed, suspended and blocked ones are left out."""
    device = (device or "").strip()
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select a.id, a.name, a.specialties, a.languages, a.years, a.rate_cents, a.rating_tenths, a.online,
                      a.status, a.photo, a.plan_status, a.trial_ends, a.period_end, a.grace_until, a.hours
               from ac_favorite f join ac_astrologer a on a.id=f.astrologer_id
               where f.device=? and a.status='approved'
               and a.id not in (select astrologer_id from ac_block where device=?)
               order by f.created""",
            (device, device)).fetchall()
        demo_ok = _demo_visible(con, device) and not _demo_blocked(con, device)
        stats = _rating_stats(con)
        _, notes = _follows(con, device)
        moment = now()
        out = []
        for row in rows:
            demo = row[0] == connect_demo.DEMO_ID
            if demo and not demo_ok:
                continue
            card = _with_hours(_astro_public(row, stats), row[14], viewer_tz)
            card["online"] = True if demo else bool(row[7] and int(row[5]) > 0 and _plan_live(row[10], row[11], row[12], row[13], moment))
            card["favorite"] = True
            card["notify"] = row[0] in notes
            if demo:
                card["demo"] = True
            out.append(card)
    return out


def _check_device(device: str) -> str:
    device = (device or "").strip()
    if not device or len(device) > 200:
        raise ConnectError("bad_device", 400)
    return device


def _followable(con, device: str, astrologer_id: str) -> None:
    row = con.execute("select status from ac_astrologer where id=?", (astrologer_id,)).fetchone()
    if not row or row[0] != "approved":
        raise ConnectError("unavailable", 404)
    if astrologer_id == connect_demo.DEMO_ID and not _demo_visible(con, device):
        raise ConnectError("unavailable", 404)


def set_favorite(device: str, astrologer_id: str, favorite: bool) -> dict:
    """Saving a favourite also turns on "notify me when online". Removing it turns both off."""
    device = _check_device(device)
    with db.connect() as con:
        ensure(con)
        if favorite:
            _followable(con, device, astrologer_id)
            created = _iso()
            con.execute("insert into ac_favorite(device, astrologer_id, created) values(?,?,?) on conflict(device, astrologer_id) do nothing",
                        (device, astrologer_id, created))
            con.execute("insert into ac_notify(device, astrologer_id, created) values(?,?,?) on conflict(device, astrologer_id) do nothing",
                        (device, astrologer_id, created))
        else:
            con.execute("delete from ac_favorite where device=? and astrologer_id=?", (device, astrologer_id))
            con.execute("delete from ac_notify where device=? and astrologer_id=?", (device, astrologer_id))
        notify = bool(con.execute("select 1 from ac_notify where device=? and astrologer_id=?",
                                  (device, astrologer_id)).fetchone())
    return {"astrologer_id": astrologer_id, "favorite": bool(favorite), "notify": notify}


def set_notify(device: str, astrologer_id: str, notify: bool) -> dict:
    device = _check_device(device)
    with db.connect() as con:
        ensure(con)
        if notify:
            _followable(con, device, astrologer_id)
            con.execute("insert into ac_notify(device, astrologer_id, created) values(?,?,?) on conflict(device, astrologer_id) do nothing",
                        (device, astrologer_id, _iso()))
        else:
            con.execute("delete from ac_notify where device=? and astrologer_id=?", (device, astrologer_id))
    return {"astrologer_id": astrologer_id, "notify": bool(notify)}


PUSH_PLATFORMS = ("android", "ios")


def register_push(device: str, platform: str, token: str, lang: str = "en") -> dict:
    """One token per device. An empty token removes it. A token moves with a reinstall."""
    device = _check_device(device)
    platform = (platform or "").strip().lower()
    token = (token or "").strip()
    if platform not in PUSH_PLATFORMS:
        raise ConnectError("bad_platform", 400)
    if len(token) > 4096 or any(c.isspace() for c in token):
        raise ConnectError("bad_token", 400)
    lang = "hi" if (lang or "").strip().lower() == "hi" else "en"
    with db.connect() as con:
        ensure(con)
        if not token:
            con.execute("delete from ac_push_token where device=?", (device,))
            return {"registered": False}
        con.execute("delete from ac_push_token where token=? and device<>?", (token, device))
        con.execute(
            """insert into ac_push_token(device, platform, token, lang, updated) values(?,?,?,?,?)
               on conflict(device) do update set platform=excluded.platform, token=excluded.token,
               lang=excluded.lang, updated=excluded.updated""",
            (device, platform, token, lang, _iso()))
    return {"registered": True}


def drop_push_token(token: str) -> None:
    with db.connect() as con:
        ensure(con)
        con.execute("delete from ac_push_token where token=?", ((token or "").strip(),))


def claim_online_pushes(astrologer_id: str, platforms, throttle_hours: float = 3.0) -> list[dict]:
    """Devices to tell that this astrologer is online. Marks them sent, so each device
    hears about one astrologer at most once per throttle window."""
    platforms = [p for p in (platforms or ()) if p in PUSH_PLATFORMS]
    if not platforms:
        return []
    moment = now()
    cutoff = _iso(moment - timedelta(hours=throttle_hours))
    marks = ",".join("?" for _ in platforms)
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            f"""select n.device, p.platform, p.token, p.lang from ac_notify n
                join ac_push_token p on p.device=n.device
                where n.astrologer_id=? and p.platform in ({marks})
                and (n.last_sent is null or n.last_sent < ?)
                and n.device not in (select device from ac_block where astrologer_id=?)""",
            (astrologer_id, *platforms, cutoff, astrologer_id)).fetchall()
        stamp = _iso(moment)
        for row in rows:
            con.execute("update ac_notify set last_sent=? where device=? and astrologer_id=?",
                        (stamp, row[0], astrologer_id))
    return [{"device": r[0], "platform": r[1], "token": r[2], "lang": r[3]} for r in rows]


def astro_name(astrologer_id: str) -> str:
    with db.connect() as con:
        ensure(con)
        row = con.execute("select name from ac_astrologer where id=?", (astrologer_id,)).fetchone()
    return row[0] if row else ""


def is_online(astrologer_id: str) -> bool:
    with db.connect() as con:
        ensure(con)
        row = con.execute("select online from ac_astrologer where id=?", (astrologer_id,)).fetchone()
    return bool(row and row[0])


def set_hours(astrologer_id: str, raw) -> dict:
    protect_demo(astrologer_id)
    try:
        hours = connect_hours.normalize(raw)
    except connect_hours.HoursError as e:
        raise ConnectError(str(e), 400) from e
    with db.connect() as con:
        ensure(con)
        row = con.execute("select id from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        con.execute("update ac_astrologer set hours=? where id=?", (connect_hours.dump(hours), astrologer_id))
    label = connect_hours.summary(hours)
    return {"hours": hours, "hours_label": label["en"], "hours_label_hi": label["hi"]}


def _plan_words(status: str, interval: str, trial_ends, period_end) -> str:
    status = (status or "none").strip()
    interval = (interval or "").strip()
    kind = "Yearly" if interval == "year" else ("Monthly" if interval == "month" else "")
    if status == "trialing":
        return "Free trial until " + (str(trial_ends or "")[:10] or "?")
    if status == "active":
        return (kind + ", active") if kind else "Active"
    if status == "past_due":
        return (kind + ", payment failed") if kind else "Payment failed"
    if status == "canceled":
        return (kind + ", ended") if kind else "Plan ended"
    return "No plan yet"


def admin_list() -> list[dict]:
    """Admin-token only, so email and bio are fine here. Pending applications come first, newest first."""
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select id, name, specialties, languages, years, rate_cents, rating_tenths, online, status, photo, email,
                      plan_status, bio, created, plan_interval, trial_ends, period_end, hours,
                      coalesce(payout_method, ''), coalesce(paypal_email, ''), coalesce(stripe_account, '')
               from ac_astrologer
               order by case when status='pending' then 0 else 1 end, created desc""").fetchall()
        unpaid_rows = con.execute(
            """select astrologer_id, coalesce(sum(amount_cents), 0) from ac_earning
               where payout_id is null and amount_cents>0 group by astrologer_id""").fetchall()
        unpaid_by = {r[0]: int(r[1] or 0) for r in unpaid_rows}
        pending_rows = con.execute(
            """select e.astrologer_id, coalesce(sum(e.amount_cents), 0)
               from ac_earning e join ac_payout p on p.id=e.payout_id
               where e.amount_cents>0 and p.status in ('sending','pending','unclaimed')
               group by e.astrologer_id""").fetchall()
        pending_by = {r[0]: int(r[1] or 0) for r in pending_rows}
        paid_rows = con.execute(
            """select e.astrologer_id, coalesce(sum(e.amount_cents), 0)
               from ac_earning e join ac_payout p on p.id=e.payout_id
               where e.amount_cents>0 and p.status='paid'
               group by e.astrologer_id""").fetchall()
        paid_by = {r[0]: int(r[1] or 0) for r in paid_rows}
        stats = _rating_stats(con)
    out = []
    for row in rows:
        item = _astro_public(row[:10], stats)
        item["email"] = row[10]
        item["plan_status"] = row[11]
        item["bio"] = row[12] or ""
        item["created"] = row[13] or ""
        item["plan_label"] = _plan_words(row[11], row[14], row[15], row[16])
        label = connect_hours.summary(connect_hours.load(row[17]))
        item["hours_label"] = label["en"]
        item["hours_label_hi"] = label["hi"]
        count, total = stats.get(row[0], (0, 0))
        item["rating_count"] = count
        if count:
            tenths = int(round(10 * total / count))
            item["rating_summary"] = f"{tenths // 10}.{tenths % 10} ★ ({count} rating{'s' if count != 1 else ''})"
        else:
            item["rating_summary"] = ""
        unpaid = unpaid_by.get(row[0], 0)
        pending = pending_by.get(row[0], 0)
        paid = paid_by.get(row[0], 0)
        method = row[18] or ("stripe" if row[20] else "")
        if method == "paypal" and row[19]:
            dest = mask_email(row[19])
        elif method == "stripe" and row[20]:
            dest = "Stripe"
        else:
            method, dest = "", ""
        item["unpaid_cents"] = unpaid
        item["unpaid_label"] = money.money_label(unpaid)
        item["pending_cents"] = pending
        item["pending_label"] = money.money_label(pending)
        item["paid_cents"] = paid
        item["paid_label"] = money.money_label(paid)
        item["payout_method"] = method
        item["payout_mask"] = dest
        item["payout_ready"] = bool(method) and unpaid >= 100 and row[0] != connect_demo.DEMO_ID
        out.append(item)
    return out


def _payout_now_method(con, astrologer_id: str) -> tuple[str, str, str]:
    row = con.execute(
        "select coalesce(payout_method, ''), coalesce(paypal_email, ''), coalesce(stripe_account, '') from ac_astrologer where id=?",
        (astrologer_id,)).fetchone()
    if not row:
        raise ConnectError("not_found", 404)
    method = row[0] or ("stripe" if row[2] else "")
    if method == "paypal" and row[1]:
        return "paypal", row[1], row[2] or ""
    if method == "stripe" and row[2]:
        return "stripe", "", row[2]
    raise ConnectError("payout_method_missing", 400, "This astrologer has not set up PayPal or Stripe payouts.")


def reserve_payout_now(astrologer_id: str) -> dict:
    """Claim every unpaid earning of one astrologer for an immediate admin payout.

    The 7-day available_at hold is ignored on purpose. Claimed rows get payout_id set to a
    unique 'paynow-...' id, so the Monday cron (which only pays payout_id IS NULL) can never
    pay them again. If sending fails, release_payout_now puts them back.
    """
    if astrologer_id == connect_demo.DEMO_ID:
        raise ConnectError("demo_no_payout", 400, "The review demo has no payouts.")
    moment = now()
    with db.connect() as con:
        ensure(con)
        if con.dialect == "postgres":
            con.execute("select id from ac_astrologer where id=? for update", (astrologer_id,))
        method, paypal_email, stripe_account = _payout_now_method(con, astrologer_id)
        # Earnings claimed by a Pay now that is still being sent are left alone.
        pending = _open_payout_row(con, astrologer_id)
        if pending:
            raise ConnectError("payout_in_progress", 409, "Another Pay now for this astrologer is still being sent.")
        rows = con.execute(
            "select session_id, amount_cents from ac_earning where astrologer_id=? and payout_id is null and amount_cents>0",
            (astrologer_id,)).fetchall()
        ids = [r[0] for r in rows]
        cents = sum(int(r[1] or 0) for r in rows)
        if not ids or cents < 100:
            raise ConnectError("nothing_to_pay", 400, "Unpaid earnings are under $1.00, so there is nothing to pay now.")
        stamp = moment.strftime("%Y%m%dT%H%M%S")
        payout_id = "paynow-" + astrologer_id + "-" + stamp + "-" + secrets.token_hex(3)
        claimed = 0
        for sid in ids:
            cur = con.execute(
                "update ac_earning set payout_id=? where session_id=? and payout_id is null", (payout_id, sid))
            claimed += int(getattr(cur, "rowcount", 1) or 0)
        if claimed != len(ids):
            raise ConnectError("payout_in_progress", 409, "These earnings changed while paying. Please refresh.")
        con.execute(
            """insert into ac_payout(id, astrologer_id, amount_cents, stripe_transfer, paypal_batch, status, created)
               values(?,?,?,'','','sending',?)""",
            (payout_id, astrologer_id, cents, _iso(moment)))
    return {"payout_id": payout_id, "astrologer_id": astrologer_id, "amount_cents": cents,
            "amount_label": money.money_label(cents), "method": method, "paypal_email": paypal_email,
            "stripe_account": stripe_account, "count": len(ids), "earning_ids": ids}


def complete_payout_now(payout_id: str, external_id: str, provider: str) -> dict:
    paypal = provider == "paypal"
    with db.connect() as con:
        ensure(con)
        row = con.execute("select astrologer_id, amount_cents, status from ac_payout where id=?", (payout_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        astrologer_id, cents = row[0], int(row[1])
        if row[2] != "paid":
            con.execute(
                "update ac_payout set status='paid', stripe_transfer=?, paypal_batch=? where id=?",
                ("" if paypal else external_id, external_id if paypal else "", payout_id))
            _post(con, "payout-" + payout_id, [
                (f"payable:{astrologer_id}", cents, 0),
                ("cash:paypal" if paypal else "cash:stripe", 0, cents),
            ], "payout", payout_id)
        count = con.execute("select count(*) from ac_earning where payout_id=?", (payout_id,)).fetchone()[0]
    return {"id": payout_id, "amount_cents": cents, "amount_label": money.money_label(cents),
            "method": provider, "external_id": external_id, "count": int(count)}


MANUAL_PAYOUT_METHODS = ("paypal_manual", "stripe_manual", "bank_manual", "other_manual")


def record_manual_payout(astrologer_id: str, external_id: str, method: str = "paypal_manual",
                         note: str = "", expected_cents: int | None = None) -> dict:
    """Record a payout the admin already sent outside Drishti (for example a manual PayPal payment).

    No money is moved. Every unpaid earning of this astrologer (payout_id IS NULL, amount > 0,
    including ones still inside the 7-day hold, exactly like Pay now) is claimed by a
    'manual-<external_id>' payout, so the Monday cron and Pay now skip them.

    Idempotent on external_id: repeating the same external_id for the same astrologer returns
    the earlier record and changes nothing. expected_cents, when given, must equal the current
    unpaid balance or nothing is recorded.
    """
    astrologer_id = (astrologer_id or "").strip()
    external_id = (external_id or "").strip()
    method = (method or "paypal_manual").strip()
    note = (note or "").strip()[:500]
    if not external_id or len(external_id) > 120 or not all(ch.isalnum() or ch in "-_." for ch in external_id):
        raise ConnectError("bad_external_id", 400, "external_id is required (letters, digits, - _ . only).")
    if method not in MANUAL_PAYOUT_METHODS:
        raise ConnectError("bad_method", 400, "method must be one of: " + ", ".join(MANUAL_PAYOUT_METHODS))
    if expected_cents is not None and (isinstance(expected_cents, bool) or int(expected_cents) < 0):
        raise ConnectError("bad_expected_cents", 400, "expected_cents must be a non-negative integer.")
    if astrologer_id == connect_demo.DEMO_ID:
        raise ConnectError("demo_no_payout", 400, "The review demo has no payouts.")
    payout_id = "manual-" + external_id
    paypal = method != "stripe_manual"
    moment = now()
    with db.connect() as con:
        ensure(con)
        if con.dialect == "postgres":
            con.execute("select id from ac_astrologer where id=? for update", (astrologer_id,))
        if not con.execute("select id from ac_astrologer where id=?", (astrologer_id,)).fetchone():
            raise ConnectError("not_found", 404, "Astrologer not found.")
        prior = con.execute(
            "select astrologer_id, amount_cents, status from ac_payout where id=?", (payout_id,)).fetchone()
        if prior:
            if prior[0] != astrologer_id:
                raise ConnectError("external_id_used", 409, "This external_id is already recorded for another astrologer.")
            count = con.execute("select count(*) from ac_earning where payout_id=?", (payout_id,)).fetchone()[0]
            unpaid = con.execute(
                "select coalesce(sum(amount_cents), 0) from ac_earning where astrologer_id=? and payout_id is null and amount_cents>0",
                (astrologer_id,)).fetchone()[0]
            cents = int(prior[1])
            return {"id": payout_id, "astrologer_id": astrologer_id, "amount_cents": cents,
                    "amount_label": money.money_label(cents), "method": method, "external_id": external_id,
                    "count": int(count), "created": False, "duplicate": True, "unpaid_cents": int(unpaid or 0)}
        pending = _open_payout_row(con, astrologer_id)
        if pending:
            raise ConnectError("payout_in_progress", 409, "A Pay now for this astrologer is still being sent.")
        rows = con.execute(
            "select session_id, amount_cents from ac_earning where astrologer_id=? and payout_id is null and amount_cents>0",
            (astrologer_id,)).fetchall()
        ids = [r[0] for r in rows]
        cents = sum(int(r[1] or 0) for r in rows)
        if expected_cents is not None and int(expected_cents) != cents:
            err = ConnectError("expected_cents_mismatch", 409,
                               f"Unpaid balance is {cents} cents, not {int(expected_cents)}. Nothing was recorded.")
            err.extra = {"unpaid_cents": cents}
            raise err
        if not ids or cents <= 0:
            raise ConnectError("nothing_to_pay", 400, "This astrologer has no unpaid earnings.")
        claimed = 0
        for sid in ids:
            cur = con.execute(
                "update ac_earning set payout_id=? where session_id=? and payout_id is null", (payout_id, sid))
            claimed += int(getattr(cur, "rowcount", 1) or 0)
        if claimed != len(ids):
            raise ConnectError("payout_in_progress", 409, "These earnings changed while recording. Please refresh.")
        con.execute(
            """insert into ac_payout(id, astrologer_id, amount_cents, stripe_transfer, paypal_batch, status, created, manual_method, note)
               values(?,?,?,?,?,'paid',?,?,?)""",
            (payout_id, astrologer_id, cents, "" if paypal else external_id, external_id if paypal else "",
             _iso(moment), method, note))
        _post(con, "payout-" + payout_id, [
            (f"payable:{astrologer_id}", cents, 0),
            ("cash:paypal" if paypal else "cash:stripe", 0, cents),
        ], "payout", payout_id)
    return {"id": payout_id, "astrologer_id": astrologer_id, "amount_cents": cents,
            "amount_label": money.money_label(cents), "method": method, "external_id": external_id,
            "count": len(ids), "created": True, "duplicate": False, "unpaid_cents": 0}


def release_payout_now(payout_id: str) -> None:
    """Sending failed: put the claimed earnings back to unpaid and drop the 'sending' record."""
    with db.connect() as con:
        ensure(con)
        row = con.execute("select status from ac_payout where id=?", (payout_id,)).fetchone()
        if not row or row[0] != "sending":
            return
        con.execute("update ac_earning set payout_id=null where payout_id=?", (payout_id,))
        con.execute("delete from ac_payout where id=? and status='sending'", (payout_id,))


def admin_decide(astrologer_id: str, action: str) -> dict:
    action = (action or "").strip()
    if action not in ("approve", "suspend", "remove"):
        raise ConnectError("bad_action", 400)
    with db.connect() as con:
        ensure(con)
        row = con.execute("select rate_cents, status, email, name from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        notify = action == "approve" and row[1] != "approved" and not _is_demo(astrologer_id)
        if action == "approve":
            con.execute("update ac_astrologer set status='approved' where id=?", (astrologer_id,))
            status = "approved"
        elif action == "suspend":
            con.execute("update ac_astrologer set status='suspended', online=0 where id=?", (astrologer_id,))
            status = "suspended"
        else:
            con.execute("update ac_astrologer set status='removed', online=0 where id=?", (astrologer_id,))
            status = "removed"
    if notify:
        # After the change is saved. Does nothing without SMTP, never raises, and waits only a few seconds.
        try:
            alerts.approval_email(row[2], row[3])
        except Exception:  # noqa: BLE001 - the email must never undo or fail an approval
            pass
    return {"id": astrologer_id, "status": status, "rate_cents": int(row[0]), "rate_label": money.money_label(int(row[0]), True)}


def _load_astro(con, astrologer_id: str):
    return con.execute(
        """select id, name, status, online, rate_cents, plan_status, trial_ends, period_end, grace_until
           from ac_astrologer where id=?""",
        (astrologer_id,)).fetchone()


def _bookable(astro) -> bool:
    if not astro or astro[2] != "approved" or not astro[3] or int(astro[4]) <= 0:
        return False
    return _plan_live(astro[5], astro[6], astro[7], astro[8])


def quote(device: str, astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        demo = _is_demo(astrologer_id)
        if demo and not _demo_visible(con, device):
            raise ConnectError("unavailable", 404)
        astro = _load_astro(con, astrologer_id)
        if demo:
            if not astro or astro[2] != "approved" or int(astro[4]) <= 0:
                raise ConnectError("unavailable", 404)
        elif not _bookable(astro):
            raise ConnectError("unavailable", 404)
        blocked = con.execute(
            "select 1 from ac_block where device=? and astrologer_id=?", (device, astrologer_id)).fetchone()
        if blocked:
            raise ConnectError("blocked", 403)
        rate = int(astro[4])
        hold = money.hold_cents(rate)
        if demo:
            demo_cents = _lock_demo(con, device)
            balance = {
                "stripe_cents": 0, "apple_cents": 0, "demo_cents": demo_cents,
                "balance_cents": demo_cents, "balance_label": money.money_label(demo_cents), "demo": True,
            }
        else:
            balance = wallet_view_in(con, device)
    return {
        "astrologer_id": astro[0],
        "name": astro[1],
        "rate_cents": rate,
        "rate_label": money.money_label(rate, True),
        "min_minutes": money.MIN_MINUTES,
        "hold_cents": hold,
        "hold_label": money.money_label(hold),
        **balance,
    }


def _session_row(con, session_id: str):
    return con.execute("select * from ac_session where id=?", (session_id,)).fetchone()


def _cols(con) -> list[str]:
    if con.dialect == "postgres":
        rows = con.execute(
            """select column_name from information_schema.columns
               where table_name='ac_session' order by ordinal_position""").fetchall()
        return [r[0] for r in rows]
    return [r[1] for r in con.execute("pragma table_info(ac_session)").fetchall()]


def _as_dict(con, row) -> dict:
    return dict(zip(_cols(con), row))


def start_session(device: str, astrologer_id: str, mode: str, question: str, chart: dict | None, idem_key: str | None) -> dict:
    if mode not in ("chat", "call"):
        raise ConnectError("bad_mode", 400)
    device = (device or "").strip()
    question = (question or "").strip()[:500]
    if not device or len(device) > 200:
        raise ConnectError("bad_device", 400)
    chart_json = json.dumps(chart or {}, ensure_ascii=False)[:8000]
    idem_key = (idem_key or "").strip()[:80] or None
    with db.connect() as con:
        ensure(con)
        if idem_key:
            prior = con.execute("select id from ac_session where device=? and idem_key=?", (device, idem_key)).fetchone()
            if prior:
                return session_view(prior[0], con)
        demo = _is_demo(astrologer_id)
        if demo and not _demo_visible(con, device):
            raise ConnectError("unavailable", 404)
        astro = _load_astro(con, astrologer_id)
        if demo:
            if not astro or astro[2] != "approved" or int(astro[4]) <= 0:
                raise ConnectError("unavailable", 404)
        elif not _bookable(astro):
            raise ConnectError("unavailable", 404)
        if con.execute("select 1 from ac_block where device=? and astrologer_id=?", (device, astrologer_id)).fetchone():
            raise ConnectError("blocked", 403)
        rate = int(astro[4])
        hold = money.hold_cents(rate)
        session_id = "ses_" + secrets.token_hex(8)
        if demo:
            demo_cents = _lock_demo(con, device)
            if demo_cents < hold:
                raise ConnectError("insufficient_balance", 402, extra={"hold_cents": hold, "balance_cents": demo_cents})
            _set_demo(con, device, demo_cents - hold)
            take_stripe, take_apple = hold, 0
            _post(con, "hold-" + session_id, [
                (f"demo:{device}", hold, 0),
                (f"hold:{session_id}", 0, hold),
            ], "session_hold", session_id)
        else:
            stripe_cents, apple_cents = _lock_wallet(con, device)
            try:
                take_stripe, take_apple = money.draw_buckets(stripe_cents, apple_cents, hold)
            except money.MoneyError as e:
                raise ConnectError(e.code, 402, extra={"hold_cents": hold, "balance_cents": stripe_cents + apple_cents}) from e
            _set_wallet(con, device, stripe_cents - take_stripe, apple_cents - take_apple)
            _post(con, "hold-" + session_id, [
                (f"wallet:{device}", hold, 0),
                (f"hold:{session_id}", 0, hold),
            ], "session_hold", session_id)
        created = _iso()
        con.execute(
            """insert into ac_session(id, device, astrologer_id, mode, rate_cents, status, hold_stripe, hold_apple,
               billed_cents, question, chart_json, idem_key, room, created_at)
               values(?,?,?,?,?,'ringing',?,?,0,?,?,?,?,?)""",
            (session_id, device, astrologer_id, mode, rate, take_stripe, take_apple, question, chart_json, idem_key,
             "drishti_" + session_id, created))
        if demo:
            _activate_demo(con, session_id)
        return session_view(session_id, con)


def session_view(session_id: str, con=None) -> dict:
    own = con is None
    if own:
        con = db.connect()
    try:
        if own:
            ensure(con)
        row = _session_row(con, session_id)
        if not row:
            raise ConnectError("not_found", 404)
        item = _as_dict(con, row)
        moment = now()
        elapsed = _billable_seconds(item, moment)
        if item["status"] == "ended":
            elapsed = 0
            begun = _billing_start(item)
            if begun and item.get("ended_at"):
                elapsed = max(0, int((_parse(item["ended_at"]) - begun).total_seconds()))
        preview = item["billed_cents"] if item["status"] == "ended" else (
            money.elapsed_cost(item["rate_cents"], elapsed) if item["status"] == "active" else 0)
        net_cents, fee_cents = money.split_gross(preview)
        chart = _chart(item.get("chart_json"))
        astro = con.execute("select name from ac_astrologer where id=?", (item["astrologer_id"],)).fetchone()
        if item["astrologer_id"] == connect_demo.DEMO_ID:
            demo_cents = _lock_demo(con, item["device"])
            balance = {"balance_cents": demo_cents, "balance_label": money.money_label(demo_cents)}
        else:
            balance = wallet_view_in(con, item["device"])
        return {
            "id": item["id"],
            "device": item["device"],
            "astrologer_id": item["astrologer_id"],
            "astrologer_name": astro[0] if astro else "",
            "seeker_name": _seeker_name(chart),
            "mode": item["mode"],
            "status": item["status"],
            "rate_cents": item["rate_cents"],
            "rate_label": money.money_label(item["rate_cents"], True),
            "hold_cents": item["hold_stripe"] + item["hold_apple"],
            "elapsed_seconds": elapsed,
            "started_at": item.get("started_at") or None,
            "media_state": _media_state(item),
            "billing_started_at": item.get("media_at") or None,
            "refunded_cents": int(item.get("refunded_cents") or 0),
            "cost_cents": preview,
            "cost_label": money.money_label(preview),
            "fee_cents": fee_cents,
            "fee_label": money.money_label(fee_cents),
            "net_cents": net_cents,
            "net_label": money.money_label(net_cents),
            "end_reason": item.get("end_reason") or "",
            "question": item.get("question") or "",
            "chart": chart,
            "server_now": _iso(moment),
            "demo": item["astrologer_id"] == connect_demo.DEMO_ID,
            **{k: balance[k] for k in ("balance_cents", "balance_label")},
        }
    finally:
        if own:
            con.raw.commit()
            con.raw.close()


def _seeker_name(chart: dict) -> str:
    name = str((chart or {}).get("name") or "").strip()
    return name.split()[0] if name else ""


def _chart(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def _require_party(con, item: dict, device: str | None, astrologer_id: str | None) -> str:
    if device and device == item["device"]:
        return "user"
    if astrologer_id and astrologer_id == item["astrologer_id"]:
        return "astrologer"
    raise ConnectError("unauthorized", 401)


def accept_session(session_id: str, astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        item = _as_dict(con, _session_row(con, session_id) or (_ for _ in ()).throw(ConnectError("not_found", 404)))
        if item["astrologer_id"] != astrologer_id:
            raise ConnectError("unauthorized", 401)
        if item["status"] == "active":
            return session_view(session_id, con)
        if item["status"] != "ringing":
            raise ConnectError("not_ringing", 409)
        online = con.execute("select online from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        resume = 1 if online and online[0] else 0
        started = _iso()
        aware = 1 if item["mode"] == "call" else 0
        con.execute(
            """update ac_session set status='active', started_at=?, user_heartbeat=?, astro_heartbeat=?, resume_online=?,
                      media_aware=?
               where id=? and status='ringing'""",
            (started, started, started, resume, aware, session_id))
        con.execute("update ac_astrologer set online=0 where id=?", (astrologer_id,))
        return session_view(session_id, con)


def _media_gated(item: dict) -> bool:
    """Calls are billed only from the moment both people can hear each other."""
    return item["mode"] == "call" and int(item.get("media_aware") or 0) == 1 and item["astrologer_id"] != connect_demo.DEMO_ID


def _billing_start(item: dict) -> datetime | None:
    if _media_gated(item):
        return _parse(item.get("media_at"))
    return _parse(item.get("started_at"))


def _billable_seconds(item: dict, moment: datetime) -> int:
    start = _billing_start(item)
    if not start or item["status"] != "active":
        return 0
    return max(0, int((moment - start).total_seconds()))


def _media_state(item: dict) -> str:
    if not _media_gated(item):
        return "na"
    return "live" if item.get("media_at") else "pending"


def report_media(session_id: str, role: str, device: str | None, astrologer_id: str | None,
                 sent: bool, heard: bool, blocked: bool) -> dict:
    """Each side says what it measured: its own microphone is sending, and it is hearing the other side."""
    with db.connect() as con:
        ensure(con)
        row = _session_row(con, session_id)
        if not row:
            raise ConnectError("not_found", 404)
        item = _as_dict(con, row)
        who = _require_party(con, item, device, astrologer_id)
        if role not in ("user", "astrologer") or role != who:
            raise ConnectError("unauthorized", 401)
        if item["status"] != "active" or not _media_gated(item):
            return session_view(session_id, con)
        moment = now()
        stamp = _iso(moment)
        prefix = "user" if who == "user" else "astro"
        if sent and not item.get(prefix + "_sent_at"):
            con.execute(f"update ac_session set {prefix}_sent_at=? where id=?", (stamp, session_id))
        if heard and not item.get(prefix + "_heard_at"):
            con.execute(f"update ac_session set {prefix}_heard_at=? where id=?", (stamp, session_id))
        item = _as_dict(con, _session_row(con, session_id))
        if not item.get("media_at"):
            if blocked:
                _settle(con, item, moment, "mic_blocked")
                return session_view(session_id, con)
            if all(item.get(c) for c in ("user_sent_at", "astro_sent_at", "user_heard_at", "astro_heard_at")):
                con.execute("update ac_session set media_at=? where id=? and media_at is null", (stamp, session_id))
        return session_view(session_id, con)


def heartbeat(session_id: str, role: str, device: str | None, astrologer_id: str | None) -> dict:
    with db.connect() as con:
        ensure(con)
        row = _session_row(con, session_id)
        if not row:
            raise ConnectError("not_found", 404)
        item = _as_dict(con, row)
        who = _require_party(con, item, device, astrologer_id)
        if role not in ("user", "astrologer") or role != who:
            raise ConnectError("unauthorized", 401)
        moment = now()
        column = "user_heartbeat" if who == "user" else "astro_heartbeat"
        con.execute(f"update ac_session set {column}=? where id=?", (_iso(moment), session_id))
        if item["astrologer_id"] == connect_demo.DEMO_ID and who == "user":
            con.execute("update ac_session set astro_heartbeat=? where id=?", (_iso(moment), session_id))
        item = _as_dict(con, _session_row(con, session_id))
        if item["astrologer_id"] == connect_demo.DEMO_ID and item["status"] == "active" and item["mode"] == "chat":
            _demo_script(con, item)
        _tick(con, item, moment)
        return session_view(session_id, con)


def expire_unanswered(con, moment: datetime | None = None) -> None:
    moment = moment or now()
    rows = con.execute("select id, created_at from ac_session where status='ringing'").fetchall()
    for sid, created_at in rows:
        created = _parse(created_at)
        if not created or (moment - created).total_seconds() < RING_WAIT_SECONDS:
            continue
        item = _as_dict(con, _session_row(con, sid))
        if item["status"] == "ringing":
            _settle(con, item, moment, "unanswered")


def _tick(con, item: dict, moment: datetime) -> None:
    if item["status"] == "ringing":
        expire_unanswered(con, moment)
        return
    if item["status"] != "active":
        return
    started = _parse(item["started_at"])
    if _media_gated(item) and not item.get("media_at") and started:
        if (moment - started).total_seconds() >= no_media_seconds():
            _settle(con, item, moment, "no_media")
            return
    elapsed = _billable_seconds(item, moment)
    rate = int(item["rate_cents"])
    hold = int(item["hold_stripe"]) + int(item["hold_apple"])
    covered = money.paid_seconds(hold, rate)
    if elapsed + 25 >= covered:
        _extend_hold(con, item, rate)
        item = _as_dict(con, _session_row(con, item["id"]))
        hold = int(item["hold_stripe"]) + int(item["hold_apple"])
        covered = money.paid_seconds(hold, rate)
    if elapsed >= covered:
        _settle(con, item, moment, "balance")
        return
    for column, reason in (("user_heartbeat", "user_left"), ("astro_heartbeat", "astro_left")):
        beat = _parse(item.get(column))
        if beat and (moment - beat).total_seconds() > HEARTBEAT_TIMEOUT_SECONDS:
            _settle(con, item, moment, reason)
            return


def _extend_hold(con, item: dict, rate: int) -> None:
    if item["astrologer_id"] == connect_demo.DEMO_ID:
        demo_cents = _lock_demo(con, item["device"])
        if demo_cents < rate:
            return
        _set_demo(con, item["device"], demo_cents - rate)
        con.execute(
            "update ac_session set hold_stripe=hold_stripe+? where id=? and status='active'",
            (rate, item["id"]))
        added = int(item["hold_stripe"]) + int(item["hold_apple"]) + rate
        _post(con, "extend-" + item["id"] + "-" + str(added), [
            (f"demo:{item['device']}", rate, 0),
            (f"hold:{item['id']}", 0, rate),
        ], "session_extend", item["id"])
        return
    stripe_cents, apple_cents = _lock_wallet(con, item["device"])
    try:
        take_stripe, take_apple = money.draw_buckets(stripe_cents, apple_cents, rate)
    except money.MoneyError:
        return
    _set_wallet(con, item["device"], stripe_cents - take_stripe, apple_cents - take_apple)
    con.execute(
        "update ac_session set hold_stripe=hold_stripe+?, hold_apple=hold_apple+? where id=? and status='active'",
        (take_stripe, take_apple, item["id"]))
    added = take_stripe + take_apple
    _post(con, "extend-" + item["id"] + "-" + str(int(item["hold_stripe"]) + int(item["hold_apple"]) + added), [
        (f"wallet:{item['device']}", added, 0),
        (f"hold:{item['id']}", 0, added),
    ], "session_extend", item["id"])


def end_session(session_id: str, device: str | None, astrologer_id: str | None, reason: str = "ended") -> dict:
    with db.connect() as con:
        ensure(con)
        row = _session_row(con, session_id)
        if not row:
            raise ConnectError("not_found", 404)
        item = _as_dict(con, row)
        _require_party(con, item, device, astrologer_id)
        if item["status"] == "ended":
            return session_view(session_id, con)
        _settle(con, item, now(), reason if item["status"] == "active" else "cancelled")
        return session_view(session_id, con)


def end_room(room: str, reason: str = "provider") -> dict | None:
    with db.connect() as con:
        ensure(con)
        row = con.execute("select id from ac_session where room=? and status in ('active','ringing')", (room,)).fetchone()
        if not row:
            return None
        item = _as_dict(con, _session_row(con, row[0]))
        if item["status"] == "ended":
            return session_view(item["id"], con)
        _settle(con, item, now(), reason if item["status"] == "active" else "cancelled")
        return session_view(item["id"], con)


def _settle(con, item: dict, moment: datetime, reason: str) -> None:
    if con.dialect == "postgres":
        con.execute("select id from ac_session where id=? for update", (item["id"],))
    current = _as_dict(con, _session_row(con, item["id"]))
    if current["status"] == "ended":
        return
    if current["astrologer_id"] == connect_demo.DEMO_ID:
        _settle_demo(con, current, moment, reason)
        return
    elapsed = _billable_seconds(current, moment)
    if current["mode"] == "call" and current["status"] == "active":
        if _media_gated(current) and not current.get("media_at") and reason != "mic_blocked":
            reason = "no_media"
        if elapsed < call_free_seconds():
            elapsed = 0
    rate = int(current["rate_cents"])
    hold_stripe = int(current["hold_stripe"])
    hold_apple = int(current["hold_apple"])
    hold = hold_stripe + hold_apple
    raw = money.elapsed_cost(rate, elapsed) if current["status"] == "active" else 0
    charge = min(hold, raw)
    # The charged cents keep the same Stripe-then-Apple mix as the hold.
    if hold:
        charge_stripe = min(hold_stripe, charge)
        charge_apple = charge - charge_stripe
    else:
        charge_stripe = charge_apple = 0
    refund_stripe = hold_stripe - charge_stripe
    refund_apple = hold_apple - charge_apple
    stripe_cents, apple_cents = _lock_wallet(con, current["device"])
    _set_wallet(con, current["device"], stripe_cents + refund_stripe, apple_cents + refund_apple)
    astro_cents, platform_cents = money.split_gross(charge)
    entries = [(f"hold:{current['id']}", hold, 0)]
    if refund_stripe + refund_apple:
        entries.append((f"wallet:{current['device']}", 0, refund_stripe + refund_apple))
    if astro_cents:
        entries.append((f"payable:{current['astrologer_id']}", 0, astro_cents))
    if platform_cents:
        entries.append((f"revenue:platform", 0, platform_cents))
    if hold:
        _post(con, "settle-" + current["id"], entries, "session_settle", current["id"])
    available = _iso(moment + timedelta(days=7))
    con.execute(
        """insert into ac_earning(session_id, astrologer_id, amount_cents, platform_cents, fee_cents, available_at)
           values(?,?,?,?,?,?) on conflict(session_id) do nothing""",
        (current["id"], current["astrologer_id"], astro_cents, platform_cents, 0, available))
    updated = con.execute(
        """update ac_session set status='ended', ended_at=?, billed_cents=?, end_reason=?
           where id=? and status!='ended'""",
        (_iso(moment), charge, reason, current["id"]))
    if getattr(updated, "rowcount", 1) == 0:
        return
    if int(current.get("resume_online") or 0) and current["status"] == "active":
        astro = _load_astro(con, current["astrologer_id"])
        if astro and astro[2] == "approved" and int(astro[4]) > 0 and _plan_live(astro[5], astro[6], astro[7], astro[8]):
            con.execute("update ac_astrologer set online=1 where id=?", (current["astrologer_id"],))


def _settle_demo(con, current: dict, moment: datetime, reason: str) -> None:
    """Return unused review credit. Do not create an earning or a payout."""
    started = _parse(current.get("started_at"))
    elapsed = int((moment - started).total_seconds()) if started and current["status"] == "active" else 0
    rate = int(current["rate_cents"])
    hold = int(current["hold_stripe"]) + int(current["hold_apple"])
    charge = min(hold, money.elapsed_cost(rate, elapsed) if current["status"] == "active" else 0)
    refund = hold - charge
    demo_cents = _lock_demo(con, current["device"])
    _set_demo(con, current["device"], demo_cents + refund)
    entries = [(f"hold:{current['id']}", hold, 0)]
    if refund:
        entries.append((f"demo:{current['device']}", 0, refund))
    if charge:
        entries.append(("demo:spent", 0, charge))
    if hold:
        _post(con, "settle-" + current["id"], entries, "session_settle", current["id"])
    con.execute(
        """update ac_session set status='ended', ended_at=?, billed_cents=?, end_reason=?
           where id=? and status!='ended'""",
        (_iso(moment), charge, reason, current["id"]))


def _is_demo(astrologer_id: str) -> bool:
    return astrologer_id == connect_demo.DEMO_ID


def protect_demo(astrologer_id: str) -> None:
    if _is_demo(astrologer_id):
        raise ConnectError("demo_protected", 403)


def demo_code_configured() -> bool:
    return connect_demo.code_configured()


def _demo_blocked(con, device: str) -> bool:
    return bool(con.execute(
        "select 1 from ac_block where device=? and astrologer_id=?",
        (device, connect_demo.DEMO_ID)).fetchone())


def _sync_demo(con) -> bool:
    """Create or refresh the demo profile from env vars. Stays offline so other apps do not list it."""
    email, password = connect_demo.credentials()
    if not email:
        return False
    rate = money.rate_bounds()[0]
    specs = json.dumps(["App Review"])
    langs = json.dumps(["English"])
    bio = "Scripted demo for App Review. Not a real person."
    period = "2099-01-01T00:00:00+00:00"
    row = con.execute(
        "select id, email, password_hash from ac_astrologer where id=?",
        (connect_demo.DEMO_ID,)).fetchone()
    taken = con.execute("select id from ac_astrologer where email=?", (email,)).fetchone()
    if taken and taken[0] != connect_demo.DEMO_ID:
        log.warning("demo account was not saved because that email is already registered")
        return False
    if not row:
        con.execute(
            """insert into ac_astrologer(id, email, password_hash, name, specialties, languages, years, bio,
               rate_cents, rating_tenths, photo, status, online, plan_status, period_end, must_change, demo, created)
               values(?,?,?,?,?,?,?,?,?,0,?,'approved',0,'active',?,0,1,?)""",
            (connect_demo.DEMO_ID, email, hash_password(password), connect_demo.DEMO_NAME, specs, langs, 1, bio,
             rate, "", period, _iso()))
        return True
    fields = """update ac_astrologer set email=?, name=?, specialties=?, languages=?, years=1, bio=?,
                rate_cents=?, photo='', status='approved', online=0, plan_status='active', period_end=?,
                must_change=0, demo=1, stripe_account='', paypal_email='', payout_method='' where id=?"""
    con.execute(fields, (email, connect_demo.DEMO_NAME, specs, langs, bio, rate, period, connect_demo.DEMO_ID))
    if not check_password(password, row[2] or ""):
        con.execute(
            "update ac_astrologer set password_hash=? where id=?",
            (hash_password(password), connect_demo.DEMO_ID))
    return True


def _demo_visible(con, device: str) -> bool:
    if not _sync_demo(con):
        return False
    if connect_demo.review_all():
        return True
    return bool(con.execute(
        "select 1 from ac_demo_device where device=?", ((device or "").strip(),)).fetchone())


def _demo_row(con):
    return con.execute(
        """select id, name, specialties, languages, years, rate_cents, rating_tenths, online, status, photo,
                  plan_status, trial_ends, period_end, grace_until
           from ac_astrologer where id=?""",
        (connect_demo.DEMO_ID,)).fetchone()


def _activate_demo(con, session_id: str) -> None:
    started = _iso()
    con.execute(
        """update ac_session set status='active', started_at=?, user_heartbeat=?, astro_heartbeat=?, resume_online=0
           where id=? and status='ringing'""",
        (started, started, started, session_id))
    item = _as_dict(con, _session_row(con, session_id))
    if item["mode"] == "chat":
        _demo_script(con, item)


def _insert_message(con, session_id: str, sender: str, body: str) -> None:
    created = _iso()
    con.execute(
        "insert into ac_message(session_id, sender, body, created) values(?,?,?,?)",
        (session_id, sender, body, created))
    column = "astro_heartbeat" if sender == "astrologer" else "user_heartbeat"
    con.execute(f"update ac_session set {column}=? where id=?", (created, session_id))


def _demo_script(con, item: dict) -> None:
    if item.get("mode") != "chat" or item.get("status") != "active":
        return
    sent = int(con.execute(
        "select count(*) from ac_message where session_id=? and sender='astrologer'",
        (item["id"],)).fetchone()[0])
    started = _parse(item.get("started_at"))
    elapsed = (now() - started).total_seconds() if started else 0
    due = min(len(connect_demo.LINES), 1 + int(elapsed // connect_demo.REPLY_EVERY_SECONDS))
    while sent < due:
        _insert_message(con, item["id"], "astrologer", connect_demo.LINES[sent])
        sent += 1


def unlock_demo(device: str, code: str) -> dict:
    device = (device or "").strip()
    if not device or len(device) > 200:
        raise ConnectError("bad_device", 400)
    if not connect_demo.code_matches(code):
        raise ConnectError("unauthorized", 401)
    with db.connect() as con:
        ensure(con)
        if not _sync_demo(con):
            raise ConnectError("demo_unavailable", 503)
        con.execute(
            "insert into ac_demo_device(device, created, granted_cents) values(?,?,0) on conflict(device) do nothing",
            (device, _iso()))
        con.execute(
            "delete from ac_block where device=? and astrologer_id=?",
            (device, connect_demo.DEMO_ID))
    return {"ok": True, "demo": True}


def grant_demo_credit(device: str) -> dict:
    device = (device or "").strip()
    if not device or len(device) > 200:
        raise ConnectError("bad_device", 400)
    with db.connect() as con:
        ensure(con)
        if not _demo_visible(con, device):
            raise ConnectError("unauthorized", 401)
        row = con.execute(
            "select granted_cents from ac_demo_device where device=?", (device,)).fetchone()
        granted = int(row[0]) if row else 0
        if row is None:
            con.execute(
                "insert into ac_demo_device(device, created, granted_cents) values(?,?,0)",
                (device, _iso()))
        room = connect_demo.GRANT_CAP_CENTS - granted
        add = min(connect_demo.GRANT_CENTS, max(0, room))
        demo_cents = _lock_demo(con, device)
        if add:
            _set_demo(con, device, demo_cents + add)
            granted += add
            con.execute("update ac_demo_device set granted_cents=? where device=?", (granted, device))
            _post(con, "demo-credit-" + device + "-" + str(granted), [
                ("demo:review", add, 0),
                (f"demo:{device}", 0, add),
            ], "demo_credit", device)
            demo_cents += add
    return {
        "ok": True,
        "added_cents": add,
        "demo_cents": demo_cents,
        "demo_label": money.money_label(demo_cents),
        "granted_cents": granted,
    }


def post_message(session_id: str, sender: str, body: str, device: str | None, astrologer_id: str | None) -> dict:
    body = (body or "").strip()
    if not body or len(body) > 2000:
        raise ConnectError("bad_message", 400)
    with db.connect() as con:
        ensure(con)
        item = _as_dict(con, _session_row(con, session_id) or (_ for _ in ()).throw(ConnectError("not_found", 404)))
        who = _require_party(con, item, device, astrologer_id)
        if who != sender or item["status"] != "active":
            raise ConnectError("not_active", 409)
        created = _iso()
        params = (session_id, sender, body, created)
        if con.dialect == "postgres":
            row = con.execute(
                "insert into ac_message(session_id, sender, body, created) values(?,?,?,?) returning id",
                params).fetchone()
            msg_id = int(row[0])
        else:
            cur = con.execute(
                "insert into ac_message(session_id, sender, body, created) values(?,?,?,?)",
                params)
            msg_id = int(cur.lastrowid)
        column = "user_heartbeat" if sender == "user" else "astro_heartbeat"
        con.execute(f"update ac_session set {column}=? where id=?", (created, session_id))
    return {"ok": True, "id": msg_id, "sender": sender, "body": body}


def list_messages(session_id: str, after: int, device: str | None, astrologer_id: str | None,
                  *, lock_after_end: bool = False) -> list[dict]:
    """Messages for one of the two people in the session.

    With lock_after_end the thread cannot be read again once the session has ended,
    which is what Google Play's 1:1 live service exception asks for. The rows stay on
    the server for reports and disputes until the account is deleted.
    """
    with db.connect() as con:
        ensure(con)
        item = _as_dict(con, _session_row(con, session_id) or (_ for _ in ()).throw(ConnectError("not_found", 404)))
        _require_party(con, item, device, astrologer_id)
        if lock_after_end and item["status"] == "ended":
            raise ConnectError("session_ended", 410)
        if item["astrologer_id"] == connect_demo.DEMO_ID and item["status"] == "active" and item["mode"] == "chat":
            _demo_script(con, item)
        rows = con.execute(
            "select id, sender, body, created from ac_message where session_id=? and id>? order by id",
            (session_id, int(after))).fetchall()
    return [{"id": r[0], "sender": r[1], "body": r[2], "created": r[3]} for r in rows]


def issue_call(session_id: str, device: str | None, astrologer_id: str | None, api_key: str, api_secret: str, url: str) -> dict:
    with db.connect() as con:
        ensure(con)
        item = _as_dict(con, _session_row(con, session_id) or (_ for _ in ()).throw(ConnectError("not_found", 404)))
        who = _require_party(con, item, device, astrologer_id)
        hold = int(item["hold_stripe"]) + int(item["hold_apple"])
        if item["mode"] != "call" or item["status"] != "active" or not item.get("started_at") or hold <= 0:
            raise ConnectError("call_not_ready", 403)
    if not api_key or not api_secret or not url:
        raise ConnectError("call_unavailable", 503, "Voice is not configured on the server.")
    import connect_livekit
    identity = "user-" + item["device"] if who == "user" else "astro-" + item["astrologer_id"]
    token = connect_livekit.join_token(api_key, api_secret, item["room"], identity, ttl=600)
    return {"url": url, "room": item["room"], "token": token, "identity": identity, "ttl_seconds": 600}


def issue_demo_voice(session_id: str, device: str, api_key: str, api_secret: str, url: str) -> dict:
    """A second LiveKit identity that publishes the review greeting. Not a real astrologer."""
    with db.connect() as con:
        ensure(con)
        item = _as_dict(con, _session_row(con, session_id) or (_ for _ in ()).throw(ConnectError("not_found", 404)))
        if not device or device != item["device"]:
            raise ConnectError("unauthorized", 401)
        if item["astrologer_id"] != connect_demo.DEMO_ID or item["mode"] != "call" or item["status"] != "active":
            raise ConnectError("call_not_ready", 403)
        room = item["room"]
    if not api_key or not api_secret or not url:
        raise ConnectError("call_unavailable", 503, "Voice is not configured on the server.")
    import connect_livekit
    token = connect_livekit.join_token(
        api_key, api_secret, room, connect_demo.VOICE_IDENTITY, ttl=600, subscribe=False)
    return {
        "url": url, "room": room, "token": token,
        "identity": connect_demo.VOICE_IDENTITY, "ttl_seconds": 600,
    }


def report(device: str, astrologer_id: str, session_id: str | None, reason: str) -> dict:
    reason = (reason or "").strip()[:300]
    if len(reason) < 3:
        raise ConnectError("bad_report", 400)
    with db.connect() as con:
        ensure(con)
        report_id = "rep_" + secrets.token_hex(6)
        created = _iso()
        con.execute(
            "insert into ac_report(id, device, astrologer_id, session_id, reason, created) values(?,?,?,?,?,?)",
            (report_id, device, astrologer_id, session_id, reason, created))
        name_row = con.execute("select name from ac_astrologer where id=?", (astrologer_id,)).fetchone()
    # After the report is saved. A mail problem never fails the report.
    try:
        alerts.report_alert(report_id, name_row[0] if name_row else "", astrologer_id, session_id or "", reason, created, device)
    except Exception as err:  # noqa: BLE001
        log.warning("report alert failed: %s", type(err).__name__)
    return {"id": report_id}


def rate_session(device: str, session_id: str, stars: int, comment: str = "") -> dict:
    """One 1 to 5 star rating per finished session, only from the device that paid for it."""
    if isinstance(stars, bool) or not isinstance(stars, int) or not 1 <= stars <= 5:
        raise ConnectError("bad_rating", 400)
    comment = (comment or "").strip()[:300]
    with db.connect() as con:
        ensure(con)
        row = _session_row(con, session_id)
        if not row:
            raise ConnectError("not_found", 404)
        item = _as_dict(con, row)
        if not device or device != item["device"]:
            raise ConnectError("unauthorized", 401)
        if item["status"] != "ended":
            raise ConnectError("not_ended", 409)
        if not item.get("started_at") or item["astrologer_id"] == connect_demo.DEMO_ID:
            raise ConnectError("not_ratable", 409)
        cur = con.execute(
            """insert into ac_rating(id, session_id, astrologer_id, device, stars, comment, created)
               values(?,?,?,?,?,?,?) on conflict(session_id) do nothing""",
            ("rat_" + secrets.token_hex(6), session_id, item["astrologer_id"], device, stars, comment, _iso()))
        if cur.rowcount == 0:
            raise ConnectError("already_rated", 409)
        count, total = _rating_stats(con).get(item["astrologer_id"], (0, 0))
    return {"ok": True, "stars": stars, "rating_label": rating_text(count, total)}


def admin_reports(limit: int = 200) -> list[dict]:
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select r.id, r.created, r.astrologer_id, a.name, r.reason, r.session_id, r.reviewed
               from ac_report r left join ac_astrologer a on a.id=r.astrologer_id
               order by r.created desc limit ?""", (int(limit),)).fetchall()
    return [{
        "id": r[0], "created": r[1], "astrologer_id": r[2], "astrologer_name": r[3] or "",
        "reason": r[4], "session_id": r[5] or "", "reviewed": bool(r[6]),
    } for r in rows]


def admin_review_report(report_id: str, reviewed: bool) -> dict:
    with db.connect() as con:
        ensure(con)
        cur = con.execute("update ac_report set reviewed=? where id=?", (1 if reviewed else 0, report_id))
        if cur.rowcount == 0:
            raise ConnectError("not_found", 404)
    return {"id": report_id, "reviewed": bool(reviewed)}


def admin_sessions(limit: int = 60) -> list[dict]:
    """Newest sessions first, with what was charged, so support can see and refund one."""
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select s.id, s.created_at, s.device, s.astrologer_id, a.name, s.mode, s.status, s.rate_cents,
                      s.billed_cents, s.end_reason, s.started_at, s.ended_at, s.media_at, s.media_aware,
                      s.refunded_cents, e.payout_id
               from ac_session s
               left join ac_astrologer a on a.id=s.astrologer_id
               left join ac_earning e on e.session_id=s.id
               order by s.created_at desc limit ?""", (int(limit),)).fetchall()
    out = []
    for r in rows:
        started = _parse(r[10])
        ended = _parse(r[11])
        talk_from = _parse(r[12]) if (r[5] == "call" and int(r[13] or 0)) else started
        seconds = int((ended - talk_from).total_seconds()) if talk_from and ended else 0
        billed = int(r[8] or 0)
        refunded = int(r[14] or 0)
        paid_out = bool(r[15]) and r[15] != "forfeited"
        out.append({
            "id": r[0], "created": r[1], "device_tail": (r[2] or "")[-6:], "astrologer_id": r[3],
            "astrologer_name": r[4] or "", "mode": r[5], "status": r[6],
            "rate_label": money.money_label(int(r[7] or 0), True),
            "billed_cents": billed, "billed_label": money.money_label(billed),
            "end_reason": r[9] or "", "seconds": max(0, seconds),
            "refunded_cents": refunded, "refunded_label": money.money_label(refunded),
            "paid_out": paid_out,
            "can_refund": r[6] == "ended" and billed > 0 and refunded == 0 and not paid_out
                          and r[3] != connect_demo.DEMO_ID,
        })
    return out


def admin_refund_session(session_id: str) -> dict:
    """Give a session's whole charge back to the customer's wallet and take it off the astrologer's earnings."""
    with db.connect() as con:
        ensure(con)
        row = _session_row(con, session_id)
        if not row:
            raise ConnectError("not_found", 404)
        item = _as_dict(con, row)
        if item["astrologer_id"] == connect_demo.DEMO_ID:
            raise ConnectError("demo_protected", 403)
        if item["status"] != "ended":
            raise ConnectError("not_ended", 409)
        if con.dialect == "postgres":
            con.execute("select id from ac_session where id=? for update", (session_id,))
            item = _as_dict(con, _session_row(con, session_id))
        charge = int(item.get("billed_cents") or 0)
        if int(item.get("refunded_cents") or 0) > 0:
            raise ConnectError("already_refunded", 409)
        if charge <= 0:
            raise ConnectError("nothing_to_refund", 409)
        earning = con.execute(
            "select amount_cents, platform_cents, payout_id from ac_earning where session_id=?",
            (session_id,)).fetchone()
        if earning and earning[2] and earning[2] != "forfeited":
            raise ConnectError("earning_paid_out", 409)
        astro_cents, platform_cents = (int(earning[0]), int(earning[1])) if earning else money.split_gross(charge)
        back_stripe = min(int(item["hold_stripe"]), charge)
        back_apple = charge - back_stripe
        stripe_cents, apple_cents = _lock_wallet(con, item["device"])
        _set_wallet(con, item["device"], stripe_cents + back_stripe, apple_cents + back_apple)
        entries = [(f"wallet:{item['device']}", 0, charge)]
        if astro_cents:
            entries.append((f"payable:{item['astrologer_id']}", astro_cents, 0))
        if platform_cents:
            entries.append(("revenue:platform", platform_cents, 0))
        _post(con, "refund-" + session_id, entries, "session_refund", session_id)
        con.execute("update ac_earning set amount_cents=0, platform_cents=0 where session_id=?", (session_id,))
        con.execute("update ac_session set refunded_cents=? where id=?", (charge, session_id))
    return {"id": session_id, "refunded_cents": charge, "refunded_label": money.money_label(charge)}


def admin_ratings(limit: int = 100) -> dict:
    """Per-astrologer averages plus the newest 1 and 2 star ratings with their comments."""
    with db.connect() as con:
        ensure(con)
        stats = _rating_stats(con)
        names = {r[0]: r[1] for r in con.execute("select id, name from ac_astrologer").fetchall()}
        low = con.execute(
            """select id, created, astrologer_id, session_id, stars, comment from ac_rating
               where stars<=2 order by created desc limit ?""", (int(limit),)).fetchall()
    summary = []
    for astro_id, (count, total) in stats.items():
        tenths = rating_tenths_avg(count, total)
        summary.append({
            "astrologer_id": astro_id, "astrologer_name": names.get(astro_id, ""), "count": count,
            "average": f"{tenths // 10}.{tenths % 10}", "label": rating_text(count, total),
        })
    summary.sort(key=lambda item: (item["average"], item["astrologer_name"]))
    return {
        "summary": summary,
        "low": [{
            "id": r[0], "created": r[1], "astrologer_id": r[2], "astrologer_name": names.get(r[2], ""),
            "session_id": r[3], "stars": r[4], "comment": r[5],
        } for r in low],
    }


def block(device: str, astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        con.execute(
            "insert into ac_block(device, astrologer_id, created) values(?,?,?) on conflict(device, astrologer_id) do nothing",
            (device, astrologer_id, _iso()))
    return {"blocked": True}


def _live_session(con, column: str, value: str):
    return con.execute(
        f"select 1 from ac_session where {column}=? and status in ('ringing','active')",
        (value,)).fetchone()


def delete_device(device: str, refund_fn=None) -> dict:
    """Remove a seeker's live data. Card refunds use the newest Stripe top-ups first.

    Ledger rows stay. The device id is taken off the wallet account and payment rows.
    A failed refund is logged and the deletion still finishes.
    """
    device = (device or "").strip()
    if not device or len(device) > 200:
        raise ConnectError("bad_device", 400)
    with db.connect() as con:
        ensure(con)
        if _live_session(con, "device", device):
            raise ConnectError("session_active", 409)
        stripe_cents, apple_cents = _lock_wallet(con, device)
        payments = con.execute(
            """select id, gross_cents, coalesce(refunded_cents, 0) from ac_payment
               where device=? and provider='stripe' order by created desc, id desc""",
            (device,)).fetchall()
    left = int(stripe_cents)
    refunded = 0
    failed = 0
    applied: list[tuple[str, int]] = []
    for payment_id, gross, already in payments:
        if left <= 0:
            break
        room = int(gross) - int(already)
        if room <= 0:
            continue
        take = min(left, room)
        try:
            if refund_fn is None:
                raise RuntimeError("stripe_not_configured")
            refund_fn(payment_id, take, int(already))
        except Exception as err:
            log.warning("delete refund failed payment=%s cents=%s error=%s", payment_id, take, type(err).__name__)
            failed += take
            left -= take
            continue
        applied.append((payment_id, take))
        refunded += take
        left -= take
    failed += max(0, left)
    if apple_cents:
        log.warning("delete cleared apple balance cents=%s", int(apple_cents))
    with db.connect() as con:
        ensure(con)
        stripe_cents, apple_cents = _lock_wallet(con, device)
        balance = stripe_cents
        for payment_id, take in applied:
            if balance <= 0 or take <= 0:
                break
            take = min(balance, take)
            con.execute(
                "update ac_payment set refunded_cents=coalesce(refunded_cents, 0)+? where id=?",
                (take, payment_id))
            _post(con, "refund-" + payment_id + "-" + str(take) + "-" + str(balance), [
                (f"wallet:{device}", take, 0),
                ("cash:stripe", 0, take),
            ], "wallet_refund", payment_id)
            balance -= take
        if balance:
            _post(con, "writeoff-" + hashlib.sha256(device.encode()).hexdigest()[:16], [
                (f"wallet:{device}", balance, 0),
                ("writeoff:refund", 0, balance),
            ], "wallet_writeoff", "")
        if apple_cents:
            _post(con, "appleoff-" + hashlib.sha256(device.encode()).hexdigest()[:16], [
                (f"wallet:{device}", int(apple_cents), 0),
                ("writeoff:apple", 0, int(apple_cents)),
            ], "wallet_writeoff", "")
        demo_cents = _lock_demo(con, device)
        if demo_cents:
            _post(con, "demooff-" + hashlib.sha256(device.encode()).hexdigest()[:16], [
                (f"demo:{device}", int(demo_cents), 0),
                ("writeoff:demo", 0, int(demo_cents)),
            ], "wallet_writeoff", "")
            _set_demo(con, device, 0)
        _set_wallet(con, device, 0, 0)
        session_ids = [row[0] for row in con.execute("select id from ac_session where device=?", (device,)).fetchall()]
        for session_id in session_ids:
            con.execute("delete from ac_message where session_id=?", (session_id,))
        con.execute("delete from ac_session where device=?", (device,))
        con.execute("update ac_ledger set account=? where account=?", ("wallet:removed", "wallet:" + device))
        con.execute("update ac_ledger set account=? where account=?", ("demo:removed", "demo:" + device))
        con.execute("update ac_payment set device='' where device=?", (device,))
        con.execute("update ac_report set device='' where device=?", (device,))
        con.execute("update ac_rating set device='' where device=?", (device,))
        con.execute("update ac_apple_question set device='' where device=?", (device,))
        con.execute("delete from ac_block where device=?", (device,))
        con.execute("delete from ac_favorite where device=?", (device,))
        con.execute("delete from ac_notify where device=?", (device,))
        con.execute("delete from ac_push_token where device=?", (device,))
    return {
        "ok": True,
        "refunded_cents": refunded,
        "refund_failed_cents": failed,
        "apple_cents_cleared": int(apple_cents),
    }


def delete_astrologer(astrologer_id: str, cancel_fn=None) -> dict:
    """Unlist an astrologer, cancel the plan, and keep payout records.

    Unpaid earnings of at least $1 stay for the weekly payout. Less than $1 is forfeited.
    """
    protect_demo(astrologer_id)
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            "select stripe_subscription, status from ac_astrologer where id=?",
            (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        if row[1] == "deleted":
            return {"ok": True, "already": True, "forfeited": False, "unpaid_cents": 0}
        if _live_session(con, "astrologer_id", astrologer_id):
            raise ConnectError("session_active", 409)
        subscription = row[0] or ""
        unpaid = con.execute(
            "select coalesce(sum(amount_cents), 0) from ac_earning where astrologer_id=? and payout_id is null",
            (astrologer_id,)).fetchone()
    unpaid_cents = int(unpaid[0] if unpaid else 0)
    if subscription and cancel_fn:
        try:
            cancel_fn(subscription)
        except Exception as err:
            log.warning("delete subscription cancel failed subscription=%s error=%s", subscription, type(err).__name__)
    with db.connect() as con:
        ensure(con)
        if unpaid_cents < 100:
            con.execute(
                "update ac_earning set payout_id='forfeited' where astrologer_id=? and payout_id is null",
                (astrologer_id,))
        con.execute("delete from ac_astro_token where astrologer_id=?", (astrologer_id,))
        con.execute(
            """update ac_astrologer set status='deleted', online=0, photo='', bio='',
               plan_status='canceled', password_hash=? where id=?""",
            (hash_password(secrets.token_urlsafe(24)), astrologer_id))
    return {"ok": True, "forfeited": unpaid_cents < 100, "unpaid_cents": unpaid_cents}


def set_stripe_account(astrologer_id: str, account_id: str) -> None:
    protect_demo(astrologer_id)
    with db.connect() as con:
        ensure(con)
        con.execute("update ac_astrologer set stripe_account=? where id=?", (account_id, astrologer_id))


def astrologer_private(astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            """select email, stripe_account, status, online, name, stripe_customer, trial_used, plan_status,
                      payout_method, paypal_email
               from ac_astrologer where id=?""",
            (astrologer_id,)).fetchone()
    if not row:
        raise ConnectError("not_found", 404)
    return {
        "email": row[0], "stripe_account": row[1] or "", "status": row[2], "online": bool(row[3]),
        "name": row[4], "stripe_customer": row[5] or "", "trial_used": int(row[6] or 0), "plan_status": row[7],
        "payout_method": row[8] or "", "paypal_email": row[9] or "",
    }


def set_stripe_customer(astrologer_id: str, customer_id: str) -> None:
    protect_demo(astrologer_id)
    with db.connect() as con:
        ensure(con)
        con.execute("update ac_astrologer set stripe_customer=? where id=?", (customer_id, astrologer_id))


def grant_trial(astrologer_id: str) -> dict:
    protect_demo(astrologer_id)
    days = money.trial_days()
    if days <= 0:
        raise ConnectError("trial_unavailable", 400)
    moment = now()
    with db.connect() as con:
        ensure(con)
        row = con.execute("select trial_used, plan_status from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        if int(row[0] or 0) or row[1] in ("trialing", "active", "past_due"):
            raise ConnectError("trial_used", 409)
        ends = moment + timedelta(days=days)
        con.execute(
            """update ac_astrologer set plan_status='trialing', trial_ends=?, trial_used=1, grace_until=null
               where id=?""",
            (_iso(ends), astrologer_id))
    return {"plan_status": "trialing", "trial_ends": _iso(ends), "trial_days": days}


def apply_provider_plan(astrologer_id: str, stripe_status: str, period_end: str | None, trial_end: str | None, customer: str, subscription: str, interval: str = "") -> dict:
    protect_demo(astrologer_id)
    moment = now()
    status = (stripe_status or "").strip()
    mapped = {
        "trialing": "trialing", "active": "active", "past_due": "past_due",
        "canceled": "canceled", "unpaid": "canceled", "incomplete_expired": "canceled",
        "paused": "canceled",
    }.get(status, "none")
    with db.connect() as con:
        ensure(con)
        row = con.execute("select grace_until, trial_used from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row and customer:
            found = con.execute("select id, grace_until, trial_used from ac_astrologer where stripe_customer=?", (customer,)).fetchone()
            if found:
                astrologer_id = found[0]
                row = (found[1], found[2])
        if not row:
            raise ConnectError("not_found", 404)
        grace = row[0]
        if mapped == "past_due" and not grace:
            grace = _iso(moment + timedelta(days=money.grace_days()))
        if mapped != "past_due":
            grace = None if mapped in ("active", "trialing", "canceled", "none") else grace
        online_off = mapped in ("canceled", "none")
        con.execute(
            """update ac_astrologer set plan_status=?, plan_interval=?, trial_ends=?, period_end=?, grace_until=?,
               stripe_customer=?, stripe_subscription=?, trial_used=case when ? in ('trialing','active','past_due') then 1 else trial_used end,
               online=case when ? then 0 else online end
               where id=?""",
            (mapped, interval or "", trial_end, period_end, grace, customer or None, subscription or None, mapped, 1 if online_off else 0, astrologer_id))
    return {"id": astrologer_id, "plan_status": mapped}


def earnings(astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select s.id, s.mode, s.billed_cents, s.ended_at, e.amount_cents, e.platform_cents, e.fee_cents,
                      e.available_at, e.payout_id, coalesce(p.status, '')
               from ac_session s
               left join ac_earning e on e.session_id=s.id
               left join ac_payout p on p.id=e.payout_id
               where s.astrologer_id=? and s.status='ended' order by s.ended_at""",
            (astrologer_id,)).fetchall()
        payouts = con.execute(
            "select id, amount_cents, status, created, stripe_transfer from ac_payout where astrologer_id=? order by created",
            (astrologer_id,)).fetchall()
        plan = con.execute(
            "select plan_status, plan_interval, trial_ends, period_end, grace_until, stripe_customer from ac_astrologer where id=?",
            (astrologer_id,)).fetchone()
    sessions = [{
        "id": r[0], "mode": r[1], "billed_cents": r[2] or 0, "ended_at": r[3],
        "astro_cents": r[4] or 0, "platform_cents": r[5] or 0, "fee_cents": r[6] or 0,
        "available_at": r[7], "payout_id": r[8] or "",
        "payout_status": r[9] or "",
        "paid": (r[9] or "") == "paid",
        "gross_cents": r[2] or 0,
    } for r in rows]
    gross = sum(s["gross_cents"] for s in sessions)
    net = sum(s["astro_cents"] for s in sessions)
    fee = sum(s["platform_cents"] for s in sessions)
    unpaid = sum(s["astro_cents"] for s in sessions if not s.get("payout_id"))
    pending = sum(s["astro_cents"] for s in sessions if (s.get("payout_status") or "") in OPEN_PAYOUT_STATUSES)
    paid_cents = sum(s["astro_cents"] for s in sessions if s.get("paid"))
    renews = ""
    if plan:
        renews = plan[2] if plan[0] == "trialing" else (plan[3] or "")
    return {
        "sessions": sessions,
        "gross_cents": gross,
        "gross_label": money.money_label(gross),
        "fee_cents": fee,
        "fee_label": money.money_label(fee),
        "net_cents": net,
        "net_label": money.money_label(net),
        "unpaid_cents": unpaid,
        "unpaid_label": money.money_label(unpaid),
        "pending_cents": pending,
        "pending_label": money.money_label(pending),
        "paid_cents": paid_cents,
        "paid_label": money.money_label(paid_cents),
        "astro_cents": net,
        "platform_cents": fee,
        "plan_status": plan[0] if plan else "none",
        "plan_interval": plan[1] if plan else "",
        "renews_at": renews or "",
        "has_billing_account": bool(plan and plan[5]),
        "payouts": [{"id": p[0], "amount_cents": p[1], "status": p[2], "created": p[3], "stripe_transfer": p[4]} for p in payouts],
        **_next_payout(sessions),
    }


def _payout_monday(moment: datetime) -> datetime:
    utc = moment.astimezone(timezone.utc)
    day = utc.date()
    offset = (7 - day.weekday()) % 7
    monday = day + timedelta(days=offset)
    target = datetime(monday.year, monday.month, monday.day, 12, 0, 0, tzinfo=timezone.utc)
    if utc >= target:
        target += timedelta(days=7)
    return target


def _next_payout(sessions: list[dict]) -> dict:
    items = []
    for s in sessions:
        cents = int(s.get("astro_cents") or 0)
        if cents <= 0 or s.get("paid") or s.get("payout_id") or not s.get("available_at"):
            continue
        dt = _parse(s["available_at"])
        if not dt:
            continue
        items.append((_payout_monday(dt), cents))
    if not items:
        return {"next_payout_at": "", "next_payout_cents": 0, "next_payout_label": money.money_label(0)}
    items.sort(key=lambda pair: pair[0])
    earliest = items[0][0]
    upcoming = _payout_monday(now())
    target = upcoming if earliest < upcoming else earliest
    cents = sum(c for monday, c in items if monday <= target)
    return {"next_payout_at": target.isoformat(), "next_payout_cents": cents, "next_payout_label": money.money_label(cents)}


def astro_profile(astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            """select name, status, online, rate_cents, email, plan_status, plan_interval, trial_ends, period_end,
                      stripe_customer, trial_used, hours
               from ac_astrologer where id=?""",
            (astrologer_id,)).fetchone()
    if not row:
        raise ConnectError("not_found", 404)
    rate = int(row[3] or 0)
    plan_status = row[5] or "none"
    return {
        "name": row[0], "status": row[1], "online": True if _is_demo(astrologer_id) else bool(row[2]),
        "rate_cents": rate, "rate_label": money.money_label(rate, True), "email": row[4],
        # Listing plan, for the web page at /join. The apps ignore these fields.
        "plan_status": plan_status, "plan_interval": row[6] or "",
        "renews_at": (row[7] if plan_status == "trialing" else row[8]) or "",
        "has_billing_account": bool(row[9]), "trial_used": bool(int(row[10] or 0)),
        "hours": connect_hours.load(row[11]),
        "hours_label": connect_hours.summary(connect_hours.load(row[11]))["en"],
        "hours_label_hi": connect_hours.summary(connect_hours.load(row[11]))["hi"],
    }


def set_rate(astrologer_id: str, rate_cents: int) -> dict:
    protect_demo(astrologer_id)
    try:
        rate = money.check_rate(int(rate_cents))
    except money.MoneyError as e:
        raise ConnectError(e.code, 400) from e
    with db.connect() as con:
        ensure(con)
        row = con.execute("select status from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        if row[0] != "approved":
            raise ConnectError("not_approved", 403)
        con.execute("update ac_astrologer set rate_cents=? where id=?", (rate, astrologer_id))
    return {"rate_cents": rate, "rate_label": money.money_label(rate, True)}


def mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    if not local or not domain:
        return ""
    return local[:1] + "•••@" + domain


def _valid_email(email: str) -> bool:
    if len(email) > 120 or email.count("@") != 1:
        return False
    local, domain = email.split("@", 1)
    return bool(local and "." in domain and " " not in email)


def set_payout_method(astrologer_id: str, method: str, paypal_email: str = "", confirm_email: str = "") -> dict:
    protect_demo(astrologer_id)
    method = (method or "").strip().lower()
    if method == "razorpay":
        raise ConnectError("payout_unavailable", 400)
    if method not in ("paypal", "stripe"):
        raise ConnectError("bad_payout", 400)
    email = (paypal_email or "").strip().lower()
    confirm = (confirm_email or "").strip().lower()
    with db.connect() as con:
        ensure(con)
        row = con.execute("select id from ac_astrologer where id=?", (astrologer_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        if method == "paypal":
            if not _valid_email(email):
                raise ConnectError("bad_email", 400)
            if email != confirm:
                raise ConnectError("email_mismatch", 400)
            con.execute(
                "update ac_astrologer set payout_method='paypal', paypal_email=? where id=?",
                (email, astrologer_id))
        else:
            con.execute("update ac_astrologer set payout_method='stripe' where id=?", (astrologer_id,))
    return {"payout_method": method, "payout_mask": mask_email(email) if method == "paypal" else ""}


OPEN_PAYOUT_STATUSES = ("sending", "pending", "unclaimed")
WEEKLY_PAYOUT_PREFIX = "cron-"
PAYNOW_PAYOUT_PREFIX = "paynow-"
DEFAULT_SENDING_LEASE_SECONDS = 60
_FAILED_PAYPAL_ITEMS = frozenset({"FAILED", "DENIED", "BLOCKED", "RETURNED", "REFUNDED", "REVERSED"})
_FAILED_PAYPAL_BATCHES = frozenset({"DENIED", "CANCELED", "CANCELLED"})


def payout_batch_id(astrologer_id: str, moment: datetime | None = None) -> str:
    """Legacy ISO-week key. Weekly cron now uses the persisted ac_payout.id instead."""
    moment = moment or now()
    return "drishti-" + astrologer_id + "-" + moment.strftime("%G-W%V")


def _changed(cur) -> int:
    return int(getattr(cur, "rowcount", 1) or 0)


def _lock_astrologer(con, astrologer_id: str) -> None:
    if con.dialect == "postgres":
        con.execute("select id from ac_astrologer where id=? for update", (astrologer_id,))


def _open_payout_row(con, astrologer_id: str):
    return con.execute(
        "select id from ac_payout where astrologer_id=? and status in ('sending','pending','unclaimed')",
        (astrologer_id,)).fetchone()


def _ledger_posted(con, tx_id: str) -> bool:
    row = con.execute("select count(*) from ac_ledger where tx_id=?", (tx_id,)).fetchone()
    return int(row[0] or 0) > 0


def classify_paypal_status(batch_status: str, item_status: str) -> str:
    """Map PayPal batch/item status to paid, pending, unclaimed, or failed."""
    item = (item_status or "").strip().upper()
    batch = (batch_status or "").strip().upper()
    if item in _FAILED_PAYPAL_ITEMS or batch in _FAILED_PAYPAL_BATCHES:
        return "failed"
    if item == "UNCLAIMED":
        return "unclaimed"
    if item == "SUCCESS" or (batch == "SUCCESS" and item in ("", "SUCCESS")):
        return "paid"
    return "pending"


def _weekly_payout_dict(payout_id: str, astrologer_id: str, amount_cents: int, status: str,
                        provider: str, external_id: str, created: bool = True) -> dict:
    return {
        "id": payout_id,
        "astrologer_id": astrologer_id,
        "status": status,
        "amount_cents": int(amount_cents),
        "created": created,
        "provider": provider,
        "external_id": external_id or "",
    }


def payout_candidates(moment: datetime | None = None) -> list[dict]:
    moment = moment or now()
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select e.astrologer_id, a.stripe_account, coalesce(a.payout_method, ''), coalesce(a.paypal_email, ''),
                      coalesce(sum(e.amount_cents), 0)
               from ac_earning e join ac_astrologer a on a.id=e.astrologer_id
               where e.payout_id is null and e.available_at<=? and e.amount_cents>0
               group by e.astrologer_id, a.stripe_account, a.payout_method, a.paypal_email""",
            (_iso(moment),)).fetchall()
    out = []
    for astro_id, stripe_account, method, paypal_email, cents in rows:
        cents = int(cents)
        if cents < 100 or astro_id == connect_demo.DEMO_ID:
            continue
        method = method or ("stripe" if stripe_account else "")
        if method == "paypal" and paypal_email:
            out.append({"astrologer_id": astro_id, "method": "paypal", "stripe_account": stripe_account or "",
                        "paypal_email": paypal_email, "amount_cents": cents})
        elif method == "stripe" and stripe_account:
            out.append({"astrologer_id": astro_id, "method": "stripe", "stripe_account": stripe_account,
                        "paypal_email": "", "amount_cents": cents})
    return out


def mark_payout(astrologer_id: str, amount_cents: int, transfer_id: str, moment: datetime | None = None, provider: str = "stripe") -> dict:
    moment = moment or now()
    payout_id = "pay_" + astrologer_id + "_" + moment.strftime("%G-W%V")
    paypal = provider == "paypal"
    with db.connect() as con:
        ensure(con)
        prior = con.execute(
            "select status, stripe_transfer, amount_cents, paypal_batch from ac_payout where id=?",
            (payout_id,)).fetchone()
        already = (prior[3] if paypal else prior[1]) if prior else ""
        if prior and already:
            return {"id": payout_id, "status": prior[0], "amount_cents": prior[2], "created": False, "provider": provider}
        if not prior:
            con.execute(
                """insert into ac_payout(id, astrologer_id, amount_cents, stripe_transfer, paypal_batch, status, created)
                   values(?,?,?,?,?, 'paid', ?)""",
                (payout_id, astrologer_id, amount_cents, "" if paypal else transfer_id, transfer_id if paypal else "", _iso(moment)))
        elif paypal:
            con.execute(
                "update ac_payout set paypal_batch=?, status='paid', amount_cents=? where id=?",
                (transfer_id, amount_cents, payout_id))
        else:
            con.execute(
                "update ac_payout set stripe_transfer=?, status='paid', amount_cents=? where id=?",
                (transfer_id, amount_cents, payout_id))
        con.execute(
            "update ac_earning set payout_id=? where astrologer_id=? and payout_id is null and available_at<=?",
            (payout_id, astrologer_id, _iso(moment)))
        _post(con, "payout-" + payout_id, [
            (f"payable:{astrologer_id}", amount_cents, 0),
            ("cash:paypal" if paypal else "cash:stripe", 0, amount_cents),
        ], "payout", payout_id)
    return {"id": payout_id, "status": "paid", "amount_cents": amount_cents, "created": prior is None, "provider": provider}


def claim_weekly_payout(astrologer_id: str, moment: datetime | None = None) -> dict | None:
    """Atomically claim eligible weekly earnings and persist a payout row before PayPal/Stripe.

    Returns None when another worker already claimed the earnings, an open payout exists,
    or the unpaid available balance is under $1. The persisted payout id is the PayPal
    sender_batch_id, so retries reuse the same id and a later same-week payout gets a new one.
    """
    astrologer_id = (astrologer_id or "").strip()
    if not astrologer_id or astrologer_id == connect_demo.DEMO_ID:
        return None
    moment = moment or now()
    with db.connect() as con:
        ensure(con)
        _lock_astrologer(con, astrologer_id)
        if _open_payout_row(con, astrologer_id):
            return None
        info = con.execute(
            """select coalesce(payout_method, ''), coalesce(paypal_email, ''), coalesce(stripe_account, '')
               from ac_astrologer where id=?""",
            (astrologer_id,)).fetchone()
        if not info:
            return None
        method = info[0] or ("stripe" if info[2] else "")
        paypal_email = info[1] or ""
        stripe_account = info[2] or ""
        if method == "paypal" and not paypal_email:
            return None
        if method == "stripe" and not stripe_account:
            return None
        if method not in ("paypal", "stripe"):
            return None
        rows = con.execute(
            """select session_id, amount_cents from ac_earning
               where astrologer_id=? and payout_id is null and available_at<=? and amount_cents>0""",
            (astrologer_id, _iso(moment))).fetchall()
        ids = [r[0] for r in rows]
        cents = sum(int(r[1] or 0) for r in rows)
        if not ids or cents < 100:
            return None
        payout_id = WEEKLY_PAYOUT_PREFIX + astrologer_id + "-" + secrets.token_hex(8)
        claimed = 0
        for sid in ids:
            cur = con.execute(
                "update ac_earning set payout_id=? where session_id=? and payout_id is null",
                (payout_id, sid))
            claimed += _changed(cur)
        if claimed != len(ids):
            raise ConnectError("payout_in_progress", 409, "These earnings changed while paying.")
        con.execute(
            """insert into ac_payout(id, astrologer_id, amount_cents, stripe_transfer, paypal_batch, status, created,
                                    paypal_status, paypal_item_status)
               values(?,?,?,'','','sending',?,'','')""",
            (payout_id, astrologer_id, cents, _iso(moment)))
    return {
        "payout_id": payout_id,
        "astrologer_id": astrologer_id,
        "amount_cents": cents,
        "method": method,
        "paypal_email": paypal_email,
        "stripe_account": stripe_account,
        "count": len(ids),
        "status": "sending",
        "paypal_batch": "",
        "stripe_transfer": "",
    }


def claim_weekly_payouts(moment: datetime | None = None) -> list[dict]:
    claimed = []
    for row in payout_candidates(moment):
        try:
            got = claim_weekly_payout(row["astrologer_id"], moment)
        except ConnectError:
            continue
        if got:
            claimed.append(got)
    return claimed


def sending_lease_seconds() -> int:
    """How long a brand-new sending claim is owned by the worker that created it."""
    return _int_env("PAYOUT_SENDING_LEASE_SECONDS", DEFAULT_SENDING_LEASE_SECONDS)


def _sending_lease_expired(created: str, moment: datetime | None = None) -> bool:
    lease = sending_lease_seconds()
    if lease <= 0:
        return True
    started = _parse(created)
    if not started:
        return True
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    current = moment or now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current >= started + timedelta(seconds=lease)


def list_open_weekly_payouts() -> list[dict]:
    """Open cron and Pay-now payouts that still need a send retry or PayPal reconciliation.

    status='sending' rows younger than the lease window stay with the worker that claimed
    them, so a concurrent cron cannot fire a second PayPal POST for the same batch.
    """
    moment = now()
    with db.connect() as con:
        ensure(con)
        rows = con.execute(
            """select p.id, p.astrologer_id, p.amount_cents, p.status, coalesce(p.paypal_batch, ''),
                      coalesce(p.stripe_transfer, ''), coalesce(p.paypal_status, ''), coalesce(p.paypal_item_status, ''),
                      coalesce(a.payout_method, ''), coalesce(a.paypal_email, ''), coalesce(a.stripe_account, ''),
                      p.created
               from ac_payout p join ac_astrologer a on a.id=p.astrologer_id
               where (p.id like ? or p.id like ?) and p.status in ('sending','pending','unclaimed')
               order by p.created""",
            (WEEKLY_PAYOUT_PREFIX + "%", PAYNOW_PAYOUT_PREFIX + "%")).fetchall()
    out = []
    for row in rows:
        if row[3] == "sending" and not _sending_lease_expired(row[11], moment):
            continue
        method = row[8] or ("paypal" if row[4] else ("stripe" if row[10] else ""))
        if row[4]:
            method = "paypal"
        elif row[5]:
            method = "stripe"
        out.append({
            "payout_id": row[0],
            "astrologer_id": row[1],
            "amount_cents": int(row[2] or 0),
            "status": row[3],
            "paypal_batch": row[4],
            "stripe_transfer": row[5],
            "paypal_status": row[6],
            "paypal_item_status": row[7],
            "method": method,
            "paypal_email": row[9],
            "stripe_account": row[10],
        })
    return out


def record_weekly_submit(payout_id: str, external_id: str, provider: str,
                         paypal_status: str = "", item_status: str = "") -> dict:
    """Store the provider id after PayPal/Stripe accepts the payout. Does not mark paid."""
    paypal = provider == "paypal"
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            "select astrologer_id, amount_cents, status from ac_payout where id=?", (payout_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        astrologer_id, cents, status = row[0], int(row[1]), row[2]
        if status == "paid":
            return _weekly_payout_dict(payout_id, astrologer_id, cents, "paid", provider, external_id, created=False)
        next_status = "pending" if paypal else "sending"
        if paypal:
            con.execute(
                """update ac_payout set paypal_batch=?, paypal_status=?, paypal_item_status=?, status=?
                   where id=? and status in ('sending','pending','unclaimed')""",
                (external_id, paypal_status or "", item_status or "", next_status, payout_id))
        else:
            con.execute(
                "update ac_payout set stripe_transfer=? where id=? and status='sending'",
                (external_id, payout_id))
    return _weekly_payout_dict(payout_id, astrologer_id, cents, next_status if paypal else status, provider, external_id)


def complete_weekly_payout(payout_id: str, external_id: str, provider: str,
                           paypal_status: str = "", item_status: str = "") -> dict:
    """Mark a claimed weekly payout paid and post the ledger once."""
    paypal = provider == "paypal"
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            "select astrologer_id, amount_cents, status from ac_payout where id=?", (payout_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        astrologer_id, cents, status = row[0], int(row[1]), row[2]
        if status != "paid":
            con.execute(
                """update ac_payout set status='paid', stripe_transfer=?, paypal_batch=?,
                          paypal_status=?, paypal_item_status=? where id=?""",
                ("" if paypal else external_id, external_id if paypal else "",
                 paypal_status or ("SUCCESS" if paypal else ""), item_status or ("SUCCESS" if paypal else ""),
                 payout_id))
            if not _ledger_posted(con, "payout-" + payout_id):
                _post(con, "payout-" + payout_id, [
                    (f"payable:{astrologer_id}", cents, 0),
                    ("cash:paypal" if paypal else "cash:stripe", 0, cents),
                ], "payout", payout_id)
        count = con.execute("select count(*) from ac_earning where payout_id=?", (payout_id,)).fetchone()[0]
    out = _weekly_payout_dict(payout_id, astrologer_id, cents, "paid", provider, external_id, created=status != "paid")
    out["count"] = int(count)
    return out


def fail_weekly_payout(payout_id: str, reason: str = "", paypal_status: str = "", item_status: str = "") -> dict:
    """Release claimed earnings after a definite PayPal/Stripe failure so they can be paid later."""
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            """select p.astrologer_id, p.amount_cents, p.status, coalesce(p.paypal_batch, ''), coalesce(p.stripe_transfer, ''),
                      coalesce(a.payout_method, '')
               from ac_payout p join ac_astrologer a on a.id=p.astrologer_id
               where p.id=?""",
            (payout_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        astrologer_id, cents, status = row[0], int(row[1]), row[2]
        paypal = (row[5] == "paypal") or bool(row[3])
        provider = "paypal" if paypal else "stripe"
        external = row[3] or row[4]
        if status == "failed":
            return _weekly_payout_dict(payout_id, astrologer_id, cents, "failed", provider, external, created=False)
        if status == "paid" and _ledger_posted(con, "payout-" + payout_id) and not _ledger_posted(con, "payout-reverse-" + payout_id):
            _post(con, "payout-reverse-" + payout_id, [
                (f"payable:{astrologer_id}", 0, cents),
                ("cash:paypal" if paypal else "cash:stripe", cents, 0),
            ], "payout_reversal", payout_id)
        con.execute("update ac_earning set payout_id=null where payout_id=?", (payout_id,))
        con.execute(
            """update ac_payout set status='failed', paypal_status=?, paypal_item_status=?, note=?
               where id=?""",
            (paypal_status or "", item_status or "", (reason or "")[:500], payout_id))
    return _weekly_payout_dict(payout_id, astrologer_id, cents, "failed", provider, external, created=False)


def apply_paypal_payout_status(payout_id: str, batch_id: str, batch_status: str, item_status: str) -> dict:
    """Reconcile a submitted PayPal batch. Failed/returned items are released; unclaimed stays open."""
    kind = classify_paypal_status(batch_status, item_status)
    if kind == "paid":
        return complete_weekly_payout(payout_id, batch_id, "paypal", batch_status, item_status)
    if kind == "failed":
        return fail_weekly_payout(payout_id, "paypal_" + (item_status or batch_status or "failed").lower(),
                                  batch_status, item_status)
    with db.connect() as con:
        ensure(con)
        row = con.execute(
            "select astrologer_id, amount_cents, status from ac_payout where id=?", (payout_id,)).fetchone()
        if not row:
            raise ConnectError("not_found", 404)
        if row[2] != "paid":
            con.execute(
                """update ac_payout set status=?, paypal_batch=?, paypal_status=?, paypal_item_status=?
                   where id=? and status in ('sending','pending','unclaimed')""",
                (kind, batch_id, batch_status or "", item_status or "", payout_id))
        astrologer_id, cents = row[0], int(row[1])
    return _weekly_payout_dict(payout_id, astrologer_id, cents, kind, "paypal", batch_id, created=False)


def incoming(astrologer_id: str) -> list[dict]:
    return [s for s in astro_live(astrologer_id)["ringing"]]


def astro_live(astrologer_id: str) -> dict:
    with db.connect() as con:
        ensure(con)
        expire_unanswered(con)
        rows = con.execute(
            "select id from ac_session where astrologer_id=? and status in ('ringing','active') order by created_at",
            (astrologer_id,)).fetchall()
        sessions = [session_view(r[0], con) for r in rows]
        astro = _load_astro(con, astrologer_id)
    active = next((s for s in sessions if s["status"] == "active"), None)
    return {
        "online": (True if _is_demo(astrologer_id) else bool(astro and astro[3])) and not active,
        "in_session": bool(active),
        "session": active,
        "ringing": [s for s in sessions if s["status"] == "ringing"],
    }


def redeem_apple_question(device: str, transaction_id: str, signed_transaction: str | None):
    import connect_storekit
    try:
        info = connect_storekit.verify_transaction(transaction_id, signed_transaction, source="chat")
    except connect_storekit.StoreKitError as e:
        status = 400 if e.code == "payment_invalid" else 503
        raise ConnectError(e.code, status, e.message) from e
    except Exception as e:
        log.warning("apple redeem failed error=%s", type(e).__name__)
        raise ConnectError("billing_unavailable", 503, "The App Store could not be checked.") from e
    if info.get("product_id") != money.ACHARYA_PRODUCT:
        raise ConnectError("payment_invalid", 400, "The App Store did not accept that purchase.")
    txn = info["transaction_id"]
    with db.connect() as con:
        ensure(con)
        row = con.execute("select device, state from ac_apple_question where transaction_id=?", (txn,)).fetchone()
        if row and row[1] == "consumed":
            raise ConnectError("payment_used", 400, "That purchase was already used.")
        if row and row[1] == "reserved" and row[0] != device:
            raise ConnectError("payment_in_progress", 409, "That purchase is already in use.")
        if row:
            con.execute("update ac_apple_question set state='reserved', device=?, ts=? where transaction_id=?", (device, _iso(), txn))
        else:
            con.execute(
                "insert into ac_apple_question(transaction_id, device, state, ts) values(?,?,'reserved',?)",
                (txn, device, _iso()))
    return {"kind": "apple", "id": txn}


def finish_apple(redemption: dict) -> None:
    with db.connect() as con:
        ensure(con)
        con.execute(
            "update ac_apple_question set state='consumed', consumed_at=? where transaction_id=? and state!='consumed'",
            (_iso(), redemption["id"]))


def release_apple(redemption: dict) -> None:
    with db.connect() as con:
        ensure(con)
        con.execute(
            "update ac_apple_question set state='released' where transaction_id=? and state='reserved'",
            (redemption["id"],))
