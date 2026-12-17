#!/usr/bin/env python3
"""Admin CLI for pdf2epub-service users and credits.

Uses your AWS CLI credentials (the same ones deploy.sh uses); there is no
public admin endpoint. Table names are looked up from the CloudFormation stack.

Setup (once): pip3 install -r requirements.txt

Usage:
    python admin.py users                      # list all users, newest first
    python admin.py show you@example.com       # user details, purchases, recent jobs
    python admin.py add you@example.com 50 "refund for failed job"
    python admin.py set you@example.com 0 "reset test credits"
    python admin.py purchases                  # all Stripe purchases (test + live)
    python admin.py jobs [--limit 20]          # recent conversions across all users
    python admin.py stats                      # totals
    python admin.py delete you@example.com     # delete account, files and history (asks first)

A user can be given by email or by API key (p2e_...).
Every add/set is recorded in the jobs table as an "admin#..." audit item.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import time

try:
    import boto3
    from boto3.dynamodb.conditions import Attr, Key
except ImportError:
    sys.exit("boto3 is missing. Run once: pip3 install -r requirements.txt")

STACK = os.environ.get("PDF2EPUB_STACK", "pdf2epub-service")
REGION = os.environ.get("AWS_DEFAULT_REGION") or os.environ.get("AWS_REGION") or "us-east-1"

cfn = boto3.client("cloudformation", region_name=REGION)
ddb = boto3.resource("dynamodb", region_name=REGION)
s3 = boto3.client("s3", region_name=REGION)


def _physical(logical_id: str) -> str:
    res = cfn.describe_stack_resource(StackName=STACK, LogicalResourceId=logical_id)
    return res["StackResourceDetail"]["PhysicalResourceId"]


def _table(logical_id: str):
    return ddb.Table(_physical(logical_id))


USERS = _table("UsersTable")
JOBS = _table("JobsTable")


def _scan(table, **kw) -> list[dict]:
    items, start = [], None
    while True:
        if start:
            kw["ExclusiveStartKey"] = start
        resp = table.scan(**kw)
        items += resp.get("Items", [])
        start = resp.get("LastEvaluatedKey")
        if not start:
            return items


def _ts(v) -> str:
    return dt.datetime.fromtimestamp(int(v)).strftime("%Y-%m-%d %H:%M") if v else "-"


def _short(key: str) -> str:
    return key[:12] + "…" if key else "-"


def _resolve(who: str) -> dict:
    """Find a user by API key or email."""
    if who.startswith("p2e_"):
        item = USERS.get_item(Key={"api_key": who}).get("Item")
    else:
        resp = USERS.query(IndexName="email-index",
                           KeyConditionExpression=Key("email").eq(who.strip().lower()))
        keys = resp.get("Items", [])
        item = USERS.get_item(Key={"api_key": keys[0]["api_key"]}).get("Item") if keys else None
    if not item:
        sys.exit(f"No user found for {who!r}")
    return item


def _audit(api_key: str, action: str, amount: int, before: int, after: int, reason: str) -> None:
    JOBS.put_item(Item={
        "job_id": f"admin#{int(time.time() * 1000)}",
        "api_key": api_key,
        "action": action,
        "amount": amount,
        "credits_before": before,
        "credits_after": after,
        "reason": reason or "",
        "admin": os.environ.get("USER", "unknown"),
        "created_at": int(time.time()),
    })


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_users(args) -> None:
    users = sorted(_scan(USERS), key=lambda u: int(u.get("created_at", 0)), reverse=True)
    print(f"{'created':16}  {'credits':>7}  {'api key':14}  email")
    for u in users:
        print(f"{_ts(u.get('created_at')):16}  {int(u.get('credits', 0)):>7}  "
              f"{_short(u['api_key']):14}  {u.get('email', '-')}")
    print(f"\n{len(users)} users")


def cmd_show(args) -> None:
    u = _resolve(args.user)
    key = u["api_key"]
    print(f"email:    {u.get('email', '-')}")
    print(f"api key:  {key}")
    print(f"credits:  {int(u.get('credits', 0))}")
    print(f"created:  {_ts(u.get('created_at'))}")

    items = _scan(JOBS, FilterExpression=Attr("api_key").eq(key))
    purchases = sorted((i for i in items if i["job_id"].startswith("stripe#")),
                       key=lambda i: int(i.get("created_at", 0)))
    admin = sorted((i for i in items if i["job_id"].startswith("admin#")),
                   key=lambda i: int(i.get("created_at", 0)))
    jobs = sorted((i for i in items if "#" not in i["job_id"]),
                  key=lambda i: int(i.get("created_at", 0)), reverse=True)

    print(f"\nPurchases ({len(purchases)}):")
    for p in purchases:
        mode = "live" if "cs_live_" in p["job_id"] else "test"
        print(f"  {_ts(p.get('created_at'))}  +{int(p.get('credits', 0)):<5} {mode}  {p['job_id'][7:31]}…")

    if admin:
        print(f"\nAdmin adjustments ({len(admin)}):")
        for a in admin:
            print(f"  {_ts(a.get('created_at'))}  {a.get('action')} {int(a.get('amount', 0))}  "
                  f"({int(a.get('credits_before', 0))} -> {int(a.get('credits_after', 0))})  "
                  f"{a.get('reason', '')}  [{a.get('admin', '')}]")

    print(f"\nRecent jobs ({len(jobs)} total):")
    for j in jobs[: args.limit]:
        pages = j.get("pages_to_convert", j.get("page_count", "-"))
        partial = f" of {int(j['page_count'])}" if j.get("partial") else ""
        print(f"  {_ts(j.get('created_at'))}  {j.get('status', '-'):15} "
              f"{str(pages) + partial:>10} pages  charged {int(j.get('credits_charged', 0)):<4} {j.get('filename', '')}")


def _change(args, action: str) -> None:
    u = _resolve(args.user)
    key, before = u["api_key"], int(u.get("credits", 0))
    if action == "add":
        resp = USERS.update_item(
            Key={"api_key": key},
            UpdateExpression="ADD credits :n",
            ConditionExpression="attribute_exists(api_key)",
            ExpressionAttributeValues={":n": args.amount},
            ReturnValues="UPDATED_NEW",
        )
    else:
        if args.amount < 0:
            sys.exit("Credits cannot be negative")
        resp = USERS.update_item(
            Key={"api_key": key},
            UpdateExpression="SET credits = :n",
            ConditionExpression="attribute_exists(api_key)",
            ExpressionAttributeValues={":n": args.amount},
            ReturnValues="UPDATED_NEW",
        )
    after = int(resp["Attributes"]["credits"])
    _audit(key, action, args.amount, before, after, args.reason)
    print(f"{u.get('email', key)}: {before} -> {after} credits")


def cmd_add(args) -> None:
    _change(args, "add")


def cmd_set(args) -> None:
    _change(args, "set")


def cmd_purchases(args) -> None:
    emails = {u["api_key"]: u.get("email", "-") for u in _scan(USERS)}
    items = sorted(_scan(JOBS, FilterExpression=Attr("job_id").begins_with("stripe#")),
                   key=lambda i: int(i.get("created_at", 0)), reverse=True)
    live = 0
    for p in items:
        mode = "live" if "cs_live_" in p["job_id"] else "test"
        live += int(p.get("credits", 0)) if mode == "live" else 0
        print(f"{_ts(p.get('created_at'))}  {mode}  +{int(p.get('credits', 0)):<5} {emails.get(p.get('api_key'), '?')}")
    print(f"\n{len(items)} purchases; {live} live credits sold")


def cmd_jobs(args) -> None:
    emails = {u["api_key"]: u.get("email", "-") for u in _scan(USERS)}
    jobs = sorted((j for j in _scan(JOBS) if "#" not in j["job_id"]),
                  key=lambda j: int(j.get("created_at", 0)), reverse=True)
    for j in jobs[: args.limit]:
        pages = j.get("pages_to_convert", j.get("page_count", "-"))
        print(f"{_ts(j.get('created_at'))}  {j.get('status', '-'):15} {str(pages):>4} pages  "
              f"{emails.get(j.get('api_key'), '?'):28} {j.get('filename', '')}"
              + (f"  ERROR: {j['error'][:60]}" if j.get("error") else ""))


def cmd_stats(args) -> None:
    users = _scan(USERS)
    items = _scan(JOBS)
    jobs = [j for j in items if "#" not in j["job_id"]]
    purchases = [p for p in items if p["job_id"].startswith("stripe#")]
    done = [j for j in jobs if j.get("status") == "completed"]
    print(f"users:               {len(users)}")
    print(f"credits outstanding: {sum(int(u.get('credits', 0)) for u in users)}")
    print(f"jobs:                {len(jobs)} ({len(done)} completed, "
          f"{sum(1 for j in jobs if j.get('status') == 'failed')} failed)")
    print(f"pages converted:     {sum(int(j.get('pages_converted', 0) or 0) for j in done)}")
    print(f"purchases:           {sum(1 for p in purchases if 'cs_live_' in p['job_id'])} live, "
          f"{sum(1 for p in purchases if 'cs_test_' in p['job_id'])} test")


def cmd_delete(args) -> None:
    """Delete a user's account (privacy request): user record, files, jobs, sign-in tokens.

    Kept: Stripe purchase markers (accounting, and they stop webhook retries from
    re-crediting) and admin audit items. They hold only the API key, which no longer
    maps to an email once the user record is gone.
    """
    u = _resolve(args.user)
    key, email = u["api_key"], u.get("email", "-")
    items = _scan(JOBS, FilterExpression=Attr("api_key").eq(key) | Attr("email").eq(email))
    jobs = [i for i in items if "#" not in i["job_id"]]
    # account# is the one-account-per-email marker; leaving it would block signing up again
    tokens = [i for i in items if i["job_id"].startswith(("login#", "account#"))]
    kept = [i for i in items if i["job_id"].startswith(("stripe#", "admin#"))]

    bucket = _physical("FilesBucket")
    objects = []
    for j in jobs:  # each job's own folders only; the 8-char key prefix may be shared
        for k in (j.get("s3_key"), j.get("epub_key")):
            if k:
                folder = k.rsplit("/", 1)[0] + "/"
                for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=folder):
                    objects += [o["Key"] for o in page.get("Contents", [])]
    objects = sorted(set(objects))

    print(f"Delete account {email} ({_short(key)}), {int(u.get('credits', 0))} credits:")
    print(f"  {len(jobs)} job records, {len(tokens)} sign-in records, {len(objects)} stored files")
    print(f"  kept: {len(kept)} purchase/audit records (no email in them)")
    if not args.yes:
        if input(f"Type the email ({email}) to confirm: ").strip().lower() != str(email).lower():
            sys.exit("Not confirmed; nothing deleted.")

    for i in range(0, len(objects), 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in objects[i:i + 1000]], "Quiet": True})
    with JOBS.batch_writer() as bw:
        for i in jobs + tokens:
            bw.delete_item(Key={"job_id": i["job_id"]})
    USERS.delete_item(Key={"api_key": key})
    _audit(key, "delete", 0, int(u.get("credits", 0)), 0, args.reason or "account deleted on request")
    print("Deleted.")


def main() -> None:
    ap = argparse.ArgumentParser(description="pdf2epub admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("users", help="list users")
    p = sub.add_parser("show", help="show one user")
    p.add_argument("user", help="email or api key")
    p.add_argument("--limit", type=int, default=10)
    for name, helptext in (("add", "add (or subtract, with a negative number) credits"),
                           ("set", "set credits to an exact value")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("user", help="email or api key")
        p.add_argument("amount", type=int)
        p.add_argument("reason", nargs="?", default="")
    sub.add_parser("purchases", help="list Stripe purchases")
    p = sub.add_parser("jobs", help="recent conversions")
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("stats", help="totals")
    p = sub.add_parser("delete", help="delete an account and its data (privacy request)")
    p.add_argument("user", help="email or api key")
    p.add_argument("reason", nargs="?", default="")
    p.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    args = ap.parse_args()
    {"users": cmd_users, "show": cmd_show, "add": cmd_add, "set": cmd_set,
     "purchases": cmd_purchases, "jobs": cmd_jobs, "stats": cmd_stats,
     "delete": cmd_delete}[args.cmd](args)


if __name__ == "__main__":
    main()
