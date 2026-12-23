"""PayPal payouts. Client credentials stay in the environment and are never logged."""
from __future__ import annotations

import os

import httpx


class PayPalError(Exception):
    def __init__(self, code: str, duplicate: bool = False, status_code: int = 0,
                 paypal_name: str = "", batch_id: str = ""):
        super().__init__(code)
        self.code = code
        self.duplicate = duplicate
        self.status_code = int(status_code or 0)
        self.paypal_name = paypal_name or ""
        self.batch_id = batch_id or ""


def _env() -> str:
    return (os.environ.get("PAYPAL_ENV") or "").strip().lower()


def base_url() -> str:
    if _env() == "live":
        return "https://api-m.paypal.com"
    if _env() == "sandbox":
        return "https://api-m.sandbox.paypal.com"
    return ""


def configured() -> bool:
    client = (os.environ.get("PAYPAL_CLIENT_ID") or "").strip()
    secret = (os.environ.get("PAYPAL_CLIENT_SECRET") or "").strip()
    return bool(base_url() and client and secret)


def _token() -> str:
    client = (os.environ.get("PAYPAL_CLIENT_ID") or "").strip()
    secret = (os.environ.get("PAYPAL_CLIENT_SECRET") or "").strip()
    try:
        res = httpx.post(
            base_url() + "/v1/oauth2/token",
            data={"grant_type": "client_credentials"},
            auth=(client, secret),
            headers={"Accept": "application/json"},
            timeout=20,
        )
    except httpx.HTTPError as e:
        raise PayPalError("paypal_unavailable") from e
    if res.status_code >= 400:
        name = ""
        try:
            body = res.json() or {}
            if isinstance(body, dict):
                name = str(body.get("name") or body.get("error") or "")
        except ValueError:
            name = ""
        raise PayPalError("paypal_rejected", status_code=res.status_code, paypal_name=name)
    token = (res.json() or {}).get("access_token") or ""
    if not token:
        raise PayPalError("paypal_rejected")
    return token


def _duplicate_issue(value: str) -> bool:
    text = (value or "").lower()
    return "already exists" in text or "duplicate_batch_id" in text


def _duplicate_field(value: str) -> bool:
    return (value or "").lower().endswith("sender_batch_id")


def _duplicate_entry(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    issue = str(item.get("issue") or item.get("name") or item.get("message") or "")
    field = str(item.get("field") or "")
    return _duplicate_issue(issue) or _duplicate_field(field)


def _duplicate(body: dict) -> bool:
    if not isinstance(body, dict):
        return False
    if _duplicate_issue(str(body.get("name") or "")) or _duplicate_issue(str(body.get("message") or "")):
        return True
    if _duplicate_field(str(body.get("field") or "")):
        return True
    details = body.get("details")
    if not isinstance(details, list):
        return False
    return any(_duplicate_entry(item) for item in details)


def _batch_from_links(body: dict) -> str:
    links = body.get("links") if isinstance(body, dict) else None
    if not isinstance(links, list):
        return ""
    for item in links:
        if not isinstance(item, dict):
            continue
        href = str(item.get("href") or "")
        marker = "/v1/payments/payouts/"
        if marker in href:
            return href.rsplit("/", 1)[-1].split("?", 1)[0]
    header = body.get("batch_header") if isinstance(body, dict) else None
    if isinstance(header, dict):
        return str(header.get("payout_batch_id") or "")
    return ""


def _paypal_name(body: dict) -> str:
    if not isinstance(body, dict):
        return ""
    return str(body.get("name") or body.get("error") or "")


def _item_status(body: dict) -> str:
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        return ""
    first = items[0] if isinstance(items[0], dict) else {}
    return str(first.get("transaction_status") or "")


def send_payout(email: str, amount_cents: int, sender_batch_id: str) -> dict:
    if not configured():
        raise PayPalError("paypal_not_configured")
    cents = int(amount_cents)
    value = f"{cents // 100}.{cents % 100:02d}"
    payload = {
        "sender_batch_header": {
            "sender_batch_id": sender_batch_id,
            "email_subject": "Drishti weekly earnings",
            "email_message": "Drishti weekly earnings",
        },
        "items": [{
            "recipient_type": "EMAIL",
            "amount": {"value": value, "currency": "USD"},
            "receiver": email,
            "note": "Drishti weekly earnings",
            "sender_item_id": sender_batch_id,
        }],
    }
    try:
        res = httpx.post(
            base_url() + "/v1/payments/payouts",
            json=payload,
            headers={"Authorization": "Bearer " + _token(), "Content-Type": "application/json"},
            timeout=20,
        )
    except httpx.HTTPError as e:
        raise PayPalError("paypal_unavailable") from e
    body = {}
    try:
        body = res.json() or {}
    except ValueError:
        body = {}
    if res.status_code >= 400:
        duplicate = _duplicate(body)
        raise PayPalError(
            "paypal_duplicate" if duplicate else "paypal_rejected",
            duplicate=duplicate,
            status_code=res.status_code,
            paypal_name=_paypal_name(body),
            batch_id=_batch_from_links(body) if duplicate else "",
        )
    header = body.get("batch_header") if isinstance(body, dict) else None
    batch_id = ""
    status = ""
    if isinstance(header, dict):
        batch_id = str(header.get("payout_batch_id") or "")
        status = str(header.get("batch_status") or "")
    if not batch_id:
        raise PayPalError("paypal_rejected", status_code=res.status_code, paypal_name=_paypal_name(body))
    return {"batch_id": batch_id, "status": status, "item_status": _item_status(body)}


def get_payout(batch_id: str) -> dict:
    """Fetch a PayPal payout batch and the first item's transaction status."""
    if not configured():
        raise PayPalError("paypal_not_configured")
    batch_id = (batch_id or "").strip()
    if not batch_id:
        raise PayPalError("paypal_rejected")
    try:
        res = httpx.get(
            base_url() + "/v1/payments/payouts/" + batch_id,
            headers={"Authorization": "Bearer " + _token(), "Content-Type": "application/json"},
            timeout=20,
        )
    except httpx.HTTPError as e:
        raise PayPalError("paypal_unavailable") from e
    body = {}
    try:
        body = res.json() or {}
    except ValueError:
        body = {}
    if res.status_code >= 400:
        raise PayPalError(
            "paypal_rejected",
            status_code=res.status_code,
            paypal_name=_paypal_name(body),
            batch_id=batch_id,
        )
    header = body.get("batch_header") if isinstance(body, dict) else None
    status = ""
    found = batch_id
    if isinstance(header, dict):
        found = str(header.get("payout_batch_id") or batch_id)
        status = str(header.get("batch_status") or "")
    return {"batch_id": found, "status": status, "item_status": _item_status(body)}
