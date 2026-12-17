#!/usr/bin/env python3
"""Example client for the pdf2epub conversion service.

Usage:
    python client.py signup you@example.com
    python client.py convert document.pdf
    python client.py buy 500
    python client.py status <job_id>
    python client.py me
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import requests

API_URL = os.environ.get("PDF2EPUB_API", "http://localhost:3000/v1")
API_KEY = os.environ.get("PDF2EPUB_KEY", "")


def signup(email: str) -> None:
    r = requests.post(f"{API_URL}/signup", json={"email": email})
    data = r.json()
    if r.ok:
        print(f"API Key: {data['api_key']}")
        print(f"Credits: {data['credits']}")
        print(f"\nExport it:  export PDF2EPUB_KEY={data['api_key']}")
    else:
        print(f"Error: {data.get('error')}", file=sys.stderr)


def convert(pdf_path: str) -> None:
    if not API_KEY:
        print("Set PDF2EPUB_KEY env var first (run: python client.py signup <email>)", file=sys.stderr)
        sys.exit(1)

    headers = {"X-Api-Key": API_KEY}
    filename = os.path.basename(pdf_path)

    # 1. Request upload URL
    print(f"Requesting upload slot for {filename}...")
    r = requests.post(f"{API_URL}/convert", json={"filename": filename}, headers=headers)
    if not r.ok:
        print(f"Error: {r.json().get('error')}", file=sys.stderr)
        sys.exit(1)
    data = r.json()
    job_id = data["job_id"]
    upload_url = data["upload_url"]

    # 2. Upload PDF
    print(f"Uploading {pdf_path}...")
    with open(pdf_path, "rb") as f:
        r = requests.put(upload_url, data=f, headers={"Content-Type": "application/pdf"})
    if r.status_code not in (200, 204):
        print(f"Upload failed: {r.status_code}", file=sys.stderr)
        sys.exit(1)

    # 3. Start conversion
    print("Starting conversion...")
    r = requests.post(f"{API_URL}/jobs/{job_id}/start", headers=headers)
    if not r.ok:
        print(f"Error: {r.json().get('error')}", file=sys.stderr)
        sys.exit(1)
    data = r.json()
    print(f"Converting {data['page_count']} pages ({data['credits_charged']} credits)...")

    # 4. Poll for completion
    for _ in range(180):  # up to 15 min
        time.sleep(5)
        r = requests.get(f"{API_URL}/jobs/{job_id}", headers=headers)
        job = r.json()
        status = job["status"]
        if status == "completed":
            download_url = job["download_url"]
            epub_name = os.path.splitext(filename)[0] + ".epub"
            print(f"Downloading {epub_name}...")
            r = requests.get(download_url)
            with open(epub_name, "wb") as f:
                f.write(r.content)
            print(f"Done! Saved to {epub_name}")
            return
        elif status == "failed":
            print(f"Conversion failed: {job.get('error')}", file=sys.stderr)
            sys.exit(1)
        else:
            print(f"  Status: {status}...", end="\r")

    print("Timed out waiting for conversion", file=sys.stderr)
    sys.exit(1)


def buy(pack: str) -> None:
    if not API_KEY:
        print("Set PDF2EPUB_KEY first", file=sys.stderr)
        sys.exit(1)
    headers = {"X-Api-Key": API_KEY}
    r = requests.post(f"{API_URL}/buy", json={"pack": pack}, headers=headers)
    data = r.json()
    if r.ok:
        print(f"Checkout URL: {data['checkout_url']}")
        print(f"Credits: {data['credits']} pages for ${data['price_usd']:.2f}")
    else:
        print(f"Error: {data.get('error')}", file=sys.stderr)


def status(job_id: str) -> None:
    if not API_KEY:
        print("Set PDF2EPUB_KEY first", file=sys.stderr)
        sys.exit(1)
    r = requests.get(f"{API_URL}/jobs/{job_id}", headers={"X-Api-Key": API_KEY})
    print(json.dumps(r.json(), indent=2))


def me() -> None:
    if not API_KEY:
        print("Set PDF2EPUB_KEY first", file=sys.stderr)
        sys.exit(1)
    r = requests.get(f"{API_URL}/me", headers={"X-Api-Key": API_KEY})
    print(json.dumps(r.json(), indent=2))


def main():
    ap = argparse.ArgumentParser(description="pdf2epub service client")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("signup", help="Create account")
    p.add_argument("email")

    p = sub.add_parser("convert", help="Convert a PDF")
    p.add_argument("pdf", help="Path to PDF file")

    p = sub.add_parser("buy", help="Buy credits")
    p.add_argument("pack", choices=["100", "500", "2000"], help="Credit pack size")

    p = sub.add_parser("status", help="Check job status")
    p.add_argument("job_id")

    sub.add_parser("me", help="Show account info")

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return

    {"signup": lambda: signup(args.email),
     "convert": lambda: convert(args.pdf),
     "buy": lambda: buy(args.pack),
     "status": lambda: status(args.job_id),
     "me": me,
    }[args.cmd]()


if __name__ == "__main__":
    main()
