#!/usr/bin/env python3
"""Build the free sample-EPUB pages (/papers/...), sitemap.xml and robots.txt.

Converts a few openly licensed arXiv papers with the same Docker image the
converter Lambda runs, and writes static pages to samples/out/. deploy.sh
uploads samples/out/ to the site bucket when it exists.

Only papers whose arXiv license allows redistribution (CC BY, CC BY-SA, CC0)
are published; the license is checked on every build.

Usage:
    python3 make_samples.py                 # build everything
    python3 make_samples.py --pages-only    # regenerate HTML, reuse EPUBs
    ./deploy.sh --site-only                 # publish

Env: SAMPLES_IMAGE (default startconversionfn:converter, built by `sam build`),
     SITE_URL (default https://convertpdftobook.com).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

PAPERS = [
    "2201.11903",  # Chain-of-Thought Prompting
    "2210.03629",  # ReAct
    "2302.13971",  # LLaMA
    "2305.18290",  # Direct Preference Optimization
    "2312.00752",  # Mamba
    "2404.19756",  # KAN
]
OPEN_LICENSES = {
    "creativecommons.org/licenses/by/4.0": "CC BY 4.0",
    "creativecommons.org/licenses/by-sa/4.0": "CC BY-SA 4.0",
    "creativecommons.org/publicdomain/zero/1.0": "CC0 1.0",
}
UA = "convertpdftobook.com (pdf2epub sample builder)"
ROOT = Path(__file__).resolve().parent
WORK = ROOT / "samples" / "work"
OUT = ROOT / "samples" / "out"
IMAGE = os.environ.get("SAMPLES_IMAGE", "startconversionfn:converter")
SITE = os.environ.get("SITE_URL", "https://convertpdftobook.com").rstrip("/")


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def metadata(arxiv_id: str) -> dict:
    root = ET.fromstring(fetch(f"https://export.arxiv.org/api/query?id_list={arxiv_id}"))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    e = root.find("a:entry", ns)
    text = lambda tag: " ".join((e.find(tag, ns).text or "").split())
    authors = [" ".join(n.text.split()) for n in e.findall("a:author/a:name", ns)]
    abs_page = fetch(f"https://export.arxiv.org/abs/{arxiv_id}").decode("utf-8", "replace")
    m = re.search(r"(creativecommons\.org/(?:licenses|publicdomain)/[a-z-]+/[0-9.]+)", abs_page)
    lic = m.group(1) if m else None
    return {
        "id": arxiv_id,
        "title": text("a:title"),
        "authors": authors,
        "abstract": text("a:summary"),
        "year": text("a:published")[:4],
        "license_url": f"https://{lic}/" if lic else None,
        "license": OPEN_LICENSES.get(lic or ""),
    }


def short_authors(authors: list[str], n: int = 5) -> str:
    return ", ".join(authors[:n]) + (" et al." if len(authors) > n else "")


def convert(meta: dict) -> dict:
    pdf, epub = WORK / f"{meta['id']}.pdf", WORK / f"{meta['id']}.epub"
    if not pdf.exists():
        print(f"  downloading PDF")
        pdf.write_bytes(fetch(f"https://export.arxiv.org/pdf/{meta['id']}"))
        time.sleep(3)  # be polite to arXiv
    print(f"  converting in {IMAGE}")
    script = (
        "import json,sys; from pdf2epub.converter import convert, ConversionOptions; "
        "a=json.loads(sys.argv[1]); "
        "r=convert(a['src'], a['dst'], ConversionOptions(title=a['title'], author=a['author'])); "
        "print('REPORT'+json.dumps({'pages': r.pages}))"
    )
    args = json.dumps({"src": f"/w/{pdf.name}", "dst": f"/w/{epub.name}",
                       "title": meta["title"], "author": short_authors(meta["authors"])})
    res = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "python3", "-v", f"{WORK}:/w",
         IMAGE, "-c", script, args],
        capture_output=True, text=True)
    line = next((l for l in res.stdout.splitlines() if l.startswith("REPORT")), None)
    if res.returncode or not line:
        sys.exit(f"Conversion failed for {meta['id']}:\n{res.stderr[-2000:]}")
    return json.loads(line[6:])


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

CSS = """*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#fafaf9;--fg:#1c1917;--muted:#78716c;--accent:#b45309;--accent-hover:#92400e;--card:#fff;--border:#e7e5e4;--radius:10px}
@media(prefers-color-scheme:dark){:root{--bg:#1c1917;--fg:#fafaf9;--muted:#a8a29e;--accent:#f59e0b;--accent-hover:#fbbf24;--card:#292524;--border:#44403c}}
html{font-size:17px}body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg);line-height:1.6;-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:none}a:hover{color:var(--accent-hover);text-decoration:underline}
.container{max-width:720px;margin:0 auto;padding:0 1.5rem}
nav{border-bottom:1px solid var(--border);padding:.8rem 0}nav .container{display:flex;justify-content:space-between;align-items:center}
.logo{font-weight:700;font-size:1.1rem;letter-spacing:-.02em;color:var(--fg)}.logo span{color:var(--accent)}
nav .links{display:flex;gap:1.5rem;font-size:.9rem}nav .links a{color:var(--muted)}
main{padding:3rem 0}h1{font-size:1.9rem;line-height:1.25;letter-spacing:-.02em}
.meta{color:var(--muted);margin-top:.5rem;font-size:.95rem}
.btn{display:inline-block;margin-top:1.5rem;padding:.75rem 1.4rem;background:var(--accent);color:#fff;border-radius:var(--radius);font-weight:600}
.btn:hover{background:var(--accent-hover);color:#fff;text-decoration:none}
.btn.secondary{background:none;color:var(--accent);border:1px solid var(--border);margin-left:.5rem}
h2{font-size:1.2rem;margin:2.5rem 0 .6rem}p+p{margin-top:.8rem}
.abstract{font-size:.95rem}.small{font-size:.85rem;color:var(--muted)}
.cta{margin-top:2.5rem;padding:1.2rem 1.4rem;border:1px solid var(--border);border-radius:var(--radius);background:var(--card)}
.cards{display:grid;gap:1rem;margin-top:2rem}
.card{display:block;padding:1.1rem 1.3rem;border:1px solid var(--border);border-radius:var(--radius);background:var(--card);color:var(--fg)}
.card:hover{border-color:var(--accent);text-decoration:none}.card b{display:block}.card span{color:var(--muted);font-size:.85rem}
footer{border-top:1px solid var(--border);padding:2rem 0;color:var(--muted);font-size:.85rem;text-align:center}"""


def page(title: str, description: str, path: str, body: str, extra_head: str = "") -> str:
    e = html.escape
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(description)}">
<link rel="canonical" href="{SITE}{path}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:url" content="{SITE}{path}">
<meta property="og:type" content="website">
{extra_head}<style>{CSS}</style>
</head>
<body>
<nav><div class="container">
  <a class="logo" href="/">ConvertPDF<span>to</span>Book</a>
  <div class="links"><a href="/papers/">Free samples</a><a href="/#pricing">Pricing</a><a href="/">Convert a PDF</a></div>
</div></nav>
<main><div class="container">
{body}
</div></main>
<footer><div class="container"><a href="/">convertpdftobook.com</a> &middot; Convert PDFs and arXiv papers to EPUB for Kindle, Kobo and phones &middot; Powered by <a href="https://github.com/girisandeep/pdf2epub">pdf2epub</a> (open source)<br><a href="/privacy/">Privacy</a> &middot; <a href="/terms/">Terms</a> &middot; <a href="/refunds/">Refunds</a></div></footer>
<!-- Cloudflare Web Analytics (cookieless) --><script type='module' src='https://static.cloudflareinsights.com/beacon.min.js' data-cf-beacon='{{"token": "3f3d0c3fd965457d81c5a4b8b570922b"}}'></script><!-- End Cloudflare Web Analytics -->
</body>
</html>
"""


def paper_page(m: dict) -> str:
    e = html.escape
    authors = short_authors(m["authors"], 8)
    title = f"{m['title']} — free EPUB for Kindle & Kobo"
    desc = f"Download “{m['title']}” ({authors}, {m['year']}) as a reflowable EPUB for e-readers. Free, no signup."
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "ScholarlyArticle",
        "headline": m["title"], "author": [{"@type": "Person", "name": a} for a in m["authors"][:20]],
        "datePublished": m["year"], "license": m["license_url"],
        "sameAs": f"https://arxiv.org/abs/{m['id']}", "encoding": {
            "@type": "MediaObject", "encodingFormat": "application/epub+zip",
            "contentUrl": f"{SITE}/papers/{m['id']}.epub"},
    })
    body = f"""<p class="small">Free sample EPUB &middot; arXiv:{e(m['id'])}</p>
<h1 style="margin-top:.4rem">{e(m['title'])}</h1>
<p class="meta">{e(authors)} &middot; {e(m['year'])}</p>
<a class="btn" href="/papers/{e(m['id'])}.epub" download="{e(m['id'])}.epub">Download EPUB</a><a class="btn secondary" href="https://arxiv.org/abs/{e(m['id'])}">Original on arXiv</a>
<p class="small" style="margin-top:.6rem">{m['pages']} pages &middot; {m['size_kb']} KB &middot; reflowable text, works on Kindle (Send to Kindle), Kobo, Apple Books and phones</p>
<h2>Abstract</h2>
<p class="abstract">{e(m['abstract'])}</p>
<div class="cta"><b>Want another paper as an EPUB?</b><br>
Replace <code>arxiv.org</code> with <code>convertpdftobook.com</code> in any arXiv link, e.g.
<a href="/abs/1706.03762">convertpdftobook.com/abs/1706.03762</a>, or <a href="/">upload any PDF</a>. Your first 50 pages are free.</div>
<h2>License</h2>
<p class="small">“{e(m['title'])}” by {e(short_authors(m['authors'], 20))}, <a href="https://arxiv.org/abs/{e(m['id'])}">arXiv:{e(m['id'])}</a>,
is licensed under <a href="{e(m['license_url'])}">{e(m['license'])}</a>. This EPUB was converted from the original PDF by convertpdftobook.com
(changes: reformatted to reflowable EPUB). Conversion may contain errors; the PDF on arXiv is the authoritative version.</p>"""
    return page(title, desc, f"/papers/{m['id']}/", body,
                f'<script type="application/ld+json">{ld}</script>\n')


