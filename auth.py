"""Passwordless sign-in: email a one-time link that restores the user's API key."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import time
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
TOKEN_TTL = 15 * 60          # link validity, seconds
RESEND_INTERVAL = 60         # min seconds between sign-in emails per account

GENERIC_OK = {"message": "If an account exists for that email, a sign-in link is on its way. It expires in 15 minutes."}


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
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}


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
# POST /login  {"email": "..."}
# ---------------------------------------------------------------------------

def request_login(event, context):
    """Email a one-time sign-in link. Same answer whether or not the account exists."""
    email = str(_body(event).get("email") or "").strip().lower()
    if not email or "@" not in email or len(email) > 254:
        return _response(400, {"error": "Valid email required"})

    users = dynamodb.Table(USERS_TABLE)
    found = users.query(IndexName="email-index", KeyConditionExpression=Key("email").eq(email), Limit=1)
    if not found.get("Items"):
        return _response(200, GENERIC_OK)
    api_key = found["Items"][0]["api_key"]

    now = int(time.time())
    try:  # rate limit per account (also stops using us to spam someone's inbox)
        users.update_item(
            Key={"api_key": api_key},
            UpdateExpression="SET last_login_email = :now",
            ConditionExpression="attribute_not_exists(last_login_email) OR last_login_email < :cutoff",
            ExpressionAttributeValues={":now": now, ":cutoff": now - RESEND_INTERVAL},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _response(200, GENERIC_OK)
        raise

    token = secrets.token_urlsafe(32)
    dynamodb.Table(JOBS_TABLE).put_item(Item={
        "job_id": f"login#{_hash(token)}",   # only the hash is stored
        "api_key": api_key,
        "expires_at": now + TOKEN_TTL,
        "ttl": now + TOKEN_TTL + 3600,       # DynamoDB TTL cleanup
        "created_at": now,
    })
    try:
        _send_email(email, f"{SITE_URL}/?login={token}")
    except Exception:
        logger.exception("Sending sign-in email failed for account %s...", api_key[:8])
        users.update_item(Key={"api_key": api_key}, UpdateExpression="REMOVE last_login_email")  # allow retry
        return _response(503, {"error": "We couldn't send the email just now. Please try again in a few minutes."})
    logger.info("Sign-in link sent to account %s...", api_key[:8])
    return _response(200, GENERIC_OK)


# ---------------------------------------------------------------------------
# POST /login/verify  {"token": "..."}
# ---------------------------------------------------------------------------

def verify_login(event, context):
    """Exchange a one-time token for the account's API key."""
    token = str(_body(event).get("token") or "").strip()
    if not token or len(token) > 100:
        return _response(400, {"error": "Invalid sign-in link"})

    try:
        resp = dynamodb.Table(JOBS_TABLE).delete_item(   # delete = single use
            Key={"job_id": f"login#{_hash(token)}"},
            ConditionExpression="attribute_exists(job_id) AND expires_at > :now",
            ExpressionAttributeValues={":now": int(time.time())},
            ReturnValues="ALL_OLD",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _response(400, {"error": "This sign-in link is invalid, used, or expired. Request a new one."})
        raise

    api_key = resp["Attributes"]["api_key"]
    user = dynamodb.Table(USERS_TABLE).get_item(Key={"api_key": api_key}).get("Item") or {}
    return _response(200, {"api_key": api_key, "email": user.get("email"), "credits": user.get("credits", 0)})
