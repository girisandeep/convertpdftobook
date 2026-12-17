"""Signup, Stripe Checkout, and Stripe webhook handlers for credit purchases."""
from __future__ import annotations

import base64
import functools
import json
from decimal import Decimal
import logging
import os
import time
import uuid

import boto3
import stripe
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
ddb_client = boto3.client("dynamodb")  # low-level client: takes {"S": ...} typed values as-is
USERS_TABLE = os.environ.get("USERS_TABLE", "pdf2epub-users")
JOBS_TABLE = os.environ.get("JOBS_TABLE", "pdf2epub-jobs")
SSM_PREFIX = os.environ.get("SSM_PREFIX", "/pdf2epub").rstrip("/")
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
FREE_CREDITS = int(os.environ.get("FREE_CREDITS", "50"))

# Single source of truth for packs. Amounts are in cents (USD).
CREDIT_PACKS = {
    "100": {"credits": 100, "price": 200, "name": "ConvertPDFtoBook - 100 page credits"},
    "500": {"credits": 500, "price": 800, "name": "ConvertPDFtoBook - 500 page credits"},
    "2000": {"credits": 2000, "price": 2500, "name": "ConvertPDFtoBook - 2000 page credits"},
}


@functools.lru_cache(maxsize=None)
def _secret(name: str) -> str:
    """Read a SecureString from SSM once per container (e.g. stripe_secret_key)."""
    resp = boto3.client("ssm").get_parameter(Name=f"{SSM_PREFIX}/{name}", WithDecryption=True)
    return resp["Parameter"]["Value"]


def _json_default(o):
    """DynamoDB returns numbers as Decimal; make them JSON numbers."""
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type,X-Api-Key",
        },
        "body": json.dumps(body, default=_json_default),
    }


def _raw_body(event: dict) -> str:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    return body


def _api_key(event: dict) -> str | None:
    headers = event.get("headers") or {}
    return headers.get("x-api-key") or headers.get("X-Api-Key")


# ---------------------------------------------------------------------------
# POST /stripe/webhook
# ---------------------------------------------------------------------------

def handle_webhook(event, context):
    """Verify the Stripe signature and credit the account for paid sessions."""
    payload = _raw_body(event)
    sig = (event.get("headers") or {}).get("stripe-signature", "")

    try:
        stripe.WebhookSignature.verify_header(payload, sig, _secret("stripe_webhook_secret"))
        evt = json.loads(payload)
    except Exception as e:  # bad signature, stale timestamp, malformed JSON
        logger.warning("Webhook verification failed: %s", e)
        return _response(400, {"error": "Invalid signature"})

    etype = evt.get("type")
    session = evt.get("data", {}).get("object", {})

    if etype in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        if session.get("payment_status") == "paid":
            _fulfill_order(session)
        else:
            logger.info("Session %s not paid yet (%s)", session.get("id"), session.get("payment_status"))

    return _response(200, {"received": True})


def _fulfill_order(session: dict) -> None:
    """Add credits exactly once per Checkout session."""
    session_id = session["id"]
    metadata = session.get("metadata") or {}
    api_key = metadata.get("api_key")
    pack = CREDIT_PACKS.get(metadata.get("pack", ""))

    if not api_key or not pack:
        logger.error("Session %s missing api_key/pack metadata: %s", session_id, metadata)
        return
    if session.get("amount_total") != pack["price"] or (session.get("currency") or "").lower() != "usd":
        logger.error("Session %s amount mismatch: %s %s", session_id,
                     session.get("amount_total"), session.get("currency"))
        return

    try:
        # Atomic: record the session as processed AND add credits, or do neither.
        ddb_client.transact_write_items(TransactItems=[
            {"Put": {
                "TableName": JOBS_TABLE,
                "Item": {
                    "job_id": {"S": f"stripe#{session_id}"},
                    "api_key": {"S": api_key},
                    "credits": {"N": str(pack["credits"])},
                    "created_at": {"N": str(int(time.time()))},
                },
                "ConditionExpression": "attribute_not_exists(job_id)",
            }},
            {"Update": {
                "TableName": USERS_TABLE,
                "Key": {"api_key": {"S": api_key}},
                "UpdateExpression": "ADD credits :c",
                "ConditionExpression": "attribute_exists(api_key)",
                "ExpressionAttributeValues": {":c": {"N": str(pack["credits"])}},
            }},
        ])
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            reasons = [r.get("Code") for r in e.response.get("CancellationReasons", [])] + [None, None]
            if reasons[0] == "ConditionalCheckFailed":
                logger.info("Session %s already fulfilled; ignoring retry", session_id)
                return
            if reasons[1] == "ConditionalCheckFailed":
                logger.error("Session %s paid but api_key %s... does not exist", session_id, api_key[:8])
                return
        raise  # transient error -> 500 -> Stripe retries later

    logger.info("Added %d credits to %s... (session %s)", pack["credits"], api_key[:8], session_id)


