"""Weekly KPI email: signups, conversions, pages, revenue. Runs on a schedule."""
from __future__ import annotations

import html
import logging
import os
import time
from collections import Counter

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

dynamodb = boto3.resource("dynamodb")
ses = boto3.client("ses")

USERS_TABLE = os.environ.get("USERS_TABLE", "pdf2epub-users")
JOBS_TABLE = os.environ.get("JOBS_TABLE", "pdf2epub-jobs")
REPORT_EMAIL = os.environ.get("REPORT_EMAIL", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "")
SITE_NAME = os.environ.get("SITE_NAME", "convertpdftobook.com")
PACK_PRICE_CENTS = {100: 200, 500: 800, 2000: 2500}  # credits -> price, as in stripe_webhook.CREDIT_PACKS
DAY = 86400


def _scan(table) -> list[dict]:
    items, kw = [], {}
    while True:
        resp = table.scan(**kw)
        items += resp.get("Items", [])
        if "LastEvaluatedKey" not in resp:
            return items
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def compute(now: int | None = None, days: int = 7) -> dict:
    """KPIs for the last `days` days, the period before it, and all time."""
    now = now or int(time.time())
    users = _scan(dynamodb.Table(USERS_TABLE))
    items = _scan(dynamodb.Table(JOBS_TABLE))
    jobs = [i for i in items if "#" not in i["job_id"]]
    live = [i for i in items if i["job_id"].startswith("stripe#cs_live_")]

    def period(start: int, end: int) -> dict:
        inr = lambda x: start <= int(x.get("created_at", 0)) < end
        js = [j for j in jobs if inr(j)]
        done = [j for j in js if j.get("status") == "completed"]
        buys = [p for p in live if inr(p)]
        new_users = {u["api_key"] for u in users if inr(u)}
        converters = {j["api_key"] for j in js}
        return {
            "signups": len(new_users),
            "active_users": len(converters),
            "new_users_converting": len(new_users & converters),
            "conversions": len(js),
            "completed": len(done),
            "failed": sum(1 for j in js if j.get("status") == "failed"),
            "partial": sum(1 for j in js if j.get("partial")),
            "arxiv": sum(1 for j in js if str(j.get("source", "")).startswith("arxiv:")),
            "pages": sum(int(j.get("pages_converted", 0) or 0) for j in done),
            "purchases": len(buys),
            "buyers": len({p["api_key"] for p in buys}),
            "revenue_cents": sum(PACK_PRICE_CENTS.get(int(p.get("credits", 0)), 0) for p in buys),
        }

    errors = Counter(str(j.get("error", ""))[:90] for j in jobs
                     if j.get("status") == "failed" and int(j.get("created_at", 0)) >= now - days * DAY)
    return {
        "days": days,
        "this": period(now - days * DAY, now),
        "prev": period(now - 2 * days * DAY, now - days * DAY),
        "total": period(0, now + 1),
        "credits_outstanding": sum(int(u.get("credits", 0)) for u in users),
        "top_errors": errors.most_common(3),
    }


ROWS = [
    ("Signups", "signups"),
    ("New users who converted", "new_users_converting"),
    ("Active users", "active_users"),
    ("Conversions started", "conversions"),
    ("  completed", "completed"),
    ("  failed", "failed"),
    ("  from arXiv links", "arxiv"),
    ("  cut short (out of credits)", "partial"),
    ("Pages converted", "pages"),
    ("Purchases (live)", "purchases"),
    ("Paying customers", "buyers"),
    ("Revenue (USD)", "revenue_cents"),
]


def _fmt(key: str, v: int) -> str:
    return f"${v / 100:,.2f}" if key == "revenue_cents" else f"{v:,}"


def _delta(key: str, a: int, b: int) -> str:
    if a == b:
        return "–"
    d = a - b
    return ("+" if d > 0 else "−") + _fmt(key, abs(d))


def render(k: dict) -> tuple[str, str, str]:
    t, p, tot = k["this"], k["prev"], k["total"]
    subject = (f"{SITE_NAME} weekly: {t['signups']} signups, {t['conversions']} conversions, "
               f"{_fmt('revenue_cents', t['revenue_cents'])}")
    lines = [f"{SITE_NAME}: last {k['days']} days", ""]
    lines += [f"{label:32} {_fmt(key, t[key]):>10}  ({_delta(key, t[key], p[key])} vs prior week; all time {_fmt(key, tot[key])})"
              for label, key in ROWS]
    lines += ["", f"Credits outstanding: {k['credits_outstanding']:,}"]
    if t["signups"]:
        lines.append(f"Signup → first conversion: {100 * t['new_users_converting'] // t['signups']}%")
    if k["top_errors"]:
        lines += ["", "Top conversion errors:"] + [f"  {n}× {e or '(no message)'}" for e, n in k["top_errors"]]
    lines += ["", "Traffic sources: Cloudflare dashboard → Observability → Analytics → Web analytics",
              "Details: python3 admin.py stats / users / jobs"]
    text = "\n".join(lines) + "\n"

    e = html.escape
    rows = "".join(
        f"<tr><td style='padding:4px 12px 4px 0'>{e(label.strip())}</td>"
        f"<td style='padding:4px 12px;text-align:right'><b>{_fmt(key, t[key])}</b></td>"
        f"<td style='padding:4px 12px;text-align:right;color:#78716c'>{_delta(key, t[key], p[key])}</td>"
        f"<td style='padding:4px 0 4px 12px;text-align:right;color:#78716c'>{_fmt(key, tot[key])}</td></tr>"
        for label, key in ROWS)
    extra = f"<p>Credits outstanding: {k['credits_outstanding']:,}</p>"
    if t["signups"]:
        extra += f"<p>Signup → first conversion: {100 * t['new_users_converting'] // t['signups']}%</p>"
    if k["top_errors"]:
        extra += "<p>Top conversion errors:</p><ul>" + "".join(
            f"<li>{n}× {e(err or '(no message)')}</li>" for err, n in k["top_errors"]) + "</ul>"
    body = (f"<div style='font-family:-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;color:#1c1917'>"
            f"<h2 style='margin:0 0 12px'>{e(SITE_NAME)}: last {k['days']} days</h2>"
            f"<table style='border-collapse:collapse'><tr style='color:#78716c;font-size:12px'>"
            f"<td></td><td style='padding:0 12px;text-align:right'>this week</td>"
            f"<td style='padding:0 12px;text-align:right'>vs prior</td><td style='padding:0 0 0 12px;text-align:right'>all time</td></tr>"
            f"{rows}</table>{extra}"
            f"<p style='color:#78716c;font-size:12px'>Traffic sources: Cloudflare dashboard → Observability → Analytics → Web analytics. "
            f"Details: <code>python3 admin.py stats</code></p></div>")
    return subject, text, body


def weekly_report(event, context):
    if not REPORT_EMAIL or not MAIL_FROM:
        logger.warning("REPORT_EMAIL or MAIL_FROM not set; skipping")
        return {"sent": False}
    subject, text, body = render(compute())
    ses.send_email(
        Source=f"{SITE_NAME} reports <{MAIL_FROM}>",
        Destination={"ToAddresses": [a.strip() for a in REPORT_EMAIL.split(",") if a.strip()]},
        Message={"Subject": {"Data": subject},
                 "Body": {"Text": {"Data": text}, "Html": {"Data": body}}},
    )
    logger.info("Weekly report sent")
    return {"sent": True}
