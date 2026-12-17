"""AWS Lambda handlers for pdf2epub conversion service."""
from __future__ import annotations

import json
from decimal import Decimal
import logging
import os
import re
import time
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Regional, SigV4 endpoint so presigned URLs work from browsers (CORS) without redirects.
s3 = boto3.client(
    "s3",
    region_name=os.environ.get("AWS_REGION"),
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)
dynamodb = boto3.resource("dynamodb")

BUCKET = os.environ.get("BUCKET", "pdf2epub-files")
JOBS_TABLE = os.environ.get("JOBS_TABLE", "pdf2epub-jobs")
USERS_TABLE = os.environ.get("USERS_TABLE", "pdf2epub-users")
MAX_PAGES = int(os.environ.get("MAX_PAGES", "500"))
UPLOAD_EXPIRY = 900  # 15 min
DOWNLOAD_EXPIRY = 3600  # 1 hour
COST_PER_PAGE = 1  # 1 credit = 1 page
# Longest a job can legitimately be "converting": ConvertFn waits up to 15 min in the queue and runs up to 15.
STUCK_AFTER = 35 * 60


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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


def _get_user(api_key: str) -> dict | None:
    table = dynamodb.Table(USERS_TABLE)
    resp = table.get_item(Key={"api_key": api_key})
    return resp.get("Item")


def _transact(items: list[dict]) -> list[str] | None:
    """Write all items or none. Returns None on success, else each item's failure code ("None" = fine)."""
    for attempt in range(5):
        try:
            dynamodb.meta.client.transact_write_items(TransactItems=items)
            return None
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = [r.get("Code", "None") for r in e.response.get("CancellationReasons", [])]
            if "ConditionalCheckFailed" in codes:
                return codes
            if "TransactionConflict" not in codes or attempt == 4:
                raise
            time.sleep(0.1 * 2 ** attempt)   # another request touched the same item; try again


def _charge_and_start(job_id: str, api_key: str, page_count: int, pages: int) -> str:
    """Charge for a job and mark it converting, together and only once.

    Returns "ok", "started" (someone already started it) or "credits" (balance too low)."""
    cost = pages * COST_PER_PAGE
    codes = _transact([
        {"Update": {
            "TableName": JOBS_TABLE, "Key": {"job_id": job_id},
            "UpdateExpression": ("SET #s = :s, page_count = :p, pages_to_convert = :n, "
                                 "#pa = :pa, credits_charged = :c, started_at = :t"),
            "ConditionExpression": "#s = :pending",
            "ExpressionAttributeNames": {"#s": "status", "#pa": "partial"},
            "ExpressionAttributeValues": {
                ":s": "converting", ":pending": "pending_upload", ":p": page_count, ":n": pages,
                ":pa": pages < page_count, ":c": cost, ":t": int(time.time())},
        }},
        {"Update": {
            "TableName": USERS_TABLE, "Key": {"api_key": api_key},
            "UpdateExpression": "SET credits = credits - :c",
            "ConditionExpression": "credits >= :c",
            "ExpressionAttributeValues": {":c": cost},
        }},
    ])
    if codes is None:
        return "ok"
    return "started" if codes[0] == "ConditionalCheckFailed" else "credits"