# ---------------------------------------------------------------------------
# POST /buy  {"pack": "100" | "500" | "2000"}
# ---------------------------------------------------------------------------

def create_checkout(event, context):
    """Create a Stripe Checkout session for buying credits."""
    api_key = _api_key(event)
    if not api_key:
        return _response(401, {"error": "Missing X-Api-Key header"})
    user = dynamodb.Table(USERS_TABLE).get_item(Key={"api_key": api_key}).get("Item")
    if not user:
        return _response(401, {"error": "Invalid API key"})

    try:
        body = json.loads(_raw_body(event) or "{}")
    except json.JSONDecodeError:
        body = {}
    pack_id = str(body.get("pack", "100"))
    cfg = CREDIT_PACKS.get(pack_id)
    if not cfg:
        return _response(400, {"error": f"Invalid pack. Choose from: {list(CREDIT_PACKS)}"})

    params = dict(
        mode="payment",
        line_items=[{
            "price_data": {
                "currency": "usd",
                "product_data": {"name": cfg["name"]},
                "unit_amount": cfg["price"],
            },
            "quantity": 1,
        }],
        success_url=f"{SITE_URL}/?checkout=success&session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{SITE_URL}/?checkout=cancel#pricing",
        client_reference_id=api_key[:16],
        metadata={"api_key": api_key, "pack": pack_id, "credits": str(cfg["credits"])},
    )
    if user.get("email"):
        params["customer_email"] = user["email"]

    try:
        stripe.api_key = _secret("stripe_secret_key")
        session = stripe.checkout.Session.create(**params)
    except Exception as e:
        logger.exception("Stripe checkout creation failed")
        return _response(502, {"error": f"Payment provider error: {e}"})

    return _response(200, {
        "checkout_url": session.url,
        "credits": cfg["credits"],
        "price_usd": cfg["price"] / 100,
    })


# ---------------------------------------------------------------------------
# POST /signup  {"email": "..."}
# ---------------------------------------------------------------------------

def create_api_key(event, context):
    """Create a new user account with an API key and a small free trial."""
    try:
        body = json.loads(_raw_body(event) or "{}")
    except json.JSONDecodeError:
        body = {}
    email = str(body.get("email") or "").strip().lower()
    if not email or "@" not in email or len(email) > 254:
        return _response(400, {"error": "Valid email required"})

    table = dynamodb.Table(USERS_TABLE)
    existing = table.query(
        IndexName="email-index",
        KeyConditionExpression="email = :e",
        ExpressionAttributeValues={":e": email},
        Limit=1,
    )
    if existing.get("Items"):
        return _response(409, {"error": "An account already exists for this email"})

    api_key = f"p2e_{uuid.uuid4().hex}"
    table.put_item(Item={
        "api_key": api_key,
        "email": email,
        "credits": FREE_CREDITS,
        "created_at": int(time.time()),
    })

    return _response(201, {
        "api_key": api_key,
        "credits": FREE_CREDITS,
        "message": f"Account created with {FREE_CREDITS} free page credits",
    })
