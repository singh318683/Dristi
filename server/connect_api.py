"""HTTP API for personal astrologers. Off unless ASTROLOGER_CONNECT_ENABLED is set."""
from __future__ import annotations

import hmac
import logging
import os
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

import connect_livekit
import connect_paypal
import connect_store as store
import connect_stripe
import db
import alerts
import push

log = logging.getLogger("drishti.connect")

APP_SHELLS = ("ios", "android")
# Server-to-server and admin calls carry no app shell header. They are never
# limited by ASTROLOGER_CONNECT_PLATFORMS.
_PLATFORM_EXEMPT = (
    "/api/connect/stripe/webhook",
    "/api/connect/livekit/webhook",
    "/api/connect/admin/",
)


# What /join may call from a plain browser when the platform list leaves "web" out.
_BROWSER_ASTROLOGER_PATHS = frozenset({
    "/api/connect/apply",
    "/api/connect/invite/check",
    "/api/connect/invite/config",
    "/api/connect/astro/login",
    "/api/connect/astro/password",
    "/api/connect/astro/me",
    "/api/connect/astro/online",
    "/api/connect/astro/hours",
    "/api/connect/astro/trial",
    "/api/connect/astro/plan",
    "/api/connect/astro/portal",
})


def _flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def feature_on() -> bool:
    return _flag("ASTROLOGER_CONNECT_ENABLED")


def app_shell(request: Request | None) -> str:
    """'ios' or 'android' when the request comes from one of the apps, else ''.

    The iOS app and the Android app send X-Drishti-Shell. A plain browser does not.
    """
    if request is None:
        return ""
    raw = (request.headers.get("x-drishti-shell") or "").strip().lower()
    return raw if raw in APP_SHELLS else ""


def allowed_platforms() -> tuple[str, ...] | None:
    """ASTROLOGER_CONNECT_PLATFORMS, e.g. "ios,android". None when unset: every client.

    "web" may be listed to keep the feature on in a plain browser as well.
    """
    raw = (os.environ.get("ASTROLOGER_CONNECT_PLATFORMS") or "").strip().lower()
    if not raw:
        return None
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def platform_allowed(request: Request | None) -> bool:
    allowed = allowed_platforms()
    if allowed is None:
        return True
    return (app_shell(request) or "web") in allowed


def enabled_for(request: Request | None) -> bool:
    """The feature is on, the store is ready, and this client may see it."""
    return store_ready() and platform_allowed(request)


def google_pay_enabled(request: Request | None) -> bool:
    """Google Pay in the Stripe wallet sheet. Android app only, and only when the flag is on."""
    return enabled_for(request) and app_shell(request) == "android" and _flag("ANDROID_GOOGLE_PAY_ENABLED")


def chat_locked_after_end(request: Request | None) -> bool:
    """Google Play's 1:1 service exception needs the session not to be available afterwards.

    On by default for the Android app. CONNECT_LOCK_ENDED_CHATS=1 locks every client.
    """
    return app_shell(request) == "android" or _flag("CONNECT_LOCK_ENDED_CHATS")


def _platform_gate(request: Request) -> None:
    path = request.url.path
    if not path.startswith("/api/connect/"):
        return
    if any(path.startswith(prefix) for prefix in _PLATFORM_EXEMPT):
        return
    # The standalone astrologer page (/join). A plain browser (no X-Drishti-Shell) may reach
    # only these astrologer endpoints even when "web" is not listed. The Android app is still
    # refused sign-up by _refuse_android_signup, the plan endpoints still refuse every app shell,
    # and customer-facing endpoints and the astrologers list stay limited.
    if path.rstrip("/") in _BROWSER_ASTROLOGER_PATHS and app_shell(request) == "":
        return
    if feature_on() and not platform_allowed(request):
        raise HTTPException(404, "connect_disabled")


router = APIRouter(dependencies=[Depends(_platform_gate)])


def public_plans() -> dict:
    if not store_ready():
        return {}
    import connect_money as money
    low, high = money.rate_bounds()
    return {
        "provider_trial_days": money.trial_days(),
        "provider_monthly_label": (os.environ.get("PROVIDER_MONTHLY_LABEL") or "$9.99").strip() or "$9.99",
        "provider_yearly_label": (os.environ.get("PROVIDER_YEARLY_LABEL") or "$99").strip() or "$99",
        "rate_min_cents": low,
        "rate_max_cents": high,
        "platform_commission_rate": (os.environ.get("PLATFORM_COMMISSION_RATE") or "0.05").strip() or "0.05",
    }


def publishable_key() -> str:
    if not store_ready():
        return ""
    return (os.environ.get("STRIPE_PUBLISHABLE_KEY") or "").strip()


def store_ready() -> bool:
    if not feature_on():
        return False
    if db.dialect_of() == "postgres":
        return True
    return _flag("ASTROLOGER_CONNECT_ALLOW_SQLITE")


def _gate() -> None:
    if not feature_on():
        raise HTTPException(404, "connect_disabled")
    if not store_ready():
        raise HTTPException(503, "connect_unavailable")


def _secret_match(got: str, expected: str) -> bool:
    got = got or ""
    expected = expected or ""
    if not expected or len(got) != len(expected):
        return False
    return hmac.compare_digest(got, expected)


def _admin(request: Request) -> None:
    _gate()
    token = (os.environ.get("ADMIN_TOKEN") or "").strip()
    header = request.headers.get("authorization") or ""
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token or not _secret_match(bearer, token):
        raise HTTPException(401, "unauthorized")


def _astro_id(request: Request, *, allow_password_change: bool = False) -> str:
    header = request.headers.get("authorization") or ""
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else ""
    try:
        astro_id = store.astro_from_token(bearer)
    except store.ConnectError as e:
        raise HTTPException(e.status, e.code) from e
    if not allow_password_change and store.password_must_change(astro_id):
        raise HTTPException(409, "must_change")
    return astro_id


def _ios_shell(request: Request) -> bool:
    """True when the iOS app marks the request. Safari does not send this."""
    return app_shell(request) == "ios"


