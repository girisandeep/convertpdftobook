"""Passwordless sign-up and sign-in, by emailed one-time link or Google.

An account is created only once its email address is proven, so nobody can register
someone else's address or collect free pages with made-up ones.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
import uuid
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
ses = boto3.client("ses")

USERS_TABLE = os.environ.get("USERS_TABLE", "pdf2epub-users")
JOBS_TABLE = os.environ.get("JOBS_TABLE", "pdf2epub-jobs")
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
MAIL_FROM = os.environ.get("MAIL_FROM", "")
SITE_NAME = os.environ.get("SITE_NAME", "convertpdftobook.com")
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
FREE_CREDITS = int(os.environ.get("FREE_CREDITS", "50"))
TOKEN_TTL = 15 * 60          # link validity, seconds
# Anyone can type any address, so cap how much mail we can be made to send: (window seconds, max)
PER_ADDRESS = ((60, 1), (86400, 10))
PER_IP = (3600, 30)

EMAIL_RE = re.compile(r"[^\s@,;:<>\"()\[\]\\]+@[^\s@,;:<>\"()\[\]\\]+\.[^\s@,;:<>\"()\[\]\\]+")
LINK_SENT = {"message": "We've sent you a sign-in link. It works once and expires in 15 minutes."}
TOO_MANY = {"error": "Too many sign-in emails requested. Please try again later."}


def _json_default(o):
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


def _body(event: dict) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        body = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return body if isinstance(body, dict) else {}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _send_email(to: str, link: str) -> None:
    text = (f"Click the link below to sign in to {SITE_NAME}:\n\n{link}\n\n"
            f"The link works once and expires in 15 minutes. "
            f"If you didn't request it, you can ignore this email.\n")
    html = (f'<p>Click the button below to sign in to <b>{SITE_NAME}</b>.</p>'
            f'<p><a href="{link}" style="display:inline-block;padding:10px 18px;background:#b45309;'
            f'color:#fff;border-radius:8px;text-decoration:none;font-weight:600">Sign in</a></p>'
            f'<p style="color:#78716c;font-size:13px">Or paste this link into your browser:<br>{link}</p>'
            f'<p style="color:#78716c;font-size:13px">The link works once and expires in 15 minutes. '
            f"If you didn't request it, you can ignore this email.</p>")
    ses.send_email(
        Source=f"{SITE_NAME} <{MAIL_FROM}>",
        Destination={"ToAddresses": [to]},
        Message={
            "Subject": {"Data": f"Your sign-in link for {SITE_NAME}"},
            "Body": {"Text": {"Data": text}, "Html": {"Data": html}},
        },
    )


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------

def _find_user(email: str) -> dict | None:
    users = dynamodb.Table(USERS_TABLE)
    found = users.query(IndexName="email-index", KeyConditionExpression=Key("email").eq(email), Limit=1)
    if not found.get("Items"):
        return None
    return users.get_item(Key={"api_key": found["Items"][0]["api_key"]}, ConsistentRead=True).get("Item")


def _account_for(email: str) -> tuple[dict, bool]:
    """The account for a PROVEN email address, created if needed. Returns (user, created)."""
    user = _find_user(email)
    if user:
        return user, False

    now = int(time.time())
    user = {"api_key": f"p2e_{uuid.uuid4().hex}", "email": email, "credits": FREE_CREDITS,
            "created_at": now, "verified_at": now}
    # The email index can't enforce uniqueness, so a marker item does (e.g. a double click).
    marker = {"job_id": f"account#{_hash(email)}"}
    try:
        dynamodb.meta.client.transact_write_items(TransactItems=[
            {"Put": {"TableName": JOBS_TABLE, "Item": {**marker, "api_key": user["api_key"], "created_at": now},
                     "ConditionExpression": "attribute_not_exists(job_id)"}},
            {"Put": {"TableName": USERS_TABLE, "Item": user}},
        ])
        logger.info("Created account %s...", user["api_key"][:8])
        return user, True
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
    existing = dynamodb.Table(JOBS_TABLE).get_item(Key=marker, ConsistentRead=True).get("Item")
    if not existing:
        raise RuntimeError("Account creation conflicted; please retry")
    user = dynamodb.Table(USERS_TABLE).get_item(
        Key={"api_key": existing["api_key"]}, ConsistentRead=True).get("Item")
    if not user:
        raise RuntimeError("Account marker points to a missing account")
    return user, False


def _signed_in(email: str) -> dict:
    user, created = _account_for(email)
    return _response(200, {"api_key": user["api_key"], "email": email,
                           "credits": user.get("credits", 0), "created": created})


# ---------------------------------------------------------------------------
# Sign-in links
# ---------------------------------------------------------------------------

def _allow(who: str, window: int, limit: int) -> bool:
    """Count a request in a fixed time window; False once over the limit."""
    now = int(time.time())
    resp = dynamodb.Table(JOBS_TABLE).update_item(
        Key={"job_id": f"rate#{window}#{now // window}#{_hash(who)}"},
        UpdateExpression="SET #t = :t ADD hits :one",
        ExpressionAttributeNames={"#t": "ttl"},
        ExpressionAttributeValues={":t": now + 2 * window, ":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return resp["Attributes"]["hits"] <= limit


def _send_link(email: str, event: dict) -> dict:
    """Email a one-time link. The answer never reveals whether the account exists."""
    ip = ((event.get("requestContext") or {}).get("http") or {}).get("sourceIp") or "unknown"
    (minute, per_minute), (day, per_day) = PER_ADDRESS
    if not _allow(f"ip:{ip}", *PER_IP):
        return _response(429, TOO_MANY)
    if not _allow(f"email:{email}", minute, per_minute):
        return _response(200, LINK_SENT)   # one was sent moments ago
    if not _allow(f"email:{email}", day, per_day):
        return _response(429, TOO_MANY)

    now = int(time.time())
    token = secrets.token_urlsafe(32)
    dynamodb.Table(JOBS_TABLE).put_item(Item={
        "job_id": f"login#{_hash(token)}",   # only the hash is stored
        "email": email,
        "expires_at": now + TOKEN_TTL,
        "ttl": now + TOKEN_TTL + 3600,       # DynamoDB TTL cleanup
        "created_at": now,
    })
    try:
        _send_email(email, f"{SITE_URL}/?login={token}")
    except Exception:
        logger.exception("Sending sign-in email failed")
        return _response(503, {"error": "We couldn't send the email just now. Please try again in a few minutes."})
    logger.info("Sign-in link sent")
    return _response(200, LINK_SENT)


# POST /login or /signup  {"email": "..."}
def request_login(event, context):
    """Email a link that signs in, creating the account if it's new."""
    email = str(_body(event).get("email") or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        return _response(400, {"error": "Valid email required"})
    return _send_link(email, event)


# POST /login/verify  {"token": "..."}
def verify_login(event, context):
    """Exchange a one-time token for the account's API key."""
    token = str(_body(event).get("token") or "").strip()
    if not token or len(token) > 100:
        return _response(400, {"error": "Invalid sign-in link"})

    expired = _response(400, {"error": "This sign-in link is invalid, used, or expired. Request a new one."})
    try:
        resp = dynamodb.Table(JOBS_TABLE).delete_item(   # delete = single use
            Key={"job_id": f"login#{_hash(token)}"},
            ConditionExpression="attribute_exists(job_id) AND expires_at > :now",
            ExpressionAttributeValues={":now": int(time.time())},
            ReturnValues="ALL_OLD",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return expired
        raise
    email = resp["Attributes"].get("email")
    return _signed_in(email) if email else expired


# ---------------------------------------------------------------------------
# POST /login/google  {"credential": "<ID token>", "nonce": "..."}
# ---------------------------------------------------------------------------

def google_login(event, context):
    """Sign in with a Google ID token."""
    if not GOOGLE_CLIENT_ID:
        return _response(404, {"error": "Google sign-in isn't enabled"})
    from google.auth.exceptions import GoogleAuthError, TransportError
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    body = _body(event)
    nonce = str(body.get("nonce") or "")
    try:   # checks signature, expiry, issuer and that the token was issued to us
        claims = id_token.verify_oauth2_token(
            str(body.get("credential") or ""), google_requests.Request(), GOOGLE_CLIENT_ID,
            clock_skew_in_seconds=10)
    except TransportError:
        logger.exception("Could not fetch Google's certificates")
        return _response(503, {"error": "Couldn't reach Google. Please try again."})
    except (ValueError, GoogleAuthError) as e:
        logger.warning("Rejected Google token: %s", type(e).__name__)
        return _response(401, {"error": "Google sign-in failed. Please try again."})
    if not nonce or claims.get("nonce") != nonce:
        return _response(401, {"error": "Google sign-in failed. Please try again."})

    email = str(claims.get("email") or "").strip().lower()
    if not EMAIL_RE.fullmatch(email) or claims.get("email_verified") is not True:
        return _response(400, {"error": "Your Google account has no verified email. Use the email link instead."})
    # Google vouches for who owns an address today only if it hosts it (Gmail or Workspace).
    # Other addresses were checked when the Google account was made, so confirm by email.
    if not (email.endswith("@gmail.com") or claims.get("hd")):
        resp = _send_link(email, event)
        if resp["statusCode"] == 200:
            return _response(202, {"email": email, **LINK_SENT})
        return resp
    return _signed_in(email)