def _fail_and_refund(job_id: str, error: str) -> bool:
    """Mark a converting job failed and return its credits, together and only once."""
    job = dynamodb.Table(JOBS_TABLE).get_item(Key={"job_id": job_id}, ConsistentRead=True).get("Item")
    if not job or job.get("status") != "converting":
        return False
    amount = int(job.get("credits_charged", 0))

    def fail_job(refunded: int) -> dict:
        return {"Update": {
            "TableName": JOBS_TABLE, "Key": {"job_id": job_id},
            "UpdateExpression": "SET #s = :s, #e = :e, completed_at = :t, credits_refunded = :c",
            "ConditionExpression": "#s = :converting",
            "ExpressionAttributeNames": {"#s": "status", "#e": "error"},
            "ExpressionAttributeValues": {
                ":s": "failed", ":converting": "converting", ":e": error[:500],
                ":t": int(time.time()), ":c": refunded},
        }}

    codes = _transact([fail_job(amount), {"Update": {
        "TableName": USERS_TABLE, "Key": {"api_key": job["api_key"]},
        "UpdateExpression": "SET credits = credits + :c",
        "ConditionExpression": "attribute_exists(api_key)",
        "ExpressionAttributeValues": {":c": amount},
    }}])
    if codes and codes[0] != "ConditionalCheckFailed":   # the account is gone: nobody to refund
        amount, codes = 0, _transact([fail_job(0)])
    if codes:
        return False   # finished or refunded by someone else meanwhile
    logger.warning("Job %s failed, %d credits refunded: %s", job_id, amount, error[:200])
    return True


def _auth(event: dict) -> tuple[dict | None, dict | None]:
    """Extract and validate API key. Returns (user, error_response)."""
    headers = event.get("headers") or {}
    api_key = headers.get("x-api-key") or headers.get("X-Api-Key")
    if not api_key:
        return None, _response(401, {"error": "Missing X-Api-Key header"})
    user = _get_user(api_key)
    if not user:
        return None, _response(401, {"error": "Invalid API key"})
    return user, None


def _safe_filename(name: str, default: str = "document.pdf") -> str:
    """A safe basename ending in .pdf: it is used in S3 keys and local /tmp paths."""
    name = os.path.basename(str(name or ""))
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip(" ._")[:120]
    if not name:
        return default
    return name if name.lower().endswith(".pdf") else name + ".pdf"


def _create_job(user: dict, filename: str, **extra) -> dict:
    job_id = uuid.uuid4().hex[:12]
    prefix = user["api_key"][:8]
    item = {
        "job_id": job_id,
        "api_key": user["api_key"],
        "status": "pending_upload",
        "s3_key": f"uploads/{prefix}/{job_id}/{filename}",
        "epub_key": f"results/{prefix}/{job_id}/{os.path.splitext(filename)[0]}.epub",
        "filename": filename,
        "created_at": int(time.time()),
        **{k: v for k, v in extra.items() if v},
    }
    dynamodb.Table(JOBS_TABLE).put_item(Item=item)
    return item


# ---------------------------------------------------------------------------
# POST /convert  –  request a conversion
# ---------------------------------------------------------------------------

def request_upload(event, context):
    """Return a presigned URL for uploading a PDF, and create a job."""
    user, err = _auth(event)
    if err:
        return err

    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "Body must be JSON"})
    # Keep only a safe basename: it is used in S3 keys and local /tmp paths.
    filename = os.path.basename(str(body.get("filename") or "document.pdf"))
    filename = re.sub(r"[^A-Za-z0-9._ -]", "_", filename).strip()[:120] or "document.pdf"
    if not filename.lower().endswith(".pdf") or filename.startswith("."):
        return _response(400, {"error": "filename must end with .pdf"})

    job = _create_job(user, filename)
    job_id = job["job_id"]

    upload_url = s3.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": BUCKET,
            "Key": job["s3_key"],
            "ContentType": "application/pdf",
        },
        ExpiresIn=UPLOAD_EXPIRY,
    )

    return _response(200, {
        "job_id": job_id,
        "upload_url": upload_url,
        "message": f"Upload your PDF to the URL, then POST /jobs/{job_id}/start",
    })


# ---------------------------------------------------------------------------
# POST /convert/arxiv  –  fetch a paper from arXiv instead of uploading
# ---------------------------------------------------------------------------

ARXIV_ID_RE = re.compile(
    r"((?:\d{4}\.\d{4,5})|(?:[a-z][a-z.\-]*/\d{7}))(v\d+)?(?:\.pdf)?$", re.IGNORECASE)
ARXIV_UA = "convertpdftobook.com (pdf2epub converter)"
MAX_PDF_BYTES = 100 * 1024 * 1024