def index_page(papers: list[dict]) -> str:
    e = html.escape
    cards = "\n".join(
        f'<a class="card" href="/papers/{e(m["id"])}/"><b>{e(m["title"])}</b>'
        f'<span>{e(short_authors(m["authors"], 3))} &middot; {e(m["year"])} &middot; {m["pages"]} pages</span></a>'
        for m in papers)
    body = f"""<h1>Free sample EPUBs</h1>
<p class="meta">Well-known machine learning papers, converted from PDF to reflowable EPUB. Download them free, no signup, and see how they read on your Kindle, Kobo or phone.</p>
<div class="cards">
{cards}
</div>
<div class="cta"><b>Convert any arXiv paper:</b> replace <code>arxiv.org</code> with <code>convertpdftobook.com</code> in the link,
e.g. <a href="/abs/1706.03762">convertpdftobook.com/abs/1706.03762</a>. Or <a href="/">upload a PDF</a>. First 50 pages free.</div>
<p class="small" style="margin-top:2rem">These papers are published on arXiv under open licenses (CC BY) that allow redistribution; each page credits its authors.</p>"""
    return page("Free sample EPUBs of famous ML papers — convertpdftobook.com",
                "Download famous machine learning papers (Chain-of-Thought, ReAct, LLaMA, DPO, Mamba, KAN) as free EPUBs for Kindle and Kobo.",
                "/papers/", body)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages-only", action="store_true", help="reuse existing EPUBs")
    args = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    (OUT / "papers").mkdir(parents=True, exist_ok=True)
    cache = WORK / "meta.json"
    known = json.loads(cache.read_text()) if cache.exists() else {}

    papers = []
    for pid in PAPERS:
        print(pid)
        m = metadata(pid)
        time.sleep(3)
        if not m["license"]:
            print(f"  SKIPPED: license {m['license_url'] or 'arXiv non-exclusive'} does not allow redistribution")
            continue
        epub = WORK / f"{pid}.epub"
        if args.pages_only and epub.exists() and pid in known:
            m["pages"] = known[pid]["pages"]
        else:
            m["pages"] = convert(m)["pages"]
        m["size_kb"] = epub.stat().st_size // 1024
        known[pid] = {"pages": m["pages"]}
        (OUT / "papers" / f"{pid}.epub").write_bytes(epub.read_bytes())
        (OUT / "papers" / pid).mkdir(exist_ok=True)
        (OUT / "papers" / pid / "index.html").write_text(paper_page(m))
        papers.append(m)
        print(f"  ok: {m['pages']} pages, {m['size_kb']} KB")
    cache.write_text(json.dumps(known, indent=1))

    (OUT / "papers" / "index.html").write_text(index_page(papers))
    today = dt.date.today().isoformat()
    site_pages = sorted(f"/{p.parent.name}/" for p in (ROOT / "site").glob("*/index.html"))  # guides + policies
    urls = ["/", "/papers/"] + site_pages + [f"/papers/{m['id']}/" for m in papers]
    (OUT / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"  <url><loc>{SITE}{u}</loc><lastmod>{today}</lastmod></url>\n" for u in urls)
        + "</urlset>\n")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE}/sitemap.xml\n")
    print(f"\n{len(papers)} sample papers written to {OUT}")


if __name__ == "__main__":
    main()