def _refuse_native_plan(request: Request) -> None:
    """The listing plan is sold on the website only, never inside the iOS or Android app."""
    if app_shell(request):
        raise HTTPException(403, "plan_not_in_app")


def _refuse_android_signup(request: Request) -> None:
    """Astrologers register on the website. The Android app offers sign-in only."""
    if app_shell(request) == "android":
        raise HTTPException(403, "signup_not_in_app")


def _client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded[:80]
    if request.client and request.client.host:
        return request.client.host[:80]
    return ""


def _run(fn):
    try:
        return fn()
    except store.ConnectError as e:
        detail = {"error": e.code, **e.extra} if e.extra else e.code
        raise HTTPException(e.status, detail) from e


def _stripe_error(err: connect_stripe.StripeError, *, payout: bool = False) -> HTTPException:
    code = connect_stripe.payout_code(err) if payout else (err.code or "stripe_rejected")
    return HTTPException(502, code)


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: str
    name: str
    specialties: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    years: int = 0
    bio: str = ""
    rate_cents: int
    photo: str = ""
    invite_code: str = Field(default="", max_length=40)
    verification_code: str = Field(default="", max_length=12)


class InviteCheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=200)
    code: str = Field(default="", max_length=40)


class InviteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=200)
    name: str = Field(default="", max_length=80)
    send_email: bool = True


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: str


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str


class OnlineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    online: bool


class QuoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    astrologer_id: str


class SessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    astrologer_id: str
    mode: Literal["chat", "call"]
    question: str = ""
    profile: dict | None = None
    idempotency_key: str = ""


class DeviceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str


class HeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "astrologer"]
    device: str = ""


class MediaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "astrologer"]
    device: str = ""
    sent: bool = False
    heard: bool = False
    blocked: bool = False


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender: Literal["user", "astrologer"]
    body: str
    device: str = ""


class IntentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    product_id: str
    idempotency_key: str = ""


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    payment_intent: str


class AppleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    product_id: str
    transaction_id: str
    signed_transaction: str = ""


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    astrologer_id: str
    session_id: str = ""
    reason: str


class RatingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    session_id: str
    stars: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewed: bool


class BlockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    astrologer_id: str


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "suspend", "remove"]


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval: Literal["month", "year"]


class DemoCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    code: str = ""


@router.get("/api/connect/astrologers")
def api_list(device: str, tz: str = ""):
    """Online astrologers, plus this device's favourites (online or not). tz is the
    customer's IANA time zone, so usual hours read in their own time."""
    _gate()
    return {
        "astrologers": _run(lambda: store.list_astrologers(device, tz)),
        "favorites": _run(lambda: store.favorite_astrologers(device, tz)),
        "demo_code": store.demo_code_configured(),
    }


class FavoriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    astrologer_id: str
    favorite: bool


class NotifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    astrologer_id: str
    notify: bool


class PushTokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str
    platform: Literal["android", "ios"]
    token: str = ""
    lang: str = "en"


@router.post("/api/connect/favorites")
def api_favorite(body: FavoriteIn):
    _gate()
    return _run(lambda: store.set_favorite(body.device, body.astrologer_id, body.favorite))


@router.post("/api/connect/notify")
def api_notify(body: NotifyIn):
    _gate()
    return _run(lambda: store.set_notify(body.device, body.astrologer_id, body.notify))


@router.post("/api/connect/push/register")
def api_push_register(body: PushTokenIn):
    """The iOS and Android apps send their push token here. Nothing is sent until the
    FCM or APNs env vars are set on the server."""
    _gate()
    return _run(lambda: store.register_push(body.device, body.platform, body.token, body.lang))


@router.post("/api/connect/demo/unlock")
def api_demo_unlock(body: DemoCodeIn):
    _gate()
    return _run(lambda: store.unlock_demo(body.device, body.code))


@router.post("/api/connect/demo/credit")
def api_demo_credit(body: DeviceIn):
    _gate()
    return _run(lambda: store.grant_demo_credit(body.device))


@router.get("/api/connect/invite/config")
def api_invite_config():
    """Public join address. The page and both sites read this so the domain stays configurable."""
    _gate()
    return {"join_url": alerts.join_page_url(), "contact": alerts.DEFAULT_TO, "days": store.INVITE_DAYS}


@router.post("/api/connect/invite/check")
def api_invite_check(body: InviteCheckIn, request: Request):
    """Email plus invite code, typed or taken from the link. Does not consume the invite."""
    _gate()
    return _run(lambda: store.check_invite(body.email, body.code, _client_ip(request)))


@router.post("/api/connect/apply")
def api_apply(body: ApplyIn, request: Request):
    _gate()
    _refuse_android_signup(request)
    return _run(lambda: store.apply_astrologer(
        body.email, body.password, body.name, body.specialties, body.languages, body.years, body.bio,
        body.rate_cents, body.photo, body.invite_code, body.verification_code, _client_ip(request)))


@router.post("/api/connect/astro/login")
def api_login(body: LoginIn):
    _gate()
    return _run(lambda: store.astro_login(body.email, body.password))


@router.post("/api/connect/astro/password")
def api_password(body: PasswordIn, request: Request):
    _gate()
    astro_id = _astro_id(request, allow_password_change=True)
    return _run(lambda: store.change_astro_password(astro_id, body.password))


@router.get("/api/connect/astro/me")
def api_me(request: Request):
    _gate()
    astro_id = _astro_id(request)
    return {**_run(lambda: store.astro_profile(astro_id)), "plans": public_plans()}


class RateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rate_cents: int


@router.post("/api/connect/astro/rate")
def api_rate(body: RateIn, request: Request):
    _gate()
    astro_id = _astro_id(request)
    return _run(lambda: store.set_rate(astro_id, body.rate_cents))


def _push_throttle_hours() -> float:
    try:
        return max(0.0, float(os.environ.get("PUSH_THROTTLE_HOURS") or "3"))
    except ValueError:
        return 3.0


