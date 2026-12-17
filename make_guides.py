#!/usr/bin/env python3
"""Generate the SEO guide pages (site/<slug>/index.html).

Each guide targets one search ("pdf to kindle", ...) with genuinely useful
how-to content and a link to the converter. Edit GUIDES, rerun, then
`./deploy.sh --site-only`. make_samples.py adds every site/ page to sitemap.xml.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

SITE = "https://convertpdftobook.com"
OUT = Path(__file__).resolve().parent / "site"
BEACON = ("<!-- Cloudflare Web Analytics (cookieless) --><script type='module' "
          "src='https://static.cloudflareinsights.com/beacon.min.js' "
          "data-cf-beacon='{\"token\": \"3f3d0c3fd965457d81c5a4b8b570922b\"}'></script>"
          "<!-- End Cloudflare Web Analytics -->")

CSS = """*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#fafaf9;--fg:#1c1917;--muted:#78716c;--accent:#b45309;--accent-hover:#92400e;--card:#fff;--border:#e7e5e4;--radius:10px}
@media(prefers-color-scheme:dark){:root{--bg:#1c1917;--fg:#fafaf9;--muted:#a8a29e;--accent:#f59e0b;--accent-hover:#fbbf24;--card:#292524;--border:#44403c}}
html{font-size:17px}body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg);line-height:1.65;-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:none}a:hover{color:var(--accent-hover);text-decoration:underline}
.container{max-width:720px;margin:0 auto;padding:0 1.5rem}
nav{border-bottom:1px solid var(--border);padding:.8rem 0}nav .container{display:flex;justify-content:space-between;align-items:center}
.logo{font-weight:700;font-size:1.1rem;letter-spacing:-.02em;color:var(--fg)}.logo span{color:var(--accent)}.logo:hover{text-decoration:none;color:var(--fg)}
nav .links{display:flex;gap:1.5rem;font-size:.9rem}nav .links a{color:var(--muted)}
main{padding:3rem 0}h1{font-size:2rem;line-height:1.2;letter-spacing:-.02em}
.lede{font-size:1.1rem;color:var(--muted);margin-top:.6rem}
.btn{display:inline-block;margin-top:1.4rem;padding:.75rem 1.4rem;background:var(--accent);color:#fff;border-radius:var(--radius);font-weight:600}
.btn:hover{background:var(--accent-hover);color:#fff;text-decoration:none}
.note{font-size:.85rem;color:var(--muted);margin-top:.5rem}
h2{font-size:1.25rem;margin:2.4rem 0 .5rem}h3{font-size:1rem;margin-top:1.2rem}
p,ol,ul{margin-top:.6rem}ol,ul{padding-left:1.3rem}li{margin-top:.35rem}
code{background:var(--card);border:1px solid var(--border);border-radius:4px;padding:0 .3rem;font-size:.9em}
.cta{margin-top:2.5rem;padding:1.2rem 1.4rem;border:1px solid var(--border);border-radius:var(--radius);background:var(--card)}
.related{margin-top:2.5rem;font-size:.9rem;color:var(--muted)}
footer{border-top:1px solid var(--border);padding:2rem 0;color:var(--muted);font-size:.85rem;text-align:center}"""

CTA = """<div class="cta"><b>Try it on your own PDF.</b> Your first 50 pages are free, no card needed.
For arXiv papers, just replace <code>arxiv.org</code> with <code>convertpdftobook.com</code> in the link.
<br><a class="btn" href="/">Convert a PDF to EPUB</a></div>"""

WHY = """<h2>Why PDFs are hard to read on e-readers</h2>
<p>A PDF is a fixed page: every word sits at an exact position on a letter- or A4-sized sheet. On a 6–7&Prime; e-ink screen that page is
shrunk until the text is tiny, and you end up zooming and panning around each page. Two-column papers are worse. An EPUB is
<b>reflowable</b>: the text wraps to fit your screen, and you choose the font, size and margins.</p>
<p>Simple converters just pull the text out of the PDF in reading order and lose the structure. They mix up columns, break
paragraphs at every line, and scatter headers, page numbers and footnotes through the text. ConvertPDFtoBook analyses the layout
of each page instead. It detects columns, headings, tables, figures with captions, equations and footnotes, and rebuilds them
as a properly structured e-book with a table of contents.</p>"""

GUIDES = [
    {
        "slug": "pdf-to-epub",
        "title": "Convert PDF to EPUB (free for your first 50 pages)",
        "h1": "Convert PDF to EPUB",
        "desc": "Convert PDF to reflowable EPUB with columns, tables, equations, figures and footnotes preserved. First 50 pages free.",
        "lede": "Turn any PDF (papers, textbooks, reports) into a reflowable EPUB that reads comfortably on Kindle, Kobo, Apple Books or your phone.",
        "body": WHY + """
<h2>How to convert a PDF to EPUB</h2>
<ol>
<li>Open <a href="/">convertpdftobook.com</a> and enter your email to get 50 free pages.</li>
<li>Drop your PDF onto the page (up to 100&nbsp;MB).</li>
<li>Wait a minute or two while it's converted. Scanned pages go through OCR automatically.</li>
<li>Download the EPUB and open it in your reading app or send it to your e-reader.</li>
</ol>
<h2>What gets preserved</h2>
<ul>
<li><b>Multi-column layouts</b>, read in the correct order</li>
<li><b>Headings and chapters</b>, with a clickable table of contents</li>
<li><b>Tables</b>, kept as real tables</li>
<li><b>Figures and captions</b>, kept together</li>
<li><b>Equations</b>, kept as sharp images so the math stays correct</li>
<li><b>Footnotes</b>, linked from the text</li>
<li><b>Scanned pages</b>, made searchable with OCR</li>
</ul>
<h2>What it costs</h2>
<p>Your first 50 pages are free. After that you buy page credits: 100 pages for $2, 500 for $8 or 2,000 for $25. There's no
subscription and credits don't expire. If a conversion fails, its credits are refunded automatically.</p>""",
        "faq": [
            ("Is the EPUB reflowable?", "Yes. Text reflows to fit your screen and you can change font and size in your reading app."),
            ("Does it work on scanned PDFs?", "Yes. Pages that are only images are run through OCR automatically. A scan at 300 DPI or more works best."),
            ("Are my files kept?", "No. Uploaded PDFs are deleted automatically within about a day and EPUBs within about a week."),
        ],
    },
    {
        "slug": "pdf-to-kindle",
        "title": "How to read PDFs on Kindle (convert PDF to a Kindle-friendly EPUB)",
        "h1": "Read PDFs on your Kindle",
        "desc": "Stop zooming and panning: convert a PDF to a reflowable EPUB and send it to your Kindle with Send to Kindle.",
        "lede": "Kindles open PDFs, but a full-size page squeezed onto a 6–7″ screen is hard to read. Convert it to a reflowable EPUB first and it reads like a real Kindle book.",
        "body": WHY + """
<h2>Step 1: convert the PDF</h2>
<ol>
<li>Go to <a href="/">convertpdftobook.com</a> and drop in your PDF. For an arXiv paper you can paste the link instead.</li>
<li>Download the EPUB when it's ready.</li>
</ol>
<h2>Step 2: send the EPUB to your Kindle</h2>
<p>Amazon's <b>Send to Kindle</b> accepts EPUB files and converts them into Kindle format for you. Use whichever way is easiest:</p>
<ul>
<li><b>Web:</b> go to <code>amazon.com/sendtokindle</code>, sign in, and drag the EPUB into the page.</li>
<li><b>Email:</b> attach the EPUB to an email to your Kindle's Send-to-Kindle address (find it under <i>Manage Your Content and
Devices → Preferences → Personal Document Settings</i>). Send it from an address on your approved list.</li>
<li><b>Apps:</b> the Send to Kindle desktop app for Mac or Windows, or the Kindle phone app's share menu.</li>
</ul>
<p>The book syncs to your Kindle over Wi-Fi within a few minutes and appears in your library next to your other books.</p>
<h2>Tips for reading papers on a Kindle</h2>
<ul>
<li>Equations come through as sharp images, so they stay correct at any font size.</li>
<li>Use the Kindle's table of contents to jump between sections.</li>
<li>Footnotes are linked: tap a marker to read the note, then go back.</li>
</ul>""",
        "faq": [
            ("Can't I just send the PDF to my Kindle?", "You can, but it stays a fixed page. Send to Kindle can't reliably reflow complex PDFs, especially two-column papers, tables and equations. Converting to a structured EPUB first gives much better results."),
            ("Does Kindle support EPUB?", "Send to Kindle accepts EPUB files and converts them for your Kindle automatically. You don't need any other software."),
            ("How much does it cost?", "Your first 50 pages are free. After that, 100 pages cost $2, with no subscription."),
        ],
    },
    {
        "slug": "pdf-to-kobo",
        "title": "How to read PDFs on Kobo (convert PDF to EPUB)",
        "h1": "Read PDFs on your Kobo",
        "desc": "Convert PDFs to reflowable EPUB for Kobo e-readers: readable text, working table of contents, equations and tables preserved.",
        "lede": "Kobo e-readers read EPUB natively. Convert your PDF to a structured EPUB and you can change the font size, use the table of contents and read without zooming.",
        "body": WHY + """
<h2>Step 1: convert the PDF</h2>
<ol>
<li>Go to <a href="/">convertpdftobook.com</a> and drop in your PDF. For an arXiv paper you can paste the link instead.</li>
<li>Download the EPUB when it's ready.</li>
</ol>
<h2>Step 2: put the EPUB on your Kobo</h2>
<ul>
<li><b>USB cable:</b> connect the Kobo to your computer, tap <i>Connect</i> on the e-reader, and copy the EPUB onto the Kobo drive.
Eject it, and the book appears in <i>My Books</i>.</li>
<li><b>Cloud storage:</b> on models that support it, link Dropbox or Google Drive in the Kobo's settings, save the EPUB there,
and download it from the Kobo.</li>
</ul>
<h2>Tips for reading papers on a Kobo</h2>
<ul>
<li>Pick a font and size in the reading settings. The text reflows to fit your choice.</li>
<li>Use the table of contents to move between sections.</li>
<li>Equations are sharp images, so they stay correct whatever font size you use.</li>
</ul>""",
        "faq": [
            ("Does Kobo support EPUB?", "Yes. EPUB is Kobo's native format, so the converted file works without any extra software."),
            ("Why not just open the PDF on the Kobo?", "Kobo can show PDFs, but only as fixed pages that you have to zoom and pan. A reflowable EPUB fits the screen."),
            ("How much does it cost?", "Your first 50 pages are free. After that, 100 pages cost $2, with no subscription."),
        ],
    },
    {
        "slug": "arxiv-to-epub",
        "title": "arXiv to EPUB: read arXiv papers on Kindle, Kobo and phones",
        "h1": "arXiv to EPUB",
        "desc": "Convert any arXiv paper to EPUB by changing one word in the link: convertpdftobook.com/abs/<id>. Columns, equations and tables preserved.",
        "lede": "Read arXiv papers on your e-reader. Replace arxiv.org with convertpdftobook.com in any paper link and get a reflowable EPUB.",
        "body": """
<h2>The one-word trick</h2>
<p>Take any arXiv link and swap the domain:</p>
<p><code>arxiv.org/abs/1706.03762</code> &rarr; <a href="/abs/1706.03762"><code>convertpdftobook.com/abs/1706.03762</code></a></p>
<p>It works for <code>/abs/</code> and <code>/pdf/</code> links, with or without a version number (<code>v2</code>), and for old-style IDs like
<code>hep-th/9901001</code>. The paper's title and authors are filled into the e-book automatically. You can also paste an arXiv
link into the box on the <a href="/">home page</a>.</p>
""" + WHY + """
<h2>Then send it to your device</h2>
<ul>
<li><b>Kindle:</b> upload the EPUB at <code>amazon.com/sendtokindle</code> or email it to your Send-to-Kindle address. See <a href="/pdf-to-kindle/">PDF to Kindle</a>.</li>
<li><b>Kobo:</b> copy it over USB or use Dropbox. See <a href="/pdf-to-kobo/">PDF to Kobo</a>.</li>
<li><b>Phone or tablet:</b> open it in Apple Books, Google Play Books or any EPUB reader.</li>
</ul>
<h2>See the quality first</h2>
<p>Download free EPUBs of well-known papers (Chain-of-Thought, ReAct, LLaMA, DPO, Mamba, KAN) from the
<a href="/papers/">sample library</a>, no signup needed.</p>""",
        "faq": [
            ("Which arXiv papers work?", "Any paper that has a PDF on arXiv. Papers with heavy math, tables and two-column layouts are exactly what the converter is built for."),
            ("Is it free?", "Your first 50 pages are free, which covers most papers. After that, 100 pages cost $2."),
            ("Do you use arXiv's API politely?", "Yes. Papers are fetched one at a time from arXiv's export server, only when you ask for one."),
        ],
    },
]