def parse_arxiv_id(value: str) -> str | None:
    """Accept arxiv.org/abs|pdf URLs, 'arXiv:ID', or a bare ID; return the canonical ID."""
    s = str(value or "").strip()
    s = re.split(r"[?#]", s, maxsplit=1)[0].rstrip("/")
    s = re.sub(r"^arxiv:\s*", "", s, flags=re.IGNORECASE)
    m = ARXIV_ID_RE.search(s)
    if not m:
        return None
    # The ID must be the whole value or follow a path separator (not e.g. "x2301.12345").
    start = m.start()
    if start > 0 and s[start - 1] not in "/: ":
        return None
    return m.group(1) + (m.group(2) or "")


def _arxiv_metadata(arxiv_id: str) -> tuple[str | None, str | None]:
    """(title, authors) from the arXiv API; (None, None) on any problem."""
    import urllib.request
    import xml.etree.ElementTree as ET
    try:
        req = urllib.request.Request(
            f"https://export.arxiv.org/api/query?id_list={arxiv_id}", headers={"User-Agent": ARXIV_UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            root = ET.fromstring(r.read())
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entry = root.find("a:entry", ns)
        if entry is None or entry.find("a:title", ns) is None:
            return None, None
        title = " ".join(entry.find("a:title", ns).text.split())
        names = [" ".join(n.text.split()) for n in entry.findall("a:author/a:name", ns) if n.text]
        authors = ", ".join(names[:5]) + (" et al." if len(names) > 5 else "")
        if title.lower() == "error":
            return None, None
        return title, authors or None
    except Exception:
        logger.warning("arXiv metadata lookup failed for %s", arxiv_id, exc_info=True)
        return None, None


def _fetch_arxiv_pdf(arxiv_id: str) -> bytes:
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"https://export.arxiv.org/pdf/{arxiv_id}", headers={"User-Agent": ARXIV_UA})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            data = r.read(MAX_PDF_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ValueError("Paper not found on arXiv" if e.code == 404 else f"arXiv returned HTTP {e.code}")
    if len(data) > MAX_PDF_BYTES:
        raise ValueError("PDF too large (max 100MB)")
    if not data.startswith(b"%PDF"):
        raise ValueError("arXiv did not return a PDF for this paper (it may not have one yet)")
    return data


def request_arxiv(event, context):
    """Create a job from an arXiv paper; then POST /jobs/{id}/start as usual."""
    user, err = _auth(event)
    if err:
        return err
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _response(400, {"error": "Body must be JSON"})

    arxiv_id = parse_arxiv_id(body.get("arxiv") or body.get("url") or "")
    if not arxiv_id:
        return _response(400, {"error": "Not a recognised arXiv link or ID (e.g. https://arxiv.org/abs/1706.03762)"})

    title, authors = _arxiv_metadata(arxiv_id)
    try:
        pdf = _fetch_arxiv_pdf(arxiv_id)
    except ValueError as e:
        return _response(400, {"error": str(e)})
    except Exception:
        logger.exception("arXiv fetch failed for %s", arxiv_id)
        return _response(502, {"error": "Could not download the paper from arXiv; please try again"})

    base = title or arxiv_id.replace("/", "_")
    filename = _safe_filename(base, default=arxiv_id.replace("/", "_") + ".pdf")
    job = _create_job(user, filename, title=title, author=authors, source=f"arxiv:{arxiv_id}")
    s3.put_object(Bucket=BUCKET, Key=job["s3_key"], Body=pdf, ContentType="application/pdf")

    return _response(200, {
        "job_id": job["job_id"],
        "arxiv_id": arxiv_id,
        "title": title,
        "authors": authors,
        "filename": filename,
        "message": f"Fetched from arXiv; now POST /jobs/{job['job_id']}/start",
    })


# ---------------------------------------------------------------------------
# POST /jobs/{id}/start  –  trigger conversion
# ---------------------------------------------------------------------------

def start_conversion(event, context):
    """Validate the uploaded PDF and trigger conversion."""
    user, err = _auth(event)
    if err:
        return err

    job_id = event["pathParameters"]["id"]
    table = dynamodb.Table(JOBS_TABLE)
    resp = table.get_item(Key={"job_id": job_id})
    job = resp.get("Item")

    if not job:
        return _response(404, {"error": "Job not found"})
    if job["api_key"] != user["api_key"]:
        return _response(403, {"error": "Not your job"})
    if job["status"] != "pending_upload":
        return _response(409, {"error": f"Job is already {job['status']}"})

    # Check the file exists and get its size
    try:
        head = s3.head_object(Bucket=BUCKET, Key=job["s3_key"])
    except s3.exceptions.ClientError:
        return _response(400, {"error": "PDF not uploaded yet"})

    size_mb = head["ContentLength"] / (1024 * 1024)
    if size_mb > 100:
        return _response(400, {"error": f"PDF too large ({size_mb:.0f}MB, max 100MB)"})

    # Count pages to estimate credit cost
    import tempfile, fitz
    with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp:
        s3.download_fileobj(BUCKET, job["s3_key"], tmp)
        tmp.flush()
        doc = fitz.open(tmp.name)
        page_count = doc.page_count
        doc.close()

    if page_count > MAX_PAGES:
        return _response(400, {"error": f"PDF has {page_count} pages (max {MAX_PAGES})"})

    # Convert as many pages as the user can pay for (first N pages if short on credits).
    for _ in range(3):  # retry if a concurrent job changed the balance
        available = int((_get_user(user["api_key"]) or {}).get("credits", 0))
        pages_to_convert = min(page_count, available // COST_PER_PAGE)
        if pages_to_convert <= 0:
            return _response(402, {
                "error": "Insufficient credits",
                "credits_needed": page_count * COST_PER_PAGE,
                "credits_available": available,
                "page_count": page_count,
            })
        outcome = _charge_and_start(job_id, user["api_key"], page_count, pages_to_convert)
        if outcome == "ok":
            break
        if outcome == "started":
            return _response(409, {"error": "Job is already started"})
    else:
        return _response(409, {"error": "Credit balance changed; please retry"})

    cost = pages_to_convert * COST_PER_PAGE
    partial = pages_to_convert < page_count

    # Invoke the converter Lambda asynchronously
    try:
        boto3.client("lambda").invoke(
            FunctionName=os.environ["CONVERT_FUNCTION"],
            InvocationType="Event",
            Payload=json.dumps({"job_id": job_id}),
        )
    except Exception:
        logger.exception("Could not start the converter for job %s", job_id)
        _fail_and_refund(job_id, "The conversion could not be started")
        return _response(503, {"error": "Could not start the conversion, so you weren't charged. Please try again."})

    body = {
        "job_id": job_id,
        "status": "converting",
        "page_count": page_count,
        "pages_to_convert": pages_to_convert,
        "partial": partial,
        "credits_charged": cost,
    }
    if partial:
        body["message"] = (f"Not enough credits for all {page_count} pages: converting the first "
                           f"{pages_to_convert}. Buy credits to convert the full document.")
    return _response(202, body)


# ---------------------------------------------------------------------------
# Converter (async Lambda, invoked by start_conversion)
# ---------------------------------------------------------------------------

def do_convert(event, context):
    """Actually convert the PDF to EPUB. Runs as a separate Lambda invocation."""
    job_id = event["job_id"]
    table = dynamodb.Table(JOBS_TABLE)
    job = table.get_item(Key={"job_id": job_id}, ConsistentRead=True).get("Item")
    if not job or job["status"] != "converting":   # already finished, or failed and refunded
        logger.warning("Job %s is not waiting to be converted; skipping", job_id)
        return

    import tempfile
    from pdf2epub.converter import convert, ConversionOptions

    tmpdir = tempfile.mkdtemp()
    pdf_path = os.path.join(tmpdir, job["filename"])
    epub_path = os.path.join(tmpdir, os.path.splitext(job["filename"])[0] + ".epub")

    try:
        s3.download_file(BUCKET, job["s3_key"], pdf_path)
        n = int(job["pages_to_convert"])
        opts = ConversionOptions(
            # Always cap at the pages paid for: the upload URL stays valid for a while, so the file
            # can be replaced by a longer one after start_conversion counted its pages.
            pages=f"1-{n}",
            title=job.get("title") or None,     # known metadata (e.g. from arXiv) beats guessing
            author=job.get("author") or None,
        )
        report = convert(pdf_path, epub_path, opts)

        s3.upload_file(
            epub_path, BUCKET, job["epub_key"],
            ExtraArgs={"ContentType": "application/epub+zip"},
        )

        table.update_item(
            Key={"job_id": job_id},
            UpdateExpression="SET #s = :s, completed_at = :t, pages_converted = :p",
            ConditionExpression="#s = :converting",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":converting": "converting",
                ":s": "completed",
                ":t": int(time.time()),
                ":p": report.pages,
            },
        )
        logger.info("Job %s completed: %d pages", job_id, report.pages)

    except Exception as e:
        logger.exception("Job %s failed", job_id)
        _fail_and_refund(job_id, str(e) or type(e).__name__)

    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def handle_failed(event, context):
    """Refund jobs whose converter died without cleaning up after itself.

    Called by Lambda right after ConvertFn times out, runs out of memory or can't be run at all
    (its on-failure destination), and hourly as a safety net for anything that slipped through.
    """
    payload = event.get("requestPayload")
    if payload is not None:
        _fail_and_refund(payload["job_id"],
                         "This document took too long or needed too much memory to convert")
        return

    table, start = dynamodb.Table(JOBS_TABLE), {}
    while True:
        page = table.scan(
            FilterExpression="#s = :s AND started_at < :old",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "converting", ":old": int(time.time()) - STUCK_AFTER},
            **start)
        for job in page["Items"]:
            try:
                _fail_and_refund(job["job_id"], "The conversion did not finish")
            except Exception:   # one bad job must not block the others
                logger.exception("Could not refund stuck job %s", job["job_id"])
        if "LastEvaluatedKey" not in page:
            return
        start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}