def _announce_online(astro_id: str) -> None:
    """Tell subscribed devices. Never raises, and waits at most push.WAIT_LIMIT seconds."""
    try:
        platforms = push.ready_platforms()
        if not platforms:
            return
        targets = store.claim_online_pushes(astro_id, platforms, _push_throttle_hours())
        if targets:
            push.notify_online(astro_id, store.astro_name(astro_id), targets, on_gone=store.drop_push_token)
    except Exception:  # noqa: BLE001 - notifications must never break going online
        push.log.warning("online notifications skipped")


@router.post("/api/connect/astro/online")
def api_online(body: OnlineIn, request: Request):
    _gate()
    astro_id = _astro_id(request)
    was_online = store.is_online(astro_id) if body.online else True
    result = _run(lambda: store.set_online(astro_id, body.online))
    if body.online and not was_online and result.get("online"):
        _announce_online(astro_id)
    return result


class HoursIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tz: str = "Asia/Kolkata"
    days: dict[str, list[list[str]]] = Field(default_factory=dict)


@router.post("/api/connect/astro/hours")
def api_hours(body: HoursIn, request: Request):
    _gate()
    astro_id = _astro_id(request)
    return _run(lambda: store.set_hours(astro_id, {"tz": body.tz, "days": body.days}))


@router.get("/api/connect/astro/incoming")
def api_incoming(request: Request):
    _gate()
    astro_id = _astro_id(request)
    return {"sessions": _run(lambda: store.incoming(astro_id))}


@router.get("/api/connect/astro/live")
def api_astro_live(request: Request):
    _gate()
    astro_id = _astro_id(request)
    return _run(lambda: store.astro_live(astro_id))


def _payouts_ready(secret: str, account_id: str) -> bool:
    if not secret or not account_id:
        return False
    try:
        account = connect_stripe.retrieve_account(secret, account_id)
    except connect_stripe.StripeError:
        return False
    return connect_stripe.payouts_ready(account)


@router.get("/api/connect/astro/earnings")
def api_earnings(request: Request):
    _gate()
    astro_id = _astro_id(request)
    view = _run(lambda: store.earnings(astro_id))
    info = _run(lambda: store.astrologer_private(astro_id))
    account = info.get("stripe_account") or ""
    method = info.get("payout_method") or ""
    paypal_email = info.get("paypal_email") or ""
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    view["payout_method"] = method
    view["payout_mask"] = store.mask_email(paypal_email) if method == "paypal" else ""
    if method == "paypal" and paypal_email:
        view["has_payout_account"] = True
        view["payouts_ready"] = True
    else:
        view["has_payout_account"] = bool(account)
        view["payouts_ready"] = _payouts_ready(secret, account) if account else False
        if account and not method:
            view["payout_method"] = "stripe"
    return view


class PayoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["paypal", "stripe"]
    paypal_email: str = ""
    confirm_email: str = ""


@router.post("/api/connect/astro/payout")
def api_payout_method(body: PayoutIn, request: Request):
    _gate()
    astro_id = _astro_id(request)
    return _run(lambda: store.set_payout_method(astro_id, body.method, body.paypal_email, body.confirm_email))


