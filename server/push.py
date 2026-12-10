"""Push notifications to the Drishti apps. Does nothing until its env vars are set.

Android: Firebase Cloud Messaging HTTP v1.
    FCM_SERVICE_ACCOUNT_JSON  the Firebase service-account JSON (raw, or base64 of it)
    FCM_PROJECT_ID            optional; defaults to project_id inside that JSON
iOS: APNs with a token-based (.p8) key.
    APNS_KEY_ID, APNS_TEAM_ID, APNS_PRIVATE_KEY (contents of the .p8 file)
    APNS_TOPIC                optional; defaults to the bundle id com.ikshana.drishti
    APNS_SANDBOX=1            only for Xcode debug builds; TestFlight and the App Store use production

A send never raises. Errors are logged by type only, never with a key or a token.
notify_online() returns after at most WAIT_LIMIT seconds, so going online is never held up.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
from typing import Callable, Iterable

log = logging.getLogger("drishti.push")

SEND_TIMEOUT = 5.0  # seconds for each HTTP call
WAIT_LIMIT = 2.5    # seconds a go-online request waits for the sends at most
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
DEFAULT_TOPIC = "com.ikshana.drishti"

_fcm_cache: dict = {}
_apns_cache: dict = {}
_lock = threading.Lock()


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _service_account() -> dict | None:
    raw = _env("FCM_SERVICE_ACCOUNT_JSON")
    if not raw:
        return None
    if _fcm_cache.get("raw") == raw:
        return _fcm_cache.get("info")
    info = None
    for text in (raw, None):
        try:
            if text is None:
                text = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
            data = json.loads(text)
            if isinstance(data, dict) and data.get("private_key") and data.get("client_email"):
                info = data
                break
        except Exception:  # noqa: BLE001 - try the other encoding
            continue
    _fcm_cache.clear()
    _fcm_cache.update({"raw": raw, "info": info})
    return info


def _apns_key() -> str:
    key = os.environ.get("APNS_PRIVATE_KEY") or ""
    if "\n" not in key and "\\n" in key:
        key = key.replace("\\n", "\n")
    return key.strip()


def fcm_configured() -> bool:
    return _service_account() is not None


def apns_configured() -> bool:
    return bool(_env("APNS_KEY_ID") and _env("APNS_TEAM_ID") and _apns_key())


def ready_platforms() -> tuple[str, ...]:
    out = []
    if fcm_configured():
        out.append("android")
    if apns_configured():
        out.append("ios")
    return tuple(out)


def configured() -> bool:
    return bool(ready_platforms())


def online_message(name: str, lang: str) -> tuple[str, str]:
    name = " ".join(str(name or "").split())[:60] or "Your astrologer"
    if lang == "hi":
        return name + " अभी ऑनलाइन हैं", "चैट या कॉल के लिए टैप करें।"
    return name + " is online now", "Tap to chat or call."


# ------------------------------------------------------------------ FCM ----
def _fcm_access_token(info: dict) -> str:
    import httpx
    import jwt

    with _lock:
        cached = _fcm_cache.get("token")
        if cached and cached[1] > time.time() + 60:
            return cached[0]
    issued = int(time.time())
    token_uri = info.get("token_uri") or "https://oauth2.googleapis.com/token"
    assertion = jwt.encode(
        {"iss": info["client_email"], "scope": FCM_SCOPE, "aud": token_uri, "iat": issued, "exp": issued + 3600},
        info["private_key"], algorithm="RS256")
    res = httpx.post(token_uri, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                      "assertion": assertion}, timeout=SEND_TIMEOUT)
    res.raise_for_status()
    body = res.json()
    access = body["access_token"]
    with _lock:
        _fcm_cache["token"] = (access, issued + int(body.get("expires_in") or 3600))
    return access


def send_fcm(token: str, title: str, body: str, data: dict) -> str:
    """'ok', 'gone' (token no longer valid) or 'error'."""
    import httpx

    info = _service_account()
    if not info:
        return "error"
    project = _env("FCM_PROJECT_ID") or info.get("project_id") or ""
    # Data-only, so the app builds the notification and decides what a tap opens.
    payload = {"message": {
        "token": token,
        "data": {**{k: str(v) for k, v in data.items()}, "title": title, "body": body},
        "android": {"priority": "high", "ttl": "3600s"},
    }}
    res = httpx.post(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
                     headers={"Authorization": "Bearer " + _fcm_access_token(info)},
                     json=payload, timeout=SEND_TIMEOUT)
    if res.status_code == 200:
        return "ok"
    if res.status_code == 404 or "UNREGISTERED" in res.text:
        return "gone"
    log.warning("fcm send failed: %s", res.status_code)
    return "error"


# ----------------------------------------------------------------- APNs ----
def _apns_jwt() -> str:
    import jwt

    with _lock:
        cached = _apns_cache.get("jwt")
        if cached and cached[1] > time.time():
            return cached[0]
    issued = int(time.time())
    value = jwt.encode({"iss": _env("APNS_TEAM_ID"), "iat": issued}, _apns_key(), algorithm="ES256",
                       headers={"kid": _env("APNS_KEY_ID")})
    with _lock:
        _apns_cache["jwt"] = (value, issued + 40 * 60)  # Apple wants a new one at least hourly
    return value


def send_apns(token: str, title: str, body: str, data: dict) -> str:
    import httpx

    host = "api.sandbox.push.apple.com" if _env("APNS_SANDBOX") in ("1", "true", "yes") else "api.push.apple.com"
    payload = {"aps": {"alert": {"title": title, "body": body}, "sound": "default"}, **data}
    headers = {
        "authorization": "bearer " + _apns_jwt(),
        "apns-topic": _env("APNS_TOPIC") or DEFAULT_TOPIC,
        "apns-push-type": "alert",
        "apns-priority": "10",
        "apns-expiration": str(int(time.time()) + 3600),
    }
    with httpx.Client(http2=True, timeout=SEND_TIMEOUT) as client:
        res = client.post(f"https://{host}/3/device/{token}", headers=headers, json=payload)
    if res.status_code == 200:
        return "ok"
    reason = ""
    try:
        reason = res.json().get("reason", "")
    except Exception:  # noqa: BLE001
        pass
    if res.status_code == 410 or reason in ("BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"):
        return "gone"
    log.warning("apns send failed: %s %s", res.status_code, reason)
    return "error"


SENDERS: dict[str, Callable[[str, str, str, dict], str]] = {"android": send_fcm, "ios": send_apns}


def _send_one(target: dict, astrologer_id: str, name: str, on_gone) -> str:
    sender = SENDERS.get(target.get("platform") or "")
    if not sender:
        return "error"
    title, body = online_message(name, target.get("lang") or "en")
    data = {"type": "astrologer_online", "astrologer_id": astrologer_id}
    try:
        result = sender(target["token"], title, body, data)
    except Exception as err:  # noqa: BLE001 - a push must never break going online
        log.warning("push send failed: %s", type(err).__name__)
        return "error"
    if result == "gone" and on_gone:
        try:
            on_gone(target["token"])
        except Exception as err:  # noqa: BLE001
            log.warning("could not drop a stale push token: %s", type(err).__name__)
    return result


def notify_online(astrologer_id: str, name: str, targets: Iterable[dict], on_gone=None,
                  wait: float | None = None) -> threading.Thread | None:
    """Send "<name> is online now" to each target in a background thread.

    Waits at most WAIT_LIMIT seconds, then returns whether or not the sends finished.
    """
    targets = [t for t in targets if t.get("platform") in ready_platforms() and t.get("token")]
    if not targets:
        return None

    def work() -> None:
        for target in targets:
            _send_one(target, astrologer_id, name, on_gone)

    worker = threading.Thread(target=work, daemon=True, name="drishti-push")
    worker.start()
    worker.join(WAIT_LIMIT if wait is None else wait)
    return worker