# ---------------------------------------------------------------------------
# GET /jobs/{id}  –  check status / get download link
# ---------------------------------------------------------------------------

def get_job(event, context):
    """Return job status and download URL if complete."""
    user, err = _auth(event)
    if err:
        return err

    job_id = event["pathParameters"]["id"]
    table = dynamodb.Table(JOBS_TABLE)
    resp = table.get_item(Key={"job_id": job_id})
    job = resp.get("Item")

    if not job:
        return _response(404, {"error": "Job not found"})
    if job["api_key"] != user["api_key"]:
        return _response(403, {"error": "Not your job"})

    result = {
        "job_id": job_id,
        "status": job["status"],
        "filename": job.get("filename"),
        "epub_filename": os.path.splitext(job.get("filename") or "document.pdf")[0] + ".epub",
        "title": job.get("title"),
        "page_count": job.get("page_count"),
        "pages_to_convert": job.get("pages_to_convert", job.get("page_count")),
        "partial": bool(job.get("partial", False)),
        "credits_charged": job.get("credits_charged"),
        "created_at": job.get("created_at"),
    }

    if job["status"] == "completed":
        result["download_url"] = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": BUCKET, "Key": job["epub_key"]},
            ExpiresIn=DOWNLOAD_EXPIRY,
        )
    elif job["status"] == "failed":
        result["error"] = job.get("error")
        result["credits_refunded"] = job.get("credits_refunded", 0)

    return _response(200, result)


# ---------------------------------------------------------------------------
# GET /me  –  account info
# ---------------------------------------------------------------------------

def get_account(event, context):
    """Return current user's credit balance."""
    user, err = _auth(event)
    if err:
        return err

    return _response(200, {
        "email": user.get("email"),
        "credits": user.get("credits", 0),
        "created_at": user.get("created_at"),
    })