@router.post("/api/connect/astro/stripe")
def api_stripe_onboard(request: Request):
    _gate()
    astro_id = _astro_id(request)
    _run(lambda: store.protect_demo(astro_id))
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    public = (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")
    if not secret or not public:
        raise HTTPException(503, "stripe_not_configured")
    info = _run(lambda: store.astrologer_private(astro_id))
    account = info["stripe_account"]
    if not account:
        try:
            created = connect_stripe.create_express_account(secret, info["email"], "acct-astro-v2-" + astro_id)
        except connect_stripe.StripeError as e:
            raise _stripe_error(e, payout=True) from e
        account = str((created or {}).get("id") or "")
        if not account:
            raise HTTPException(502, "payout_setup_failed")
        store.set_stripe_account(astro_id, account)
    try:
        link = connect_stripe.create_account_link(secret, account, public + "/#astro", public + "/#astro")
    except connect_stripe.StripeError as e:
        raise _stripe_error(e, payout=True) from e
    return {"url": link.get("url") or ""}


@router.post("/api/connect/quote")
def api_quote(body: QuoteIn):
    _gate()
    return _run(lambda: store.quote(body.device, body.astrologer_id))


@router.get("/api/connect/wallet")
def api_wallet(device: str):
    _gate()
    return _run(lambda: store.wallet_view(device))


@router.post("/api/connect/wallet/intent")
def api_intent(body: IntentIn):
    _gate()
    import connect_money as money
    try:
        cents = money.product_cents(body.product_id)
    except money.MoneyError as e:
        raise HTTPException(400, e.code) from e
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    if not secret:
        raise HTTPException(503, "stripe_not_configured")
    nonce = (body.idempotency_key or "").strip()[:80] or secrets.token_hex(8)
    try:
        intent = connect_stripe.create_payment_intent(secret, cents, {
            "device": body.device,
            "product_id": body.product_id,
            "purpose": "wallet",
        }, "pi-" + nonce)
    except connect_stripe.StripeError as e:
        raise _stripe_error(e) from e
    public = (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")
    return {
        "id": intent.get("id") or "",
        "client_secret": intent.get("client_secret"),
        "product_id": body.product_id,
        "amount_cents": cents,
        "return_url": (public + "/#wallet") if public else "",
    }


@router.post("/api/connect/wallet/confirm")
def api_confirm(body: ConfirmIn):
    _gate()
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    if not secret:
        raise HTTPException(503, "stripe_not_configured")
    try:
        intent = connect_stripe.retrieve_payment_intent(secret, body.payment_intent)
    except connect_stripe.StripeError as e:
        raise HTTPException(502, e.code) from e
    status = str(intent.get("status") or "")
    meta = intent.get("metadata") or {}
    if status != "succeeded":
        if status in ("processing", "requires_action", "requires_confirmation", "requires_capture"):
            raise HTTPException(409, "payment_pending")
        raise HTTPException(400, "payment_invalid")
    device = (body.device or "").strip()
    if meta.get("purpose") != "wallet" or str(meta.get("device") or "") != device:
        raise HTTPException(400, "payment_invalid")
    result = _run(lambda: store.credit_topup(device, "stripe", str(meta.get("product_id") or ""), str(intent.get("id") or "")))
    return {"ok": True, **result}


@router.post("/api/connect/wallet/apple")
def api_apple(body: AppleIn):
    _gate()
    raise HTTPException(400, "live_sessions_use_stripe")


@router.post("/api/connect/stripe/webhook")
async def api_stripe_webhook(request: Request):
    _gate()
    secret = (os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip()
    if not secret:
        raise HTTPException(503, "stripe_not_configured")
    payload = await request.body()
    try:
        event = connect_stripe.verify_event(payload, request.headers.get("stripe-signature") or "", secret)
    except connect_stripe.StripeError as e:
        raise HTTPException(400, e.code) from e
    return apply_stripe_event(event)


def apply_stripe_event(event: dict) -> dict:
    kind = event.get("type") or ""
    if kind.startswith("customer.subscription.") or kind == "invoice.payment_failed":
        return _apply_subscription_event(event)
    if kind != "payment_intent.succeeded":
        return {"ok": True, "ignored": True}
    obj = (event.get("data") or {}).get("object") or {}
    meta = obj.get("metadata") or {}
    if meta.get("purpose") != "wallet":
        return {"ok": True, "ignored": True}
    payment_id = str(obj.get("id") or "")
    result = store.credit_topup(str(meta.get("device") or ""), "stripe", str(meta.get("product_id") or ""), payment_id)
    return {"ok": True, **result}


def _unix_iso(value) -> str | None:
    if not value:
        return None
    from datetime import datetime, timezone
    try:
        return datetime.fromtimestamp(int(value), timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _apply_subscription_event(event: dict) -> dict:
    kind = event.get("type") or ""
    obj = (event.get("data") or {}).get("object") or {}
    if kind == "invoice.payment_failed":
        customer = str(obj.get("customer") or "")
        sub = str(obj.get("subscription") or "")
        astro = ""
        meta = obj.get("metadata") or {}
        if isinstance(meta, dict):
            astro = str(meta.get("astrologer_id") or "")
        if not astro and customer:
            with __import__("db").connect() as con:
                store.ensure(con)
                row = con.execute("select id from ac_astrologer where stripe_customer=?", (customer,)).fetchone()
                astro = row[0] if row else ""
        if not astro:
            return {"ok": True, "ignored": True}
        return {"ok": True, **store.apply_provider_plan(astro, "past_due", None, None, customer, sub, "")}
    meta = (obj.get("metadata") or {}) if isinstance(obj, dict) else {}
    astro = str(meta.get("astrologer_id") or "")
    customer = str(obj.get("customer") or "")
    if not astro and customer:
        with __import__("db").connect() as con:
            store.ensure(con)
            row = con.execute("select id from ac_astrologer where stripe_customer=?", (customer,)).fetchone()
            astro = row[0] if row else ""
    if not astro:
        return {"ok": True, "ignored": True}
    items = ((obj.get("items") or {}).get("data") or [])
    interval = ""
    if items:
        interval = str((((items[0].get("price") or {}).get("recurring") or {}).get("interval")) or "")
    status = "canceled" if kind == "customer.subscription.deleted" else str(obj.get("status") or "")
    result = store.apply_provider_plan(
        astro, status, _unix_iso(obj.get("current_period_end")), _unix_iso(obj.get("trial_end")),
        customer, str(obj.get("id") or ""), interval)
    return {"ok": True, **result}


@router.post("/api/connect/sessions")
def api_start(body: SessionIn):
    _gate()
    return _run(lambda: store.start_session(body.device, body.astrologer_id, body.mode, body.question, body.profile, body.idempotency_key))


@router.get("/api/connect/sessions/{session_id}")
def api_session(session_id: str, request: Request, device: str = ""):
    _gate()
    astro_id = None
    header = request.headers.get("authorization") if request else ""
    if header:
        astro_id = _astro_id(request)
    view = _run(lambda: store.session_view(session_id))
    if device and device != view["device"] and astro_id != view["astrologer_id"]:
        raise HTTPException(401, "unauthorized")
    if not device and astro_id != view["astrologer_id"]:
        raise HTTPException(401, "unauthorized")
    return view


@router.post("/api/connect/sessions/{session_id}/accept")
def api_accept(session_id: str, request: Request):
    _gate()
    astro_id = _astro_id(request)
    return _run(lambda: store.accept_session(session_id, astro_id))


@router.post("/api/connect/sessions/{session_id}/heartbeat")
def api_heartbeat(session_id: str, body: HeartbeatIn, request: Request):
    _gate()
    astro_id = _astro_id(request) if body.role == "astrologer" else None
    return _run(lambda: store.heartbeat(session_id, body.role, body.device, astro_id))


@router.post("/api/connect/sessions/{session_id}/media")
def api_media(session_id: str, body: MediaIn, request: Request):
    _gate()
    astro_id = _astro_id(request) if body.role == "astrologer" else None
    return _run(lambda: store.report_media(session_id, body.role, body.device, astro_id, body.sent, body.heard, body.blocked))


@router.post("/api/connect/sessions/{session_id}/end")
def api_end(session_id: str, body: DeviceIn, request: Request):
    _gate()
    astro_id = None
    if request.headers.get("authorization"):
        astro_id = _astro_id(request)
    return _run(lambda: store.end_session(session_id, body.device, astro_id))


@router.post("/api/connect/sessions/{session_id}/messages")
def api_post_message(session_id: str, body: MessageIn, request: Request):
    _gate()
    astro_id = _astro_id(request) if body.sender == "astrologer" else None
    return _run(lambda: store.post_message(session_id, body.sender, body.body, body.device, astro_id))


@router.get("/api/connect/sessions/{session_id}/messages")
def api_messages(session_id: str, request: Request, device: str = "", after: int = 0):
    _gate()
    astro_id = None
    if request and request.headers.get("authorization"):
        astro_id = _astro_id(request)
    locked = chat_locked_after_end(request)
    return {"messages": _run(lambda: store.list_messages(session_id, after, device, astro_id, lock_after_end=locked))}


@router.post("/api/connect/sessions/{session_id}/call-token")
def api_call_token(session_id: str, body: DeviceIn, request: Request):
    _gate()
    astro_id = None
    if request.headers.get("authorization"):
        astro_id = _astro_id(request)
    return _run(lambda: store.issue_call(
        session_id, body.device, astro_id,
        (os.environ.get("LIVEKIT_API_KEY") or "").strip(),
        (os.environ.get("LIVEKIT_API_SECRET") or "").strip(),
        (os.environ.get("LIVEKIT_URL") or "").strip(),
    ))


@router.post("/api/connect/sessions/{session_id}/demo-voice")
def api_demo_voice(session_id: str, body: DeviceIn):
    _gate()
    return _run(lambda: store.issue_demo_voice(
        session_id, body.device,
        (os.environ.get("LIVEKIT_API_KEY") or "").strip(),
        (os.environ.get("LIVEKIT_API_SECRET") or "").strip(),
        (os.environ.get("LIVEKIT_URL") or "").strip(),
    ))


@router.post("/api/connect/livekit/webhook")
async def api_livekit_webhook(request: Request):
    _gate()
    secret = (os.environ.get("LIVEKIT_API_SECRET") or "").strip()
    if not secret:
        raise HTTPException(503, "call_unavailable")
    payload = await request.body()
    try:
        connect_livekit.verify_webhook(request.headers.get("authorization") or "", payload, secret)
    except ValueError as e:
        raise HTTPException(401, "unauthorized") from e
    import json
    event = json.loads(payload)
    kind = event.get("event") or ""
    room = ((event.get("room") or {}).get("name")) or event.get("room") or ""
    if kind in ("participant_left", "room_finished") and room:
        store.end_room(str(room), "provider")
    return {"ok": True}


class DeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str


@router.post("/api/connect/account/delete")
def api_delete_device(body: DeleteIn):
    _gate()
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()

    def refund(payment_id, cents, already):
        if not secret:
            raise connect_stripe.StripeError("stripe_not_configured")
        return connect_stripe.refund_payment(secret, payment_id, cents, f"refund-{payment_id}-{already}-{cents}")

    return _run(lambda: store.delete_device(body.device, refund))


@router.post("/api/connect/astro/delete")
def api_delete_astro(request: Request):
    _gate()
    astro_id = _astro_id(request)
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()

    def cancel(subscription_id):
        if not secret:
            raise connect_stripe.StripeError("stripe_not_configured")
        return connect_stripe.cancel_subscription(secret, subscription_id)

    return _run(lambda: store.delete_astrologer(astro_id, cancel))


@router.post("/api/connect/report")
def api_report(body: ReportIn):
    _gate()
    return _run(lambda: store.report(body.device, body.astrologer_id, body.session_id, body.reason))


@router.post("/api/connect/ratings")
def api_rate(body: RatingIn):
    _gate()
    return _run(lambda: store.rate_session(body.device, body.session_id, body.stars, body.comment))


@router.post("/api/connect/block")
def api_block(body: BlockIn):
    _gate()
    return _run(lambda: store.block(body.device, body.astrologer_id))


@router.post("/api/connect/admin/invites")
def api_admin_invite(body: InviteIn, request: Request):
    _admin(request)
    return _run(lambda: store.create_invite(body.email, body.name, body.send_email))


@router.get("/api/connect/admin/invites")
def api_admin_invites(request: Request):
    _admin(request)
    return {"invites": store.list_invites()}


@router.post("/api/connect/admin/invites/{invite_id}/revoke")
def api_admin_revoke(invite_id: str, request: Request):
    _admin(request)
    return _run(lambda: store.revoke_invite(invite_id))


@router.get("/api/connect/admin/astrologers")
def api_admin_list(request: Request):
    _admin(request)
    return {"astrologers": store.admin_list(), "email_alerts_configured": alerts.smtp_ready()}


@router.get("/api/connect/admin/reports")
def api_admin_reports(request: Request):
    _admin(request)
    return {"reports": store.admin_reports()}


@router.post("/api/connect/admin/reports/{report_id}")
def api_admin_review(report_id: str, body: ReviewIn, request: Request):
    _admin(request)
    return _run(lambda: store.admin_review_report(report_id, body.reviewed))


@router.get("/api/connect/admin/sessions")
def api_admin_sessions(request: Request):
    _admin(request)
    return {"sessions": store.admin_sessions()}


@router.post("/api/connect/admin/sessions/{session_id}/refund")
def api_admin_refund(session_id: str, request: Request):
    _admin(request)
    return _run(lambda: store.admin_refund_session(session_id))


@router.get("/api/connect/admin/ratings")
def api_admin_ratings(request: Request):
    _admin(request)
    return store.admin_ratings()


@router.post("/api/connect/admin/astrologers/{astrologer_id}")
def api_admin_decide(astrologer_id: str, body: DecideIn, request: Request):
    _admin(request)
    return _run(lambda: store.admin_decide(astrologer_id, body.action))


@router.post("/api/connect/admin/astrologers/{astrologer_id}/reset-password")
def api_admin_reset(astrologer_id: str, request: Request):
    _admin(request)
    return _run(lambda: store.reset_astro_password(astrologer_id))


_PAYOUT_NOW_ERRORS = {
    "nothing_to_pay": "Unpaid earnings are under $1.00, so there is nothing to pay now.",
    "payout_method_missing": "This astrologer has not set up PayPal or Stripe payouts.",
    "payout_in_progress": "Another Pay now for this astrologer is still being sent.",
    "demo_no_payout": "The review demo has no payouts.",
}


def _payout_now_error(code: str, status: int, message: str) -> HTTPException:
    return HTTPException(status, {"error": code, "message": message})


def _payout_now_result(claim: dict, external_id: str, status: str) -> dict:
    return {
        "id": claim["payout_id"],
        "amount_cents": int(claim.get("amount_cents") or 0),
        "amount_label": store.money.money_label(int(claim.get("amount_cents") or 0)),
        "method": claim.get("method") or "",
        "external_id": external_id or "",
        "count": int(claim.get("count") or 0),
        "status": status,
    }


def _paypal_payout_now(claim: dict) -> dict:
    """Send an admin Pay-now PayPal batch using the weekly sending → pending/paid lifecycle."""
    payout_id = claim["payout_id"]
    if not connect_paypal.configured():
        store.release_payout_now(payout_id)
        raise _payout_now_error("payouts_not_configured", 503, "PayPal payouts are not configured on the server.")
    try:
        paid = connect_paypal.send_payout(claim["paypal_email"], claim["amount_cents"], payout_id)
        batch_id = paid.get("batch_id") or ""
        batch_status = paid.get("status") or ""
        item_status = paid.get("item_status") or ""
    except connect_paypal.PayPalError as err:
        if err.duplicate:
            batch_id = err.batch_id or ""
            if not batch_id:
                raise _payout_now_error(
                    "payout_failed", 502,
                    "PayPal reported a duplicate sender_batch_id and no batch id was available to reconcile.") from err
            store.record_weekly_submit(payout_id, batch_id, "paypal", "PENDING", "")
            return _reconcile_paypal_payout_now(claim, batch_id)
        if _paypal_keep_claim(err):
            raise _payout_now_error(
                "payout_failed", 502,
                "PayPal did not confirm the payout (" + (err.paypal_name or err.code) + "). The claim was kept for retry.") from err
        store.release_payout_now(payout_id)
        raise _payout_now_error(
            "payout_failed", 502,
            "PayPal did not accept the payout (" + err.code + "). Nothing was marked paid.") from err
    if not batch_id:
        store.release_payout_now(payout_id)
        raise _payout_now_error("payout_failed", 502, "The payout provider returned no payout id. Nothing was marked paid.")
    store.record_weekly_submit(payout_id, batch_id, "paypal", batch_status, item_status)
    kind = store.classify_paypal_status(batch_status, item_status)
    if kind == "paid" and (item_status or "").upper() in ("", "SUCCESS"):
        done = store.complete_weekly_payout(payout_id, batch_id, "paypal", batch_status, item_status or "SUCCESS")
        return {
            "id": done["id"], "amount_cents": done["amount_cents"],
            "amount_label": store.money.money_label(done["amount_cents"]),
            "method": "paypal", "external_id": batch_id, "count": int(done.get("count") or claim.get("count") or 0),
            "status": "paid",
        }
    if kind == "failed":
        store.fail_weekly_payout(payout_id, "paypal_" + (item_status or batch_status or "failed").lower(),
                                 batch_status, item_status)
        raise _payout_now_error("payout_failed", 502, "PayPal payout item failed or was returned. Earnings were released.")
    applied = store.apply_paypal_payout_status(payout_id, batch_id, batch_status, item_status)
    return _payout_now_result(claim, batch_id, applied.get("status") or kind or "pending")


def _reconcile_paypal_payout_now(claim: dict, batch_id: str) -> dict:
    payout_id = claim["payout_id"]
    try:
        info = connect_paypal.get_payout(batch_id)
    except connect_paypal.PayPalError:
        applied = store.apply_paypal_payout_status(payout_id, batch_id, "PENDING", "")
        return _payout_now_result(claim, batch_id, applied.get("status") or "pending")
    applied = store.apply_paypal_payout_status(
        payout_id, info.get("batch_id") or batch_id,
        info.get("status") or "", info.get("item_status") or "")
    status = applied.get("status") or ""
    if status == "failed":
        raise _payout_now_error(
            "payout_failed", 502,
            "PayPal payout item failed or was returned. Earnings were released.")
    return {
        "id": payout_id,
        "amount_cents": int(claim.get("amount_cents") or 0),
        "amount_label": store.money.money_label(int(claim.get("amount_cents") or 0)),
        "method": "paypal",
        "external_id": info.get("batch_id") or batch_id,
        "count": int(claim.get("count") or 0),
        "status": status or "pending",
    }


@router.post("/api/connect/admin/astrologers/{astrologer_id}/payout-now")
def api_admin_payout_now(astrologer_id: str, request: Request):
    """Admin 'Pay now': pay all unpaid earnings of one astrologer immediately, skipping the 7-day hold."""
    _admin(request)
    try:
        claim = store.reserve_payout_now(astrologer_id)
    except store.ConnectError as e:
        raise _payout_now_error(e.code, e.status, _PAYOUT_NOW_ERRORS.get(e.code, e.message or e.code)) from e
    payout_id = claim["payout_id"]
    method = claim["method"]
    if method == "paypal":
        return _paypal_payout_now(claim)
    external = ""
    try:
        stripe_key = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
        if not stripe_key:
            raise _payout_now_error("payouts_not_configured", 503, "Stripe payouts are not configured on the server.")
        if not _payouts_ready(stripe_key, claim["stripe_account"]):
            raise _payout_now_error("payouts_not_ready", 400, "This astrologer's Stripe account is not ready for payouts.")
        try:
            transfer = connect_stripe.create_transfer(stripe_key, claim["amount_cents"], claim["stripe_account"], payout_id)
            external = transfer.get("id") or ""
        except connect_stripe.StripeError as err:
            raise _payout_now_error("payout_failed", 502, "Stripe did not accept the transfer. Nothing was marked paid.") from err
        if not external:
            raise _payout_now_error("payout_failed", 502, "The payout provider returned no payout id. Nothing was marked paid.")
    except HTTPException:
        store.release_payout_now(payout_id)
        raise
    except Exception:
        store.release_payout_now(payout_id)
        raise
    done = store.complete_payout_now(payout_id, external, method)
    done["status"] = "paid"
    return done


class ManualPayoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_id: str = Field(min_length=1, max_length=120)
    method: str = Field(default="paypal_manual", max_length=40)
    note: str = Field(default="", max_length=500)
    expected_cents: int | None = Field(default=None, ge=0)


_MANUAL_PAYOUT_ERRORS = {
    "nothing_to_pay": "This astrologer has no unpaid earnings.",
    "payout_in_progress": "A payout for this astrologer is in progress. Please refresh and try again.",
    "demo_no_payout": "The review demo has no payouts.",
    "not_found": "Astrologer not found.",
}


@router.post("/api/connect/admin/astrologers/{astrologer_id}/record-manual-payout")
def api_admin_record_manual_payout(astrologer_id: str, body: ManualPayoutIn, request: Request):
    """Admin: record a payout already sent outside Drishti (e.g. manual PayPal) and mark those earnings paid.

    Moves no money. Idempotent on external_id. expected_cents (optional) must match the unpaid balance.
    """
    _admin(request)
    try:
        return store.record_manual_payout(astrologer_id, body.external_id, body.method, body.note, body.expected_cents)
    except store.ConnectError as e:
        detail = {"error": e.code, "message": _MANUAL_PAYOUT_ERRORS.get(e.code, e.message or e.code), **e.extra}
        raise HTTPException(e.status, detail) from e


def _plan_return_urls(public: str, return_to: str) -> tuple[str, str]:
    """(success, cancel) for Checkout, and cancel for the billing portal. /join returns to /join."""
    if return_to == "join":
        return public + "/join?checkout=done", public + "/join"
    return public + "/#astro", public + "/#astro"


@router.post("/api/connect/astro/trial")
def api_trial(request: Request):
    _gate()
    _refuse_native_plan(request)
    astro_id = _astro_id(request)
    return _run(lambda: store.grant_trial(astro_id))


@router.post("/api/connect/astro/plan")
def api_plan(body: PlanIn, request: Request, return_to: Literal["app", "join"] = "app"):
    _gate()
    _refuse_native_plan(request)
    astro_id = _astro_id(request)
    _run(lambda: store.protect_demo(astro_id))
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    price_key = "STRIPE_PRICE_PROVIDER_MONTHLY" if body.interval == "month" else "STRIPE_PRICE_PROVIDER_YEARLY"
    price = (os.environ.get(price_key) or "").strip()
    public = (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")
    if not secret or not price or not public:
        raise HTTPException(503, "stripe_not_configured")
    info = _run(lambda: store.astrologer_private(astro_id))
    customer = info["stripe_customer"]
    if not customer:
        try:
            created = connect_stripe.create_customer(secret, info["email"], astro_id)
        except connect_stripe.StripeError as e:
            raise _stripe_error(e) from e
        customer = str((created or {}).get("id") or "")
        if not customer:
            raise HTTPException(502, "stripe_rejected")
        store.set_stripe_customer(astro_id, customer)
    trial = 0 if info["trial_used"] else __import__("connect_money").trial_days()
    try:
        success, cancel = _plan_return_urls(public, return_to)
        session = connect_stripe.create_checkout(secret, price, customer, success, cancel, astro_id, trial)
    except connect_stripe.StripeError as e:
        raise _stripe_error(e) from e
    return {"url": session.get("url") or ""}


@router.post("/api/connect/astro/portal")
def api_portal(request: Request, return_to: Literal["app", "join"] = "app"):
    _gate()
    _refuse_native_plan(request)
    astro_id = _astro_id(request)
    _run(lambda: store.protect_demo(astro_id))
    secret = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    public = (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")
    info = _run(lambda: store.astrologer_private(astro_id))
    if not info["stripe_customer"]:
        raise HTTPException(409, "no_billing_account")
    if not secret or not public:
        raise HTTPException(503, "stripe_not_configured")
    try:
        session = connect_stripe.create_portal(secret, info["stripe_customer"], _plan_return_urls(public, return_to)[1])
    except connect_stripe.StripeError as e:
        raise _stripe_error(e) from e
    return {"url": session.get("url") or ""}


def _paypal_keep_claim(err: connect_paypal.PayPalError) -> bool:
    """Keep the claim when PayPal may already have accepted the batch."""
    if err.duplicate:
        return True
    if err.code == "paypal_unavailable":
        return True
    return int(err.status_code or 0) >= 500


def _payout_error(claim: dict, code: str, message: str, status_code: int = 0, paypal_name: str = "") -> dict:
    return {
        "astrologer_id": claim.get("astrologer_id") or "",
        "payout_id": claim.get("payout_id") or "",
        "provider": claim.get("method") or "",
        "error": code,
        "message": message,
        "status_code": int(status_code or 0),
        "paypal_name": paypal_name or "",
        "amount_cents": int(claim.get("amount_cents") or 0),
    }


def _alert_payout_failures(errors: list[dict]) -> None:
    if not errors:
        return
    lines = ["Weekly payout cron reported failures.", ""]
    for item in errors:
        log.warning(
            "weekly payout failed astrologer=%s payout=%s provider=%s error=%s status=%s paypal=%s",
            item.get("astrologer_id"), item.get("payout_id"), item.get("provider"),
            item.get("error"), item.get("status_code"), item.get("paypal_name"))
        lines.append(
            (item.get("astrologer_id") or "(unknown)") + " " + (item.get("payout_id") or "")
            + " " + (item.get("error") or "") + " " + (item.get("message") or "")
        )
    alerts.send("Drishti weekly payout failed", "\n".join(lines) + "\n")


def _reconcile_paypal_claim(claim: dict, sent: list, errors: list) -> None:
    batch_id = (claim.get("paypal_batch") or "").strip()
    if not batch_id:
        return
    try:
        info = connect_paypal.get_payout(batch_id)
    except connect_paypal.PayPalError as err:
        errors.append(_payout_error(
            claim, err.code, "PayPal payout status could not be checked.",
            err.status_code, err.paypal_name))
        return
    applied = store.apply_paypal_payout_status(
        claim["payout_id"], info.get("batch_id") or batch_id,
        info.get("status") or "", info.get("item_status") or "")
    status = applied.get("status") or ""
    if status == "paid":
        sent.append(applied)
        return
    if status == "failed":
        errors.append(_payout_error(
            claim, "paypal_item_failed",
            "PayPal payout item failed or was returned (" + (info.get("item_status") or info.get("status") or "failed") + "). Earnings were released."))
        return
    if status == "unclaimed":
        errors.append(_payout_error(
            claim, "paypal_unclaimed",
            "PayPal payout is unclaimed and is not treated as permanently paid."))
        sent.append(applied)
        return
    sent.append(applied)


def _send_paypal_claim(claim: dict, sent: list, errors: list) -> None:
    payout_id = claim["payout_id"]
    try:
        paid = connect_paypal.send_payout(claim["paypal_email"], claim["amount_cents"], payout_id)
        batch_id = paid.get("batch_id") or ""
        batch_status = paid.get("status") or ""
        item_status = paid.get("item_status") or ""
    except connect_paypal.PayPalError as err:
        if err.duplicate:
            batch_id = err.batch_id or claim.get("paypal_batch") or ""
            if not batch_id:
                errors.append(_payout_error(
                    claim, "paypal_duplicate",
                    "PayPal reported a duplicate sender_batch_id and no batch id was available to reconcile.",
                    err.status_code, err.paypal_name))
                return
            store.record_weekly_submit(payout_id, batch_id, "paypal", "PENDING", "")
            claim = dict(claim)
            claim["paypal_batch"] = batch_id
            _reconcile_paypal_claim(claim, sent, errors)
            return
        if _paypal_keep_claim(err):
            errors.append(_payout_error(
                claim, err.code,
                "PayPal did not confirm the payout (" + (err.paypal_name or err.code) + "). The claim was kept for retry.",
                err.status_code, err.paypal_name))
            return
        store.fail_weekly_payout(payout_id, err.code, err.paypal_name, "")
        errors.append(_payout_error(
            claim, err.code,
            "PayPal did not accept the payout (" + (err.paypal_name or err.code) + "). Earnings were released.",
            err.status_code, err.paypal_name))
        return
    if not batch_id:
        store.fail_weekly_payout(payout_id, "paypal_rejected")
        errors.append(_payout_error(claim, "paypal_rejected", "PayPal returned no payout batch id. Earnings were released."))
        return
    store.record_weekly_submit(payout_id, batch_id, "paypal", batch_status, item_status)
    claim = dict(claim)
    claim["paypal_batch"] = batch_id
    kind = store.classify_paypal_status(batch_status, item_status)
    if kind == "paid" and (item_status or "").upper() == "SUCCESS":
        sent.append(store.complete_weekly_payout(payout_id, batch_id, "paypal", batch_status, item_status))
        return
    _reconcile_paypal_claim(claim, sent, errors)


def _send_stripe_claim(claim: dict, stripe_key: str, sent: list, errors: list) -> None:
    payout_id = claim["payout_id"]
    try:
        transfer = connect_stripe.create_transfer(
            stripe_key, claim["amount_cents"], claim["stripe_account"], payout_id)
        external = transfer.get("id") or ""
    except connect_stripe.StripeError as err:
        store.fail_weekly_payout(payout_id, getattr(err, "code", "") or "stripe_rejected")
        errors.append(_payout_error(
            claim, getattr(err, "code", "") or "stripe_rejected",
            "Stripe did not accept the transfer. Earnings were released."))
        return
    if not external:
        store.fail_weekly_payout(payout_id, "stripe_rejected")
        errors.append(_payout_error(claim, "stripe_rejected", "Stripe returned no transfer id. Earnings were released."))
        return
    sent.append(store.complete_weekly_payout(payout_id, external, "stripe"))


@router.get("/api/cron/connect-payouts")
def api_cron(request: Request):
    secret = (os.environ.get("CRON_SECRET") or "").strip()
    header = request.headers.get("authorization") or ""
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not _secret_match(bearer, secret):
        raise HTTPException(401, "unauthorized")
    if not store_ready():
        return {"ok": True, "skipped": "disabled"}
    stripe_key = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    paypal_on = connect_paypal.configured()
    if not stripe_key and not paypal_on:
        return {"ok": True, "skipped": "payouts_not_configured"}
    sent = []
    errors = []
    seen = set()
    failed_astrologers = set()
    for claim in store.list_open_weekly_payouts():
        seen.add(claim["payout_id"])
        before_errors = len(errors)
        if claim.get("method") == "paypal" or claim.get("paypal_batch"):
            if not paypal_on:
                continue
            if claim.get("paypal_batch"):
                _reconcile_paypal_claim(claim, sent, errors)
            else:
                _send_paypal_claim(claim, sent, errors)
        else:
            if not stripe_key or not claim.get("stripe_account"):
                continue
            if claim.get("stripe_transfer"):
                sent.append(store.complete_weekly_payout(claim["payout_id"], claim["stripe_transfer"], "stripe"))
                continue
            if not _payouts_ready(stripe_key, claim["stripe_account"]):
                continue
            _send_stripe_claim(claim, stripe_key, sent, errors)
        # FAILED/DENIED/RETURNED/BLOCKED reconciliation releases earnings. Skip a new payout
        # for that astrologer in this same cron run so the next cycle or an admin can retry.
        if any(item.get("error") == "paypal_item_failed" for item in errors[before_errors:]):
            failed_astrologers.add(claim.get("astrologer_id") or "")
    for row in store.payout_candidates():
        if row.get("astrologer_id") in failed_astrologers:
            continue
        if row.get("method") == "paypal":
            if not paypal_on:
                continue
        else:
            if not stripe_key or not row.get("stripe_account"):
                continue
            if not _payouts_ready(stripe_key, row["stripe_account"]):
                continue
        try:
            claim = store.claim_weekly_payout(row["astrologer_id"])
        except store.ConnectError:
            continue
        if not claim or claim["payout_id"] in seen:
            continue
        seen.add(claim["payout_id"])
        if claim.get("method") == "paypal":
            _send_paypal_claim(claim, sent, errors)
        else:
            _send_stripe_claim(claim, stripe_key, sent, errors)
    if errors:
        _alert_payout_failures(errors)
        return JSONResponse({"ok": False, "payouts": sent, "errors": errors}, status_code=502)
    return {"ok": True, "payouts": sent}