def render(g: dict, all_guides: list[dict]) -> str:
    e = html.escape
    path = f"/{g['slug']}/"
    faq_html = "".join(f"<h3>{e(q)}</h3><p>{e(a)}</p>" for q, a in g["faq"])
    ld = json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in g["faq"]]})
    related = " &middot; ".join(f'<a href="/{o["slug"]}/">{e(o["h1"])}</a>' for o in all_guides if o is not g)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(g['title'])}</title>
<meta name="description" content="{e(g['desc'])}">
<link rel="canonical" href="{SITE}{path}">
<meta property="og:title" content="{e(g['title'])}">
<meta property="og:description" content="{e(g['desc'])}">
<meta property="og:url" content="{SITE}{path}">
<meta property="og:type" content="article">
<script type="application/ld+json">{ld}</script>
<style>{CSS}</style>
</head>
<body>
<nav><div class="container">
  <a class="logo" href="/">ConvertPDF<span>to</span>Book</a>
  <div class="links"><a href="/papers/">Free samples</a><a href="/#pricing">Pricing</a><a href="/">Convert a PDF</a></div>
</div></nav>
<main><div class="container">
<h1>{e(g['h1'])}</h1>
<p class="lede">{e(g['lede'])}</p>
<a class="btn" href="/">Convert a PDF now</a>
<p class="note">First 50 pages free &middot; no subscription &middot; files deleted automatically</p>
{g['body']}
{CTA}
<h2>Questions</h2>
{faq_html}
<p class="related">More guides: {related} &middot; <a href="/papers/">Free sample EPUBs</a></p>
</div></main>
<footer><div class="container"><a href="/">convertpdftobook.com</a> &middot; <a href="/privacy/">Privacy</a> &middot; <a href="/terms/">Terms</a> &middot; <a href="/refunds/">Refunds</a></div></footer>
{BEACON}
</body>
</html>
"""


def main() -> None:
    for g in GUIDES:
        d = OUT / g["slug"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(render(g, GUIDES))
        print(f"site/{g['slug']}/index.html")


if __name__ == "__main__":
    main()
